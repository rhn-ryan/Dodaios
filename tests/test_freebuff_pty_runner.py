"""Unit tests for Freebuff PTY runner with fake PTY."""

from __future__ import annotations

import time
from unittest.mock import MagicMock, patch

import pytest

from dodaios.freebuff.pty_runner import (
    FreebuffPtySession,
    FreebuffRunResult,
    FreebuffWaitingRoomError,
    _detect_conversation_id,
    _detect_waiting_room,
    _wait_for_turn_completion,
    extract_cli_answer,
    run_freebuff_turn,
    strip_terminal_noise,
)
from dodaios.terminal.backend import make_pty_backend


class FakePtyHandle:
    """Fake PTY handle for testing with phased output (session-based)."""
    
    def __init__(self, initial_output: str, response_output: str, exit_after: bool = True, final_output: str = ""):
        """
        initial_output: Output returned during initial drain (spawn)
        response_output: Output returned after prompt is sent
        exit_after: whether to simulate process exit after response
        final_output: Output returned on close (for conversation ID)
        """
        self.initial_output = initial_output
        self.response_output = response_output
        self.final_output = final_output
        self.exit_after = exit_after
        self.phase = "initial"  # initial -> waiting_for_prompt -> response -> final
        self.initial_drained = False
        self.closed = False
        self.written = []
    
    def read(self, size: int) -> str:
        if self.phase == "initial":
            self.phase = "waiting_for_prompt"
            self.initial_drained = True
            return self.initial_output
        
        elif self.phase == "waiting_for_prompt":
            # Return empty until prompt is written
            return ""
        
        elif self.phase == "response":
            self.phase = "final"
            return self.response_output
        
        elif self.phase == "final":
            if self.final_output:
                out = self.final_output
                self.final_output = ""
                return out
            if self.exit_after:
                raise EOFError("Process exited")
            return ""
        
        return ""
    
    def write(self, data: str) -> None:
        self.written.append(data)
        if self.phase == "waiting_for_prompt" and data.strip():
            # Prompt sent, switch to response phase
            self.phase = "response"
    
    def isalive(self) -> bool:
        return self.phase != "final" or not self.exit_after
    
    def terminate(self, force: bool = False) -> None:
        self.closed = True
    
    @property
    def exitstatus(self) -> int:
        return 0
    
    @property
    def pid(self) -> int:
        return 12345


class StreamingFakePtyHandle:
    """Fake PTY handle that streams output chunk by chunk (for _wait_for_turn_completion tests)."""
    
    def __init__(self, chunks: list[str], exit_after: bool = True):
        self.chunks = chunks
        self.exit_after = exit_after
        self.index = 0
        self.closed = False
    
    def read(self, size: int) -> str:
        if self.index >= len(self.chunks):
            if self.exit_after:
                raise EOFError("Process exited")
            return ""
        chunk = self.chunks[self.index]
        self.index += 1
        return chunk
    
    def write(self, data: str) -> None:
        pass
    
    def isalive(self) -> bool:
        return self.index < len(self.chunks) or not self.exit_after
    
    def terminate(self, force: bool = False) -> None:
        self.closed = True
    
    @property
    def exitstatus(self) -> int:
        return 0
    
    @property
    def pid(self) -> int:
        return 12345


class TestStripTerminalNoise:
    """Tests for ANSI stripping utilities."""
    
    def test_strip_osc_sequences(self):
        raw = "Hello\x1b]0;Title\x07World"
        assert strip_terminal_noise(raw) == "HelloWorld"
    
    def test_strip_csi_sequences(self):
        raw = "Hello\x1b[31mRed\x1b[0mWorld"
        assert strip_terminal_noise(raw) == "HelloRedWorld"
    
    def test_preserve_newlines_and_tabs(self):
        raw = "Line1\nLine2\tTabbed"
        assert strip_terminal_noise(raw) == "Line1\nLine2\tTabbed"


