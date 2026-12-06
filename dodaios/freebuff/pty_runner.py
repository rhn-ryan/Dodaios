"""Drive Freebuff's interactive TUI over a PTY.

Freebuff has no headless/JSON mode; it only runs as a full-screen TUI (OpenTUI-based).
This runner spawns Freebuff in a PTY, sends prompts, detects turn completion by
waiting for the input prompt to return, and handles session-limited model waiting rooms.
"""
from __future__ import annotations

import logging
import queue
import re
import threading
import time
from contextlib import suppress
from dataclasses import dataclass
from typing import Callable, Mapping, Optional

log = logging.getLogger(__name__)

from dodaios.google_cli.pty_runner import (
    PtyRunResult,
    extract_cli_answer,
    run_cli_over_pty,
    strip_terminal_noise,
)
from dodaios.agent_chat.model_fallback import LimitSignal


# Freebuff-specific ANSI patterns
_FREEBUFF_INPUT_PROMPT_RE = re.compile(r"Enter a coding task or / for commands")
_FREEBUFF_WAITING_ROOM_RE = re.compile(
    r"Not enough hours for .+? Choose another model or visit https://freebuff\.com/plans"
)
_FREEBUFF_MODEL_SESSION_START_RE = re.compile(r"Starting your model session")
_FREEBUFF_CONVERSATION_ID_RE = re.compile(r"freebuff --continue ([0-9TZ\-\.]+)")
_FREEBUFF_SESSION_CONFLICT_RE = re.compile(
    r"(?:"
    r"another\s+(?:interactive\s+)?freebuff\s+session\s+is\s+(?:already\s+)?(?:active|running)"
    r"|session\s+(?:is\s+)?already\s+(?:active|running)\s+(?:in\s+another|elsewhere|here)"
    r"|active\s+(?:freebuff\s+)?session\s+(?:detected|found|exists)"
    r"|take\s*over\s+(?:the\s+)?(?:existing|other|active)?\s*session"
    r"|press\s+enter\s+to\s+take\s*over"
    r"|would\s+you\s+like\s+to\s+take\s*over"
    r"|end\s+(?:the\s+)?other\s+session(?:\s+and\s+continue)?"
    r")",
    re.IGNORECASE,
)
_FREEBUFF_OOM_RE = re.compile(
    r"(?:"
    r"out\s+of\s+memory"
    r"|javascript\s+heap\s+out\s+of\s+memory"
    r"|allocation\s+failed\s*-\s*javascript\s+heap"
    r"|fatal\s+error:\s*.*(?:heap|memory|allocation)"
    r"|cannot\s+allocate\s+memory"
    r"|std::bad_alloc|\bbad_alloc\b"
    r"|\boom(?:-?kill(?:ed)?)?\b"
    r"|killed\s*\(sigkill\)"
    r"|exit(?:ed)?\s+with\s+(?:status|code)\s+137"
    r")",
    re.IGNORECASE,
)
_FREEBUFF_YES_NO_RE = re.compile(r"\[y/n\]|\(y/n\)|press\s+y\b", re.IGNORECASE)

# Default timeouts
_DEFAULT_TURN_TIMEOUT_S = 120.0
_DEFAULT_SESSION_START_TIMEOUT_S = 30.0
_DEFAULT_INITIAL_TIMEOUT_S = 7.0
_POLL_INTERVAL_S = 0.1


class FreebuffWaitingRoomError(RuntimeError):
    """Raised when Freebuff shows the session-limit exhausted modal."""

    def __init__(self, model: str, raw_output: str):
        self.model = model
        self.raw_output = raw_output
        super().__init__(
            f"Freebuff session limit exhausted for model '{model}': waiting room modal displayed"
        )

    def to_limit_signal(self) -> LimitSignal:
        return LimitSignal(
            rejected=True,
            usage_limit=True,
            limit_type=f"Freebuff session limit exhausted for model '{self.model}'",
        )


class FreebuffTurnTimeoutError(RuntimeError):
    """Raised when a turn doesn't complete within the timeout."""

    pass


class FreebuffSessionConflictError(RuntimeError):
    """Raised when another interactive Freebuff session blocks startup or a turn."""

    def __init__(
        self,
        message: str = "Another interactive Freebuff session is already active.",
        *,
        raw_output: str = "",
        prompt_text: str = "",
    ) -> None:
        self.raw_output = raw_output
        self.prompt_text = prompt_text
        super().__init__(message)


