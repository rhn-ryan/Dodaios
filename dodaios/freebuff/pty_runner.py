"""Drive Freebuff's interactive TUI over a PTY.

Freebuff has no headless/JSON mode; it only runs as a full-screen TUI (OpenTUI-based).
This runner spawns Freebuff in a PTY, sends prompts, detects turn completion by
waiting for the input prompt to return, and handles session-limited model waiting rooms.
"""
from __future__ import annotations

import re
import time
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


def _wait_for_turn_completion(
    handle,
    *,
    timeout_s: float,
    session_start_timeout_s: float,
    _now: Callable[[], float] = time.monotonic,
    _sleep: Callable[[float], None] = time.sleep,
) -> tuple[str, bool, bool]:
    """
    Read PTY output until turn completes or times out.
    
    Returns: (raw_output, timed_out, waiting_room_detected)
    """
    chunks: list[str] = []
    deadline = _now() + timeout_s
    session_start_deadline = _now() + session_start_timeout_s
    session_started = False
    waiting_room_detected = False
    
    while True:
        if _now() >= deadline:
            return "".join(chunks), True, waiting_room_detected
        
        try:
            data = handle.read(8192)
        except EOFError:
            break
        
        if data:
            chunks.append(data)
            raw_so_far = "".join(chunks)
            
            # Check for waiting room modal (can appear at any time)
            if _detect_waiting_room(raw_so_far):
                waiting_room_detected = True
                # Don't break immediately; let it capture the full modal
            
            # Detect session start
            if not session_started and _FREEBUFF_MODEL_SESSION_START_RE.search(raw_so_far):
                session_started = True
                # Extend deadline for the actual model response
                deadline = _now() + timeout_s
            
            # Check for turn completion: return to input prompt
            if session_started and _FREEBUFF_INPUT_PROMPT_RE.search(raw_so_far):
                # Give a brief moment for any trailing output
                _sleep(0.3)
                try:
                    extra = handle.read(8192)
                    if extra:
                        chunks.append(extra)
                except EOFError:
                    pass
                break
                
        elif not handle.isalive():
            break
        else:
            _sleep(_POLL_INTERVAL_S)
    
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
        
        if self.on_spawn:
            with suppress(Exception):
                self.on_spawn(int(getattr(self.handle, "pid", 0) or 0))
        
        # Wait for initial TUI to render
        time.sleep(2)
        self._drain_initial_output()
        
        # Select model if requested and not already selected
        if model and not self._model_selected:
            self.select_model(model)
            self._model_selected = True
            self._current_model = model
    
    def _drain_initial_output(self) -> str:
        """Read and discard initial TUI render output."""
        chunks = []
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            try:
                data = self.handle.read(8192)
                if data:
                    chunks.append(data)
                elif not self.handle.isalive():
                    break
                else:
                    time.sleep(0.05)
            except EOFError:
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
            current_output = self._drain_output(0.5)
            if target_name in current_output and "›" in current_output:
                # Check if our target is the selected one
                lines = current_output.split("\n")
                for line in lines:
                    if target_name in line and "›" in line:
                        # Target is selected, press Enter
                        self.handle.write("\n")
                        time.sleep(0.5)
                        return
            
            # Not selected yet, press down arrow
            self.handle.write("\x1b[B")  # Down arrow
            time.sleep(0.2)
        
        # If we couldn't find it, raise an error instead of proceeding with wrong model
        raise RuntimeError(f"Could not select model '{model_id}' (display name: '{target_name}') in Freebuff model menu after {max_attempts} attempts")
    
    def _drain_output(self, duration_s: float) -> str:
        """Read all available output for a duration."""
        chunks = []
        deadline = time.monotonic() + duration_s
        while time.monotonic() < deadline:
            try:
                data = self.handle.read(8192)
                if data:
                    chunks.append(data)
                elif not self.handle.isalive():
                    break
                else:
                    time.sleep(0.05)
            except EOFError:
                break
        return "".join(chunks)
    
    def send_prompt(
        self,
        prompt: str,
        *,
        timeout_s: float = _DEFAULT_TURN_TIMEOUT_S,
    ) -> FreebuffRunResult:
        """Send a prompt and wait for turn completion."""
        if not self.handle:
            raise RuntimeError("Session not spawned")
        
        # Send prompt
        self.handle.write(prompt + "\n")
        
        # Wait for completion
        raw, timed_out, waiting_room = _wait_for_turn_completion(
            self.handle,
            timeout_s=timeout_s,
            session_start_timeout_s=_DEFAULT_SESSION_START_TIMEOUT_S,
        )
        
        # Extract conversation ID if present
        conv_id = _detect_conversation_id(raw)
        if conv_id:
            self.conversation_id = conv_id
        
        return FreebuffRunResult(
            text=extract_cli_answer(raw),
            raw=raw,
            conversation_id=conv_id,
            exit_status=None,  # Process still alive
            timed_out=timed_out,
            error="Turn timed out" if timed_out else None,
            waiting_room=waiting_room,
        )
    
    def close(self) -> Optional[str]:
        """Close the session, return final conversation ID."""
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
        return self.conversation_id
    
    def __enter__(self):
        return self
    
    def __exit__(self, exc_type, exc_val, exc_tb):
        self.close()
        return False


from contextlib import suppress

__all__ = [
    "FreebuffRunResult",
    "FreebuffWaitingRoomError",
    "FreebuffTurnTimeoutError",
    "FreebuffPtySession",
    "run_freebuff_turn",
    "strip_terminal_noise",
    "extract_cli_answer",
]