class TestExtractCliAnswer:
    """Tests for answer extraction from PTY transcript."""
    
    def test_extract_simple_answer(self):
        raw = "Prompt\n\nAnswer text here\n\nEnter a coding task"
        assert "Answer text here" in extract_cli_answer(raw)
    
    def test_extract_multiline_answer(self):
        raw = "Prompt\n\nLine 1\nLine 2\nLine 3\n\nEnter a coding task"
        result = extract_cli_answer(raw)
        assert "Line 1" in result
        assert "Line 2" in result
        assert "Line 3" in result
    
    def test_cr_overwrite_handling(self):
        # Simulates spinner: \r overwrites same line
        raw = "Thinking⠋\rThinking⠙\rFinal answer\n\nEnter a coding task"
        result = extract_cli_answer(raw)
        assert "Final answer" in result
        assert "Thinking" not in result
    
    def test_braille_spinner_removed(self):
        # Braille spinner removed by extract_cli_answer (not strip_terminal_noise)
        raw = "Thinking⠋\rThinking⠙\rDone\n\nEnter a coding task"
        result = extract_cli_answer(raw)
        assert "⠋" not in result
        assert "⠙" not in result
        assert "Done" in result


class TestExtractCliAnswer:
    """Tests for answer extraction from PTY transcript."""
    
    def test_extract_simple_answer(self):
        raw = "Prompt\n\nAnswer text here\n\nEnter a coding task"
        assert "Answer text here" in extract_cli_answer(raw)
    
    def test_extract_multiline_answer(self):
        raw = "Prompt\n\nLine 1\nLine 2\nLine 3\n\nEnter a coding task"
        result = extract_cli_answer(raw)
        assert "Line 1" in result
        assert "Line 2" in result
        assert "Line 3" in result
    
    def test_cr_overwrite_handling(self):
        # Simulates spinner: \r overwrites same line
        raw = "Thinking⠋\rThinking⠙\rFinal answer\n\nEnter a coding task"
        result = extract_cli_answer(raw)
        assert "Final answer" in result
        assert "Thinking" not in result


class TestDetectConversationId:
    """Tests for conversation ID extraction."""
    
    def test_detects_valid_id(self):
        raw = "To continue this session later, run:\nfreebuff --continue 2026-12-02T18-10-42.274Z"
        assert _detect_conversation_id(raw) == "2026-12-02T18-10-42.274Z"
    
    def test_returns_none_when_absent(self):
        raw = "Some output without conversation id"
        assert _detect_conversation_id(raw) is None


class TestDetectWaitingRoom:
    """Tests for waiting room modal detection."""
    
    def test_detects_waiting_room(self):
        raw = "Not enough hours for DeepSeek V4.1 Flash Fast: an hour on it takes 3 hours. Choose another model or visit https://freebuff.com/plans."
        assert _detect_waiting_room(raw) is True
    
    def test_no_false_positive(self):
        raw = "Normal model response without waiting room"
        assert _detect_waiting_room(raw) is False


class TestWaitForTurnCompletion:
    """Tests for turn completion detection with fake PTY."""
    
    def test_normal_completion(self):
        """Turn completes when input prompt returns."""
        handle = StreamingFakePtyHandle([
            "Starting your model session… Your message is saved.\n",
            "Here is the answer to your question.\n",
            "\nEnter a coding task or / for commands",
        ])
        
        raw, timed_out, waiting_room = _wait_for_turn_completion(
            handle, timeout_s=10.0, session_start_timeout_s=5.0
        )
        
        assert not timed_out
        assert not waiting_room
        assert "Here is the answer" in raw
        assert "Enter a coding task" in raw
    
    def test_waiting_room_detection(self):
        """Waiting room modal detected during turn."""
        handle = StreamingFakePtyHandle([
            "Starting your model session…\n",
            "Not enough hours for DeepSeek V4.1 Flash Fast: an hour on it takes 3 hours. Choose another model or visit https://freebuff.com/plans.",
        ], exit_after=False)
        
        raw, timed_out, waiting_room = _wait_for_turn_completion(
            handle, timeout_s=10.0, session_start_timeout_s=5.0
        )
        
        assert waiting_room
        assert "Not enough hours" in raw
    
    def test_timeout(self):
        """Turn times out when no completion signal."""
        handle = StreamingFakePtyHandle([
            "Starting your model session…\n",
            "Still thinking...\n",
        ], exit_after=False)
        
        raw, timed_out, waiting_room = _wait_for_turn_completion(
            handle, timeout_s=0.5, session_start_timeout_s=0.3
        )
        
        assert timed_out
        assert not waiting_room