class FreebuffCrashError(RuntimeError):
    """Raised when Freebuff crashes (OOM, unexpected EOF, or startup failure)."""

    def __init__(
        self,
        message: str,
        *,
        raw_output: str = "",
        exit_status: Optional[int] = None,
        reason: str = "crash",
    ) -> None:
        self.raw_output = raw_output
        self.exit_status = exit_status
        self.reason = reason
        super().__init__(message)


@dataclass(frozen=True)
class FreebuffRunResult:
    """Outcome of a Freebuff PTY-driven turn."""
    
    text: str                    # Extracted answer text (cleaned)
    raw: str                     # Full raw terminal transcript
    conversation_id: Optional[str]  # New conversation ID if emitted on exit
    exit_status: Optional[int]
    timed_out: bool
    error: Optional[str]         # Set on spawn failure or waiting room
    waiting_room: bool           # True if session-limit modal detected


def _detect_conversation_id(raw: str) -> Optional[str]:
    """Extract conversation ID from Freebuff's exit message."""
    match = _FREEBUFF_CONVERSATION_ID_RE.search(raw)
    if match:
        return match.group(1)
    return None


def _detect_waiting_room(raw: str) -> bool:
    """Check if the waiting room modal is present in raw output."""
    return bool(_FREEBUFF_WAITING_ROOM_RE.search(strip_terminal_noise(raw)))


def _detect_session_conflict(raw: str) -> bool:
    """Check if an active-session / takeover prompt is present in raw output."""
    return bool(_FREEBUFF_SESSION_CONFLICT_RE.search(strip_terminal_noise(raw)))


def _detect_oom(raw: str) -> bool:
    """Check if an out-of-memory / fatal allocation error is present in raw output."""
    return bool(_FREEBUFF_OOM_RE.search(strip_terminal_noise(raw)))


def _takeover_sequence(cleaned: str) -> str:
    """Choose the PTY input sequence needed to confirm session takeover."""
    return "y\r" if _FREEBUFF_YES_NO_RE.search(cleaned) else "\r"


class _PtyReader:
    """Non-blocking queue-backed reader over a blocking ``PtyHandle``."""

    def __init__(self, handle) -> None:
        self.handle = handle
        self.queue: queue.Queue[Optional[str]] = queue.Queue()
        self.eof = False
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._loop, daemon=True)
        self._thread.start()

    def _loop(self) -> None:
        while not self._stop.is_set():
            try:
                data = self.handle.read(8192)
            except EOFError:
                break
            except Exception:
                break
            if data:
                self.queue.put(data)
            elif not self.handle.isalive():
                break
            else:
                time.sleep(0.02)
        self.queue.put(None)

    def stop(self) -> None:
        self._stop.set()

    def read_chunk(self, timeout_s: float) -> tuple[Optional[str], bool]:
        """Wait up to ``timeout_s`` for one chunk. Returns ``(data, eof)``."""
        if self.eof and self.queue.empty():
            return None, True
        try:
            item = self.queue.get(timeout=max(0.0, timeout_s))
        except queue.Empty:
            return "", False
        if item is None:
            self.eof = True
            return None, True
        return item, False

    def drain_nowait(self) -> str:
        chunks: list[str] = []
        while True:
            try:
                item = self.queue.get_nowait()
            except queue.Empty:
                break
            if item is None:
                self.eof = True
                break
            chunks.append(item)
        return "".join(chunks)

    def drain(self, duration_s: float, _now: Callable[[], float] = time.monotonic) -> str:
        chunks: list[str] = []
        deadline = _now() + duration_s
        while True:
            remaining = deadline - _now()
            if remaining <= 0:
                break
            data, eof = self.read_chunk(min(0.05, remaining))
            if data:
                chunks.append(data)
            if eof:
                break
        return "".join(chunks)


