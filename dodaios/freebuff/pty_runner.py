"""Drive Freebuff's interactive TUI over a PTY.

Freebuff has no headless/JSON mode; it only runs as a full-screen TUI (OpenTUI-based).
This runner spawns Freebuff in a PTY, sends prompts, detects turn completion by
waiting for the input prompt to return, and handles session-limited model waiting rooms.
"""
from __future__ import annotations

import queue
import re
import threading
import time
from contextlib import suppress
from dataclasses import dataclass
from typing import Callable, Mapping, Optional

from dodaios.google_cli.pty_runner import (
    PtyRunResult,
    extract_cli_answer,
    run_cli_over_pty,
    strip_terminal_noise,
)
from dodaios.agent_chat.model_fallback import LimitSignal


# Freebuff-specific ANSI patterns
_FREEBUFF_INPUT_PROMPT_RE = re.compile(r"Enter a coding task or / for commands")
_FREEBUFF_WAITING_ROOM_RE = re.compile(r"Not enough hours for .+? Choose another model or visit https://freebuff\.com/plans")
_FREEBUFF_MODEL_SESSION_START_RE = re.compile(r"Starting your model session")
_FREEBUFF_CONVERSATION_ID_RE = re.compile(r"freebuff --continue ([0-9TZ\-\.]+)")

# Default timeouts
_DEFAULT_TURN_TIMEOUT_S = 120.0
_DEFAULT_SESSION_START_TIMEOUT_S = 30.0
_POLL_INTERVAL_S = 0.1


class FreebuffWaitingRoomError(LimitSignal):
    """Raised when Freebuff shows the session-limit exhausted modal."""
    
    def __init__(self, model: str, raw_output: str):
        self.model = model
        self.raw_output = raw_output
        super().__init__(f"Freebuff session limit exhausted for model '{model}': waiting room modal displayed")


class FreebuffTurnTimeoutError(RuntimeError):
    """Raised when a turn doesn't complete within the timeout."""
    pass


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
    return bool(_FREEBUFF_WAITING_ROOM_RE.search(raw))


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
    owns_reader = reader is None
    active_reader = reader or _PtyReader(handle)
    chunks: list[str] = []
    deadline = _now() + timeout_s
    session_start_deadline = _now() + session_start_timeout_s
    session_started = False
    session_start_offset = 0
    waiting_room_detected = False
    
    try:
        while True:
            now = _now()
            if now >= deadline:
                return "".join(chunks), True, waiting_room_detected
            if not session_started and now >= session_start_deadline:
                return "".join(chunks), True, waiting_room_detected

            remaining = max(0.01, min(_POLL_INTERVAL_S, deadline - now))
            data, eof = active_reader.read_chunk(remaining)

            if data:
                chunks.append(data)
                raw_so_far = "".join(chunks)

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
                if session_started and _FREEBUFF_INPUT_PROMPT_RE.search(raw_so_far, session_start_offset):
                    _sleep(0.3)
                    extra = active_reader.drain_nowait()
                    if extra:
                        chunks.append(extra)
                    break
            elif eof or not handle.isalive():
                extra = active_reader.drain_nowait()
                if extra:
                    chunks.append(extra)
                break
    finally:
        if owns_reader:
            active_reader.stop()

    return "".join(chunks), False, waiting_room_detected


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
        _now/_sleep: Time seams for testing
    
    Returns:
        FreebuffRunResult with answer text, raw transcript, conversation_id, etc.
    """
    # Use a session for proper interactive driving
    session = FreebuffPtySession(
        cwd=cwd or "/tmp",
        env=env,
        backend=backend,
        on_spawn=on_spawn,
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
            raw="",
            conversation_id=None,
            exit_status=None,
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
    ):
        self.cwd = cwd
        self.env = env
        self.backend = backend
        self.on_spawn = on_spawn
        self.handle = None
        self._reader: Optional[_PtyReader] = None
        self._closed = False
        self.conversation_id: Optional[str] = None
        self._model_selected = False
        self._current_model: Optional[str] = None
    
    def spawn(self, *, model: Optional[str] = None) -> None:
        """Spawn Freebuff PTY. Optionally select model on first spawn."""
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
        
        # Wait for initial TUI to render (stop early once input prompt appears)
        self._drain_initial_output()
        
        # Select model if requested and not already selected
        if model and not self._model_selected:
            self.select_model(model)
            self._model_selected = True
            self._current_model = model
    
    def _drain_initial_output(self) -> str:
        """Read initial TUI render output, returning early once the input prompt is ready."""
        if self._reader is None:
            return self._drain_output(5.0)
        chunks: list[str] = []
        deadline = time.monotonic() + 7.0
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                break
            data, eof = self._reader.read_chunk(min(0.1, remaining))
            if data:
                chunks.append(data)
                if _FREEBUFF_INPUT_PROMPT_RE.search("".join(chunks)):
                    time.sleep(0.2)
                    extra = self._reader.drain_nowait()
                    if extra:
                        chunks.append(extra)
                    break
            if eof:
                break
        return "".join(chunks)
    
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
        
        # Map model_id to display name for selection
        model_display_names = {
            "deepseek-v4.1-flash-efficient": "DeepSeek V4.1 Flash Efficient",
            "beam-1.0": "Beam 1.0",
            "deepseek-v4.1-flash": "DeepSeek V4.1 Flash",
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
                        # Avoid matching "DeepSeek V4.1 Flash Efficient" when targeting "DeepSeek V4.1 Flash"
                        if target_name == "DeepSeek V4.1 Flash" and "Efficient" in line:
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
    
    def send_prompt(
        self,
        prompt: str,
        *,
        timeout_s: float = _DEFAULT_TURN_TIMEOUT_S,
    ) -> FreebuffRunResult:
        """Send a prompt and wait for turn completion."""
        if not self.handle:
            raise RuntimeError("Session not spawned")
        
        # Send prompt (use \r to submit in OpenTUI; collapse embedded newlines so multi-line prompts don't prematurely submit)
        self.handle.write(prompt.replace("\r\n", " ").replace("\n", " ") + "\r")
        
        # Wait for completion
        raw, timed_out, waiting_room = _wait_for_turn_completion(
            self.handle,
            timeout_s=timeout_s,
            session_start_timeout_s=_DEFAULT_SESSION_START_TIMEOUT_S,
            reader=self._reader,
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
    "FreebuffRunResult",
    "FreebuffWaitingRoomError",
    "FreebuffTurnTimeoutError",
    "FreebuffPtySession",
    "run_freebuff_turn",
    "strip_terminal_noise",
    "extract_cli_answer",
]