class TestFreebuffPtySession:
    """Tests for FreebuffPtySession with fake PTY."""
    
    def test_spawn_and_send_prompt(self):
        """Session spawns, sends prompt, receives answer."""
        initial = "╭────────────────────────────────────╮\n│ Enter a coding task or / for commands │\n╰────────────────────────────────────╯\nDeepSeek V4.1 Flash • high"
        response = "Starting your model session…\nHere is the answer.\n\nEnter a coding task or / for commands"
        
        with patch("dodaios.terminal.backend.make_pty_backend") as mock_backend:
            fake_handle = FakePtyHandle(
                initial_output=initial,
                response_output=response,
            )
            mock_backend.return_value.spawn.return_value = fake_handle
            
            session = FreebuffPtySession(cwd="/tmp")
            session.spawn()
            
            result = session.send_prompt("hello world", timeout_s=10.0)
            
            assert not result.timed_out
            assert not result.waiting_room
            assert "Here is the answer" in result.text
            assert result.conversation_id is None  # Not in this output
            # Verify prompt was delivered to PTY
            assert any("hello world" in w for w in fake_handle.written), f"Prompt not written: {fake_handle.written}"
    
    def test_waiting_room_error(self):
        """Session detects waiting room and returns error."""
        initial = "╭────────────────────────────────────╮\n│ Enter a coding task or / for commands │\n╰────────────────────────────────────╯"
        response = "Starting your model session…\nNot enough hours for DeepSeek V4.1 Flash Fast: an hour on it takes 3 hours. Choose another model or visit https://freebuff.com/plans."
        
        with patch("dodaios.terminal.backend.make_pty_backend") as mock_backend:
            mock_backend.return_value.spawn.return_value = FakePtyHandle(
                initial_output=initial,
                response_output=response,
                exit_after=False,
            )
            
            session = FreebuffPtySession(cwd="/tmp")
            session.spawn()
            
            result = session.send_prompt("hello world", timeout_s=10.0)
            
            assert result.waiting_room
            assert result.error is not None
            assert "Not enough hours" in result.raw
    
    def test_conversation_id_captured_on_close(self):
        """Conversation ID extracted when session closes."""
        initial = "╭────────────────────────────────────╮\n│ Enter a coding task or / for commands │\n╰────────────────────────────────────╯"
        response = "Starting your model session…\nAnswer here.\n\nEnter a coding task or / for commands"
        final = "To continue this session later, run:\nfreebuff --continue 2026-12-02T18-10-42.274Z"
        
        with patch("dodaios.terminal.backend.make_pty_backend") as mock_backend:
            mock_backend.return_value.spawn.return_value = FakePtyHandle(
                initial_output=initial,
                response_output=response,
                final_output=final,
            )
            
            session = FreebuffPtySession(cwd="/tmp")
            session.spawn()
            
            result = session.send_prompt("hello", timeout_s=10.0)
            conv_id = session.close()
            
            assert conv_id == "2026-12-02T18-10-42.274Z"
            assert session.conversation_id == "2026-12-02T18-10-42.274Z"
    
    def test_resume_conversation(self):
        """Session can resume with existing conversation ID."""
        initial = "╭────────────────────────────────────╮\n│ Enter a coding task or / for commands │\n╰────────────────────────────────────╯\nResumed conversation"
        
        with patch("dodaios.terminal.backend.make_pty_backend") as mock_backend:
            mock_backend.return_value.spawn.return_value = FakePtyHandle(
                initial_output=initial,
                response_output="",
            )
            
            session = FreebuffPtySession(cwd="/tmp")
            session.conversation_id = "2026-12-02T18-10-42.274Z"
            session.spawn()
            
            # Verify --continue was passed
            spawn_call = mock_backend.return_value.spawn.call_args
            argv = spawn_call.kwargs["argv"]
            assert "--continue" in argv
            assert "2026-12-02T18-10-42.274Z" in argv
    
    def test_interrupt_turn(self):
        """Interrupting a turn cleans up session and reports interruption."""
        initial = "╭────────────────────────────────────╮\n│ Enter a coding task or / for commands │\n╰────────────────────────────────────╯"
        # Response never returns to input prompt (simulating long-running)
        response = "Starting your model session…\nStill processing..."
        
        with patch("dodaios.terminal.backend.make_pty_backend") as mock_backend:
            fake_handle = FakePtyHandle(
                initial_output=initial,
                response_output=response,
                exit_after=False,
            )
            mock_backend.return_value.spawn.return_value = fake_handle
            
            session = FreebuffPtySession(cwd="/tmp")
            session.spawn()
            
            # Send prompt but interrupt before completion
            # We simulate interruption by closing the session early
            result = session.send_prompt("long running task", timeout_s=0.1)  # Very short timeout
            
            # Should time out
            assert result.timed_out
            assert result.error is not None
            assert "timed out" in result.error.lower()
            
            # Close should still work and clean up
            conv_id = session.close()
            assert conv_id is None  # No conversation ID in this output
            assert fake_handle.closed or not fake_handle.isalive()
    
    def test_external_interrupt_during_turn(self):
        """External interrupt (e.g., cancellation) during active turn cleans up session."""
        initial = "╭────────────────────────────────────╮\n│ Enter a coding task or / for commands │\n╰────────────────────────────────────╯"
        # Long response that never returns to input prompt (simulating stuck turn)
        response = "Starting your model session…\nProcessing...\n" + "x" * 1000
        
        with patch("dodaios.terminal.backend.make_pty_backend") as mock_backend:
            fake_handle = FakePtyHandle(
                initial_output=initial,
                response_output=response,
                exit_after=False,
            )
            mock_backend.return_value.spawn.return_value = fake_handle
            
            session = FreebuffPtySession(cwd="/tmp")
            session.spawn()
            
            # Start a turn - this will call send_prompt which waits for completion
            # We simulate an external interrupt by calling close() from another "thread"
            # In the test, we'll call close() directly after spawning the turn
            # The send_prompt will be waiting for input prompt that never comes
            
            # Send prompt (this starts the wait)
            import threading
            result_container = {}
            
            def run_turn():
                result_container['result'] = session.send_prompt("long task", timeout_s=10.0)
            
            turn_thread = threading.Thread(target=run_turn)
            turn_thread.start()
            
            # Give the turn a moment to start waiting
            time.sleep(0.1)
            
            # Now externally interrupt by closing the session
            # This simulates a cancellation signal
            conv_id = session.close()
            
            # Wait for turn to finish (it should exit due to PTY closure)
            turn_thread.join(timeout=2.0)
            
            # Session should be cleaned up
            assert fake_handle.closed or not fake_handle.isalive()
            assert conv_id is None
            
            # Verify Ctrl+C was sent to PTY on interrupt
            assert any("\x03" in w for w in fake_handle.written), "Ctrl+C not sent on interrupt"
            
            # The turn should have completed (timed out or errored) due to PTY closure
            if 'result' in result_container:
                result = result_container['result']
                # Either timed out or errored due to PTY closure
                assert result.timed_out or result.error is not None