def _wait_for_turn_completion_detail(
    handle,
    *,
    timeout_s: float,
    session_start_timeout_s: float,
    _now: Callable[[], float] = time.monotonic,
    _sleep: Callable[[float], None] = time.sleep,
    reader: Optional[_PtyReader] = None,
) -> tuple[str, bool, bool, bool, bool]:
    """Read PTY output until turn completes, fails, or times out.

    Returns: ``(raw_output, timed_out, waiting_room_detected, completed, eof_detected)``
    """
    owns_reader = reader is None
    active_reader = reader or _PtyReader(handle)
    chunks: list[str] = []
    deadline = _now() + timeout_s
    session_start_deadline = _now() + session_start_timeout_s
    session_started = False
    session_start_offset = 0
    waiting_room_detected = False
    completed = False
    eof_detected = False

    try:
        while True:
            now = _now()
            if now >= deadline:
                return "".join(chunks), True, waiting_room_detected, completed, eof_detected
            if not session_started and now >= session_start_deadline:
                return "".join(chunks), True, waiting_room_detected, completed, eof_detected

            remaining = max(0.01, min(_POLL_INTERVAL_S, deadline - now))
            data, eof = active_reader.read_chunk(remaining)

            if data:
                chunks.append(data)
                raw_so_far = "".join(chunks)

                # Stop early on fatal OOM or session-conflict modals
                if _detect_oom(raw_so_far) or _detect_session_conflict(raw_so_far):
                    _sleep(0.15)
                    extra = active_reader.drain_nowait()
                    if extra:
                        chunks.append(extra)
                    break

                # Check for waiting room modal (can appear at any time) - return immediately
                if _detect_waiting_room(raw_so_far):
                    waiting_room_detected = True
                    _sleep(0.3)
                    extra = active_reader.drain_nowait()
                    if extra:
                        chunks.append(extra)
                    break

                # Detect session start
                if not session_started:
                    start_match = _FREEBUFF_MODEL_SESSION_START_RE.search(raw_so_far)
                    if start_match:
                        session_started = True
                        session_start_offset = start_match.end()
                        # Extend deadline for the actual model response
                        deadline = _now() + timeout_s

                # Check for turn completion ONLY in output after session_started
                if session_started and _FREEBUFF_INPUT_PROMPT_RE.search(
                    raw_so_far, session_start_offset
                ):
                    completed = True
                    _sleep(0.3)
                    extra = active_reader.drain_nowait()
                    if extra:
                        chunks.append(extra)
                    break
            elif eof or not handle.isalive():
                eof_detected = True
                extra = active_reader.drain_nowait()
                if extra:
                    chunks.append(extra)
                break
    finally:
        if owns_reader:
            active_reader.stop()

    return "".join(chunks), False, waiting_room_detected, completed, eof_detected


def _wait_for_turn_completion(
    handle,
    *,
    timeout_s: float,
    session_start_timeout_s: float,
    _now: Callable[[], float] = time.monotonic,
    _sleep: Callable[[float], None] = time.sleep,
    reader: Optional[_PtyReader] = None,
) -> tuple[str, bool, bool]:
    """
    Read PTY output until turn completes or times out.

    Returns: (raw_output, timed_out, waiting_room_detected)
    """
    raw, timed_out, waiting_room, _, _ = _wait_for_turn_completion_detail(
        handle,
        timeout_s=timeout_s,
        session_start_timeout_s=session_start_timeout_s,
        _now=_now,
        _sleep=_sleep,
        reader=reader,
    )
    return raw, timed_out, waiting_room


def run_freebuff_turn(
    prompt: str,
    *,
    model: str = "deepseek-v4.1-flash-efficient",
    conversation_id: Optional[str] = None,
    cwd: Optional[str] = None,
    timeout_s: float = _DEFAULT_TURN_TIMEOUT_S,
    session_start_timeout_s: float = _DEFAULT_SESSION_START_TIMEOUT_S,
    env: Optional[Mapping[str, str]] = None,
    backend: Optional[object] = None,
    on_spawn: Optional[Callable[[int], None]] = None,
    on_session_conflict: Optional[Callable[[str], Optional[bool]]] = None,
    takeover_on_conflict: Optional[bool] = None,
    _now: Callable[[], float] = time.monotonic,
    _sleep: Callable[[float], None] = time.sleep,
) -> FreebuffRunResult:
    """
    Run a single Freebuff turn over PTY (spawn, send prompt, wait for completion, close).
    
    This is a convenience function that creates a temporary session for one turn.
    For multi-turn conversations, use FreebuffPtySession directly.
    
    Args:
        prompt: The coding task/prompt to send
        model: Model ID to use (must be pre-selected in the conversation or default)
        conversation_id: Previous conversation ID to resume (--continue)
        cwd: Working directory
        timeout_s: Total turn timeout
        session_start_timeout_s: Timeout for model session to start
        env: Environment variables
        backend: PTY backend (uses default if None)
        on_spawn: Callback with child PID after spawn
        on_session_conflict: Optional callback deciding takeover when an active session conflicts
        takeover_on_conflict: Explicit takeover override (defaults to True when prompting is unavailable)
        _now/_sleep: Time seams for testing
    
    Returns:
        FreebuffRunResult with answer text, raw transcript, conversation_id, etc.
    """
    # Headless convenience runner cannot ask interactively unless a callback is supplied.
    effective_takeover = (
        True if (on_session_conflict is None and takeover_on_conflict is None) else bool(takeover_on_conflict)
    )
    session = FreebuffPtySession(
        cwd=cwd or "/tmp",
        env=env,
        backend=backend,
        on_spawn=on_spawn,
        on_session_conflict=on_session_conflict,
        takeover_on_conflict=effective_takeover,
        _now=_now,
        _sleep=_sleep,
    )
    
    try:
        session.spawn()
        result = session.send_prompt(
            prompt,
            timeout_s=timeout_s,
        )
        # Close session to get final conversation ID
        final_conv_id = session.close()
        if final_conv_id:
            result = FreebuffRunResult(
                text=result.text,
                raw=result.raw,
                conversation_id=final_conv_id,
                exit_status=result.exit_status,
                timed_out=result.timed_out,
                error=result.error,
                waiting_room=result.waiting_room,
            )
        return result
    except Exception as e:
        return FreebuffRunResult(
            text="",
            raw=getattr(e, "raw_output", ""),
            conversation_id=None,
            exit_status=getattr(e, "exit_status", None),
            timed_out=False,
            error=str(e),
            waiting_room=False,
        )