class TestRunFreebuffTurn:
    """Tests for the run_freebuff_turn convenience function."""
    
    def test_basic_run(self):
        """Basic turn execution via run_freebuff_turn."""
        initial = "TUI startup output\nEnter a coding task or / for commands"
        response = "Starting your model session…\nAnswer text\n\nEnter a coding task or / for commands\nTo continue this session later, run:\nfreebuff --continue 2026-12-02T18-10-42.274Z"
        
        with patch("dodaios.terminal.backend.make_pty_backend") as mock_backend:
            mock_backend.return_value.spawn.return_value = FakePtyHandle(
                initial_output=initial,
                response_output=response,
            )
            
            result = run_freebuff_turn(
                prompt="test prompt",
                model="deepseek-v4.1-flash-efficient",
                cwd="/tmp",
                timeout_s=10.0,
            )
            
            assert isinstance(result, FreebuffRunResult)
            assert "Answer text" in result.text
            assert result.conversation_id == "2026-12-02T18-10-42.274Z"
            assert not result.timed_out
            assert not result.waiting_room
    
    def test_spawn_failure_returns_error(self):
        """Spawn failure returns error result."""
        with patch("dodaios.terminal.backend.make_pty_backend") as mock_backend:
            mock_backend.return_value.spawn.side_effect = RuntimeError("No PTY backend")
            
            result = run_freebuff_turn(
                prompt="test",
                cwd="/tmp",
                timeout_s=10.0,
            )
            
            assert result.error == "No PTY backend"
            assert result.text == ""


if __name__ == "__main__":
    pytest.main([__file__, "-v"])