class FreebuffPtySession:
    """
    Long-lived PTY session for multiple turns with the same Freebuff conversation.
    
    Keeps the PTY open across turns, handles model selection, and manages
    conversation state.
    """
    
    def __init__(
        self,
        *,
        cwd: str,
        env: Optional[Mapping[str, str]] = None,
        backend: Optional[object] = None,
        on_spawn: Optional[Callable[[int], None]] = None,
        on_session_conflict: Optional[Callable[[str], Optional[bool]]] = None,
        takeover_on_conflict: bool = False,
        initial_timeout_s: float = _DEFAULT_INITIAL_TIMEOUT_S,
        _now: Callable[[], float] = time.monotonic,
        _sleep: Callable[[float], None] = time.sleep,
    ):
        self.cwd = cwd
        self.env = env
        self.backend = backend
        self.on_spawn = on_spawn
        self.on_session_conflict = on_session_conflict
        self.takeover_on_conflict = takeover_on_conflict
        self.initial_timeout_s = initial_timeout_s
        self._now = _now
        self._sleep = _sleep
        self.handle = None
        self._reader: Optional[_PtyReader] = None
        self._closed = False
        self.conversation_id: Optional[str] = None
        self._model_selected = False
        self._current_model: Optional[str] = None

    def _exit_status(self) -> Optional[int]:
        if self.handle is None:
            return None
        return getattr(self.handle, "exitstatus", None)

    def _should_takeover_conflict(
        self,
        cleaned: str,
        *,
        takeover_on_conflict: Optional[bool] = None,
        on_session_conflict: Optional[Callable[[str], Optional[bool]]] = None,
    ) -> bool:
        """Ask via callback when possible; take over when prompting is unavailable (None)."""
        callback = on_session_conflict if on_session_conflict is not None else self.on_session_conflict
        if callback is not None:
            decision = callback(cleaned)
            if decision is None:
                return True
            return bool(decision)
        if takeover_on_conflict is not None:
            return takeover_on_conflict
        return self.takeover_on_conflict

    def _abort_with_error(self, exc: BaseException) -> None:
        try:
            self.close()
        except (OSError, RuntimeError) as close_exc:
            log.debug("Freebuff PTY cleanup after error failed: %s", close_exc)
        raise exc
    
    def spawn(
        self,
        *,
        model: Optional[str] = None,
        takeover_on_conflict: Optional[bool] = None,
        on_session_conflict: Optional[Callable[[str], Optional[bool]]] = None,
    ) -> None:
        """Spawn Freebuff PTY. Optionally select model on first spawn."""
        self._closed = False
        if self.backend is None:
            from dodaios.terminal.backend import make_pty_backend
            self.backend = make_pty_backend()
        
        argv = ["freebuff", "--cwd", self.cwd, "--trust-agents"]
        if self.conversation_id:
            argv.extend(["--continue", self.conversation_id])
        
        self.handle = self.backend.spawn(
            argv=tuple(argv),
            cwd=self.cwd,
            cols=200,
            rows=50,
            env=dict(self.env) if self.env else None,
        )
        self._reader = _PtyReader(self.handle)
        
        if self.on_spawn:
            with suppress(Exception):
                self.on_spawn(int(getattr(self.handle, "pid", 0) or 0))
        
        # Wait for initial TUI to render (stop early on prompt, conflict, OOM, or EOF)
        initial_raw, eof = self._drain_until_ready()
        cleaned = strip_terminal_noise(initial_raw)

        if _detect_oom(cleaned):
            self._abort_with_error(
                FreebuffCrashError(
                    "Freebuff crashed with out-of-memory error during startup.",
                    raw_output=initial_raw,
                    exit_status=self._exit_status(),
                    reason="oom",
                )
            )

        if _detect_session_conflict(cleaned):
            if not self._should_takeover_conflict(
                cleaned,
                takeover_on_conflict=takeover_on_conflict,
                on_session_conflict=on_session_conflict,
            ):
                self._abort_with_error(
                    FreebuffSessionConflictError(
                        "Another interactive Freebuff session is already active.",
                        raw_output=initial_raw,
                        prompt_text=cleaned,
                    )
                )
            self.handle.write(_takeover_sequence(cleaned))
            after_raw, eof_after = self._drain_until_ready()
            combined_raw = initial_raw + after_raw
            after_cleaned = strip_terminal_noise(after_raw)
            if _detect_oom(after_cleaned):
                self._abort_with_error(
                    FreebuffCrashError(
                        "Freebuff crashed with out-of-memory error during session takeover.",
                        raw_output=combined_raw,
                        exit_status=self._exit_status(),
                        reason="oom",
                    )
                )
            if not _FREEBUFF_INPUT_PROMPT_RE.search(after_cleaned):
                if eof_after or not self.handle.isalive():
                    self._abort_with_error(
                        FreebuffCrashError(
                            f"Freebuff exited unexpectedly during session takeover (exit_status={self._exit_status()}).",
                            raw_output=combined_raw,
                            exit_status=self._exit_status(),
                            reason="eof",
                        )
                    )
                self._abort_with_error(
                    FreebuffSessionConflictError(
                        "Failed to take over the active Freebuff session.",
                        raw_output=combined_raw,
                        prompt_text=cleaned,
                    )
                )
            cleaned = after_cleaned
            initial_raw = combined_raw
            eof = eof_after

        if not _FREEBUFF_INPUT_PROMPT_RE.search(cleaned):
            reason = "eof" if (eof or not self.handle.isalive()) else "startup_timeout"
            msg = (
                f"Freebuff exited unexpectedly during startup (exit_status={self._exit_status()})."
                if reason == "eof"
                else "Freebuff failed to reach the input prompt during startup."
            )
            self._abort_with_error(
                FreebuffCrashError(
                    msg,
                    raw_output=initial_raw,
                    exit_status=self._exit_status(),
                    reason=reason,
                )
            )
        
        # Select model if requested and not already selected
        if model and not self._model_selected:
            self.select_model(model)
            self._model_selected = True
            self._current_model = model
    
    def _drain_until_ready(self) -> tuple[str, bool]:
        """Read initial TUI output until prompt, conflict, OOM, EOF, or timeout."""
        if self._reader is None:
            return self._drain_output(5.0), False
        chunks: list[str] = []
        eof_seen = False
        deadline = self._now() + self.initial_timeout_s
        while True:
            remaining = deadline - self._now()
            if remaining <= 0:
                break
            data, eof = self._reader.read_chunk(min(0.1, remaining))
            if data:
                chunks.append(data)
                joined = "".join(chunks)
                cleaned = strip_terminal_noise(joined)
                if _FREEBUFF_INPUT_PROMPT_RE.search(cleaned):
                    self._sleep(0.2)
                    extra = self._reader.drain_nowait()
                    if extra:
                        chunks.append(extra)
                    break
                if _detect_oom(cleaned):
                    extra = self._reader.drain_nowait()
                    if extra:
                        chunks.append(extra)
                    break
                if _detect_session_conflict(cleaned):
                    self._sleep(0.15)
                    extra = self._reader.drain_nowait()
                    if extra:
                        chunks.append(extra)
                    break
            if eof or (self.handle is not None and not self.handle.isalive()):
                eof_seen = True
                extra = self._reader.drain_nowait()
                if extra:
                    chunks.append(extra)
                break
        return "".join(chunks), eof_seen

    def _drain_initial_output(self) -> str:
        """Read initial TUI render output, returning early once the input prompt is ready."""
        raw, _ = self._drain_until_ready()
        return raw
    
    def select_model(self, model_id: str) -> None:
        """Send /model command and navigate to select model_id.
        
        Raises:
            RuntimeError: If the requested model cannot be found or selected.
        """
        if not self.handle:
            raise RuntimeError("Session not spawned")
        
        # Send /model command
        self.handle.write("/model\n")
        time.sleep(1.5)
        
        # Read model list output
        self._drain_output(3.0)
        
        # Map model_id to display name for selection (verified via freebuff /model PTY menu)
        model_display_names = {
            "deepseek-v4.1-flash-efficient": "DeepSeek V4.1 Flash Efficient",
            "deepseek-v4.1-flash": "DeepSeek V4.1 Flash",
            "deepseek-v4.1-flash-fast": "DeepSeek V4.1 Flash Fast",
            "beam-1.0": "Beam 1.0",
            "solar-pro-4": "Solar Pro 4",
            "solar-mini-4.5": "Solar Mini 4.5",
            "nemotron-3.5-lightning": "Nemotron 3.5 Lightning",
            "flint-1.1": "Flint 1.1",
            "glyph-cluster": "Glyph Cluster",
        }
        
        target_name = model_display_names.get(model_id, model_id)
        
        # Navigate to the model using arrow keys
        # The model list is rendered with the current selection marked with "›"
        # We need to find the target model and navigate to it
        max_attempts = 20
        for _ in range(max_attempts):
            # Read current output to see what's selected
            current_output = strip_terminal_noise(self._drain_output(0.5))
            if target_name in current_output and "›" in current_output:
                lines = current_output.split("\n")
                for line in lines:
                    if "›" in line and target_name in line:
                        # Avoid matching Efficient/Fast variants when targeting DeepSeek V4.1 Flash
                        if target_name == "DeepSeek V4.1 Flash" and (
                            "Efficient" in line or "Fast" in line
                        ):
                            continue
                        # Target is selected, press Enter
                        self.handle.write("\r")
                        time.sleep(0.5)
                        return
            
            # Not selected yet, press down arrow
            self.handle.write("\x1b[B")  # Down arrow
            time.sleep(0.2)
        
        # If we couldn't find it, raise an error instead of proceeding with wrong model
        raise RuntimeError(f"Could not select model '{model_id}' (display name: '{target_name}') in Freebuff model menu after {max_attempts} attempts")
    
    def _drain_output(self, duration_s: float) -> str:
        """Read all available output for a duration."""
        if self._reader is not None:
            return self._reader.drain(duration_s)
        reader = _PtyReader(self.handle)
        try:
            return reader.drain(duration_s)
        finally:
            reader.stop()
    
    def _resolve_turn_conflict(
        self,
        raw: str,
        *,
        timeout_s: float,
        takeover_on_conflict: Optional[bool],
        on_session_conflict: Optional[Callable[[str], Optional[bool]]],
    ) -> tuple[str, bool, bool, bool, bool]:
        cleaned = strip_terminal_noise(raw)
        if not self._should_takeover_conflict(
            cleaned,
            takeover_on_conflict=takeover_on_conflict,
            on_session_conflict=on_session_conflict,
        ):
            self._abort_with_error(
                FreebuffSessionConflictError(
                    "Another interactive Freebuff session blocked the turn.",
                    raw_output=raw,
                    prompt_text=cleaned,
                )
            )
        self.handle.write(_takeover_sequence(cleaned))
        after_raw, timed_out, waiting_room, completed, eof_detected = (
            _wait_for_turn_completion_detail(
                self.handle,
                timeout_s=timeout_s,
                session_start_timeout_s=_DEFAULT_SESSION_START_TIMEOUT_S,
                _now=self._now,
                _sleep=self._sleep,
                reader=self._reader,
            )
        )
        combined = raw + after_raw
        if not self._closed and _detect_oom(combined):
            self._abort_with_error(
                FreebuffCrashError(
                    "Freebuff crashed with out-of-memory error after session takeover.",
                    raw_output=combined,
                    exit_status=self._exit_status(),
                    reason="oom",
                )
            )
        if not self._closed and _detect_session_conflict(after_raw):
            self._abort_with_error(
                FreebuffSessionConflictError(
                    "Failed to take over the active Freebuff session during turn.",
                    raw_output=combined,
                    prompt_text=cleaned,
                )
            )
        return combined, timed_out, waiting_room, completed, eof_detected

    def send_prompt(
        self,
        prompt: str,
        *,
        timeout_s: float = _DEFAULT_TURN_TIMEOUT_S,
        takeover_on_conflict: Optional[bool] = None,
        on_session_conflict: Optional[Callable[[str], Optional[bool]]] = None,
    ) -> FreebuffRunResult:
        """Send a prompt and wait for turn completion."""
        if not self.handle:
            raise RuntimeError("Session not spawned")

        # Send prompt (use \r to submit in OpenTUI; collapse embedded newlines so multi-line prompts don't prematurely submit)
        self.handle.write(prompt.replace("\r\n", " ").replace("\n", " ") + "\r")

        # Wait for completion
        raw, timed_out, waiting_room, completed, eof_detected = _wait_for_turn_completion_detail(
            self.handle,
            timeout_s=timeout_s,
            session_start_timeout_s=_DEFAULT_SESSION_START_TIMEOUT_S,
            _now=self._now,
            _sleep=self._sleep,
            reader=self._reader,
        )

        if not self._closed and _detect_oom(raw):
            self._abort_with_error(
                FreebuffCrashError(
                    "Freebuff crashed with out-of-memory error during turn.",
                    raw_output=raw,
                    exit_status=self._exit_status(),
                    reason="oom",
                )
            )

        if not self._closed and _detect_session_conflict(raw):
            raw, timed_out, waiting_room, completed, eof_detected = self._resolve_turn_conflict(
                raw,
                timeout_s=timeout_s,
                takeover_on_conflict=takeover_on_conflict,
                on_session_conflict=on_session_conflict,
            )

        if not self._closed and not waiting_room and not timed_out and not completed:
            if eof_detected or not self.handle.isalive():
                self._abort_with_error(
                    FreebuffCrashError(
                        f"Freebuff exited unexpectedly before completing the turn (exit_status={self._exit_status()}).",
                        raw_output=raw,
                        exit_status=self._exit_status(),
                        reason="eof",
                    )
                )

        # Extract conversation ID if present
        conv_id = _detect_conversation_id(raw)
        if conv_id:
            self.conversation_id = conv_id

        error = None
        if self._closed:
            error = "Turn interrupted"
        elif waiting_room:
            error = "Freebuff session limit exhausted"
        elif timed_out:
            error = "Turn timed out"
        return FreebuffRunResult(
            text=extract_cli_answer(raw),
            raw=raw,
            conversation_id=conv_id,
            exit_status=None,  # Process still alive
            timed_out=timed_out,
            error=error,
            waiting_room=waiting_room,
        )
    
    def close(self) -> Optional[str]:
        """Close the session, return final conversation ID."""
        self._closed = True
        if self.handle and self.handle.isalive():
            # Send Ctrl+C to exit gracefully
            self.handle.write("\x03")
            time.sleep(1)
            # Read final output for conversation ID
            final_output = self._drain_output(2.0)
            conv_id = _detect_conversation_id(final_output)
            if conv_id:
                self.conversation_id = conv_id
            with suppress(Exception):
                self.handle.terminate(force=True)
        if self._reader is not None:
            self._reader.stop()
        return self.conversation_id
    
    def __enter__(self):
        return self
    
    def __exit__(self, exc_type, exc_val, exc_tb):
        self.close()
        return False


__all__ = [
    "FreebuffCrashError",
    "FreebuffRunResult",
    "FreebuffSessionConflictError",
    "FreebuffWaitingRoomError",
    "FreebuffTurnTimeoutError",
    "FreebuffPtySession",
    "run_freebuff_turn",
    "strip_terminal_noise",
    "extract_cli_answer",
]