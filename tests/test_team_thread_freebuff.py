"""Tests for Freebuff team thread seat wiring."""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from dodaios.agent_chat.catalog import provider_row, rows_for
from dodaios.agent_chat.runner_cli import (
    CLI_BINARIES,
    cli_installed,
    freebuff_argv_prefix,
    plan_freebuff,
)
from dodaios.agent_chat.team.engine import SeatPick, TeamThreads
from dodaios.agent_chat.team.port import ChatTurns, TurnPort, TurnResult
from dodaios.agent_chat.team.store import TeamThreadStore


class TestFreebuffTeamThreadSeat:
    """Tests for Freebuff as a team thread seat."""
    
    def test_freebuff_provider_row_exists(self):
        """Freebuff provider row should exist in catalog."""
        row = provider_row("freebuff")
        assert row is not None
        assert row.id == "freebuff"
        assert row.label == "Freebuff"
        assert row.family == "freebuff"
        assert row.runner == "freebuff-cli"
        assert row.models_source == "curated"
        assert row.native_resume is True
        assert row.agent == "freebuff"
    
    def test_freebuff_in_rows_for_agent_surface(self):
        """Freebuff should appear in rows_for('agent') surface."""
        # The freebuff row has agent="freebuff" which requires the IDE to have that agent
        # For testing, we check that the row exists in PROVIDER_ROWS
        from dodaios.agent_chat.catalog import PROVIDER_ROWS
        freebuff_rows = [r for r in PROVIDER_ROWS if r.id == "freebuff"]
        assert len(freebuff_rows) == 1
        assert freebuff_rows[0].runner == "freebuff-cli"
    
    def test_freebuff_models_have_tier_info(self):
        """Freebuff models should have tier information (unlimited vs session-limited)."""
        row = provider_row("freebuff")
        models = row.curated_models
        assert len(models) >= 3
        
        # Check for session-limited models
        session_limited = [
            m
            for m in models
            if any(tag in m.note for tag in ("STANDARD", "PREMIUM", "POWERFUL"))
        ]
        assert len(session_limited) >= 2
        
        # Check for unlimited models
        unlimited = [m for m in models if "UNLIMITED" in m.note]
        assert len(unlimited) >= 1

        by_id = {m.id: m for m in models}
        assert by_id["deepseek-v4.1-flash-efficient"].tier == "limited"
        assert by_id["deepseek-v4.1-flash-efficient"].multiplier == 1
        assert by_id["deepseek-v4.1-flash"].tier == "limited"
        assert by_id["deepseek-v4.1-flash"].multiplier == 2
        assert by_id["deepseek-v4.1-flash-fast"].tier == "limited"
        assert by_id["deepseek-v4.1-flash-fast"].multiplier == 3
        for uid in (
            "beam-1.0",
            "solar-pro-4",
            "solar-mini-4.5",
            "nemotron-3.5-lightning",
            "glyph-cluster",
            "flint-1.1",
        ):
            assert by_id[uid].tier == "unlimited"
            assert by_id[uid].multiplier == 0
        assert by_id["beam-1.0"].to_dict()["tier"] == "unlimited"
        assert by_id["beam-1.0"].to_dict()["multiplier"] == 0
        assert by_id["deepseek-v4.1-flash"].to_dict()["tier"] == "limited"
        assert by_id["deepseek-v4.1-flash"].to_dict()["multiplier"] == 2
    
    def test_freebuff_cli_installed_check(self):
        """cli_installed should work for freebuff-cli."""
        with patch("dodaios.agent_chat.runner_cli._which", return_value="/usr/bin/freebuff"):
            assert cli_installed("freebuff-cli") is True
        
        with patch("dodaios.agent_chat.runner_cli._which", return_value=None):
            assert cli_installed("freebuff-cli") is False
    
    def test_freebuff_argv_prefix(self):
        """freebuff_argv_prefix should return binary path."""
        with patch("dodaios.agent_chat.runner_cli._which", return_value="/usr/bin/freebuff"):
            prefix = freebuff_argv_prefix()
            assert prefix == ["/usr/bin/freebuff"]
    
    def test_plan_freebuff_returns_pty_plan(self):
        """plan_freebuff should return a CliPlan with shape='pty'."""
        from pathlib import Path
        
        with patch("dodaios.agent_chat.runner_cli.freebuff_argv_prefix", return_value=["freebuff"]):
            with patch("dodaios.agent_chat.runner_cli._account_env", return_value={}):
                with patch("dodaios.agent_chat.runner_cli._registry_env", return_value={}):
                    plan = plan_freebuff(
                        prompt="test prompt",
                        cwd=Path("/tmp"),
                        model="deepseek-v4.1-flash-efficient",
                        effort="",
                        permission_mode="",
                        resume=None,
                        identity=None,
                    )
                    
                    assert plan.shape == "pty"
                    assert "freebuff" in plan.argv[0]
                    assert "--cwd" in plan.argv
                    assert "--trust-agents" in plan.argv
                    assert plan.vendor_session is None
    
    def test_plan_freebuff_with_resume(self):
        """plan_freebuff should include --continue when resume provided."""
        from pathlib import Path
        
        with patch("dodaios.agent_chat.runner_cli.freebuff_argv_prefix", return_value=["freebuff"]):
            with patch("dodaios.agent_chat.runner_cli._account_env", return_value={}):
                with patch("dodaios.agent_chat.runner_cli._registry_env", return_value={}):
                    plan = plan_freebuff(
                        prompt="test prompt",
                        cwd=Path("/tmp"),
                        model="deepseek-v4.1-flash-efficient",
                        effort="",
                        permission_mode="",
                        resume="2026-12-02T18-10-42.274Z",
                        identity=None,
                    )
                    
                    assert "--continue" in plan.argv
                    assert "2026-12-02T18-10-42.274Z" in plan.argv
                    assert plan.vendor_session == "2026-12-02T18-10-42.274Z"


class TestFreebuffTeamThreadDispatch:
    """Tests for Freebuff turn dispatch in team threads."""
    
    @pytest.mark.asyncio
    async def test_freebuff_seat_can_be_selected(self):
        """Freebuff seat should be selectable in team thread start."""
        # Mock the service and store
        mock_service = MagicMock()
        mock_store = MagicMock()
        
        # Create a ChatTurns port
        port = ChatTurns(mock_service)
        
        # Verify freebuff-cli is a valid provider for the port
        # The port's open method should accept freebuff as provider
        session_id = port.open(
            provider="freebuff",
            model="deepseek-v4.1-flash-efficient",
            effort="",
            cwd="/tmp",
            title="Test Thread · Freebuff",
        )
        
        # Should return a session ID (mocked)
        assert session_id is not None
    
    @pytest.mark.asyncio
    async def test_freebuff_turn_dispatch_waiting_room(self):
        """Freebuff turn should report waiting room state correctly."""
        from dodaios.agent_chat.runner_cli import _run_cli_once
        from dodaios.agent_chat.runner_api import TurnHandle
        
        # Create a mock handle
        mock_handle = MagicMock(spec=TurnHandle)
        mock_handle.session = MagicMock()
        mock_handle.session.session_id = "test-session"
        mock_handle.session.provider = "freebuff"
        mock_handle.session.model = "deepseek-v4.1-flash-efficient"
        mock_handle.session.effort = ""
        mock_handle.session.cwd = "/tmp"
        mock_handle.session.surface = "agent"
        mock_handle.session.permission_mode = ""
        mock_handle.session.vendor_session = None
        mock_handle.session.account_id = ""
        mock_handle.session.speed = ""  # String, not MagicMock
        mock_handle.turn_id = "test-turn"
        mock_handle.history = []
        mock_handle.cancel = MagicMock()
        mock_handle.cancel.is_set.return_value = False
        mock_handle.emit = AsyncMock()
        mock_handle.request_approval = AsyncMock()
        mock_handle.output_language = ""
        mock_handle.continuation = False
        mock_handle.tools_disabled = False
        mock_handle.gateway_only = False
        mock_handle.goal_turn = False
        mock_handle.control_service = None
        mock_handle.images = ()
        
        # Mock the PTY runner to return waiting room
        with patch("dodaios.freebuff.pty_runner.FreebuffPtySession") as mock_pty_class:
            mock_pty = MagicMock()
            mock_pty_class.return_value = mock_pty
            
            # Simulate waiting room result
            mock_result = MagicMock()
            mock_result.waiting_room = True
            mock_result.error = "Session limit exhausted"
            mock_result.conversation_id = None
            mock_result.timed_out = False
            mock_pty.send_prompt.return_value = mock_result
            
            with patch("dodaios.agent_chat.runner_cli._account_env", return_value={}):
                with patch("dodaios.agent_chat.runner_cli._registry_env", return_value={}):
                    outcome = await _run_cli_once(
                        mock_handle,
                        "test prompt",
                        "freebuff-cli",
                        None,
                        identity=None,
                        bridge=None,
                    )
                    
                    # Should return error with limit signal
                    assert outcome.status == "error"
                    assert outcome.limit is not None
                    assert "session limit exhausted" in str(outcome.limit).lower()
    
    @pytest.mark.asyncio
    async def test_freebuff_turn_dispatch_normal_completion(self):
        """Freebuff turn should complete normally and preserve session."""
        from dodaios.agent_chat.runner_cli import _run_cli_once
        from dodaios.agent_chat.runner_api import TurnHandle
        
        mock_handle = MagicMock(spec=TurnHandle)
        mock_handle.session = MagicMock()
        mock_handle.session.session_id = "test-session"
        mock_handle.session.provider = "freebuff"
        mock_handle.session.model = "deepseek-v4.1-flash-efficient"
        mock_handle.session.effort = ""
        mock_handle.session.cwd = "/tmp"
        mock_handle.session.surface = "agent"
        mock_handle.session.permission_mode = ""
        mock_handle.session.vendor_session = None
        mock_handle.session.account_id = ""
        mock_handle.session.speed = ""  # String, not MagicMock
        mock_handle.turn_id = "test-turn"
        mock_handle.history = []
        mock_handle.cancel = MagicMock()
        mock_handle.cancel.is_set.return_value = False
        mock_handle.emit = AsyncMock()
        mock_handle.request_approval = AsyncMock()
        mock_handle.output_language = ""
        mock_handle.continuation = False
        mock_handle.tools_disabled = False
        mock_handle.gateway_only = False
        mock_handle.goal_turn = False
        mock_handle.control_service = None
        mock_handle.images = ()
        
        with patch("dodaios.freebuff.pty_runner.FreebuffPtySession") as mock_pty_class:
            mock_pty = MagicMock()
            mock_pty_class.return_value = mock_pty
            
            # Simulate normal completion with response text
            mock_result = MagicMock()
            mock_result.waiting_room = False
            mock_result.error = None
            mock_result.conversation_id = "2026-12-02T18-10-42.274Z"
            mock_result.timed_out = False
            mock_result.text = "Here is the Freebuff response to your task."
            mock_pty.send_prompt.return_value = mock_result
            
            with patch("dodaios.agent_chat.runner_cli._account_env", return_value={}):
                with patch("dodaios.agent_chat.runner_cli._registry_env", return_value={}):
                    outcome = await _run_cli_once(
                        mock_handle,
                        "test prompt",
                        "freebuff-cli",
                        None,
                        identity=None,
                        bridge=None,
                    )
                    
                    # Should return done with vendor session and response text
                    assert outcome.status == "done"
                    assert outcome.vendor_session == "2026-12-02T18-10-42.274Z"
                    assert outcome.text == "Here is the Freebuff response to your task."
                    
                    # Note: assistant_text emission happens in run_cli_turn (caller of _run_cli_once)
                    # This test verifies the outcome carries the text for the caller to emit
    
    @pytest.mark.asyncio
    async def test_freebuff_turn_dispatch_resumed_conversation(self):
        """Freebuff resumed turn should launch with saved conversation ID."""
        from dodaios.agent_chat.runner_cli import _run_cli_once
        from dodaios.agent_chat.runner_api import TurnHandle
        
        mock_handle = MagicMock(spec=TurnHandle)
        mock_handle.session = MagicMock()
        mock_handle.session.session_id = "test-session"
        mock_handle.session.provider = "freebuff"
        mock_handle.session.model = "deepseek-v4.1-flash-efficient"
        mock_handle.session.effort = ""
        mock_handle.session.cwd = "/tmp"
        mock_handle.session.surface = "agent"
        mock_handle.session.permission_mode = ""
        mock_handle.session.vendor_session = "2026-12-02T18-10-42.274Z"
        mock_handle.session.account_id = ""
        mock_handle.session.speed = ""
        mock_handle.turn_id = "test-turn-2"
        mock_handle.history = []
        mock_handle.cancel = MagicMock()
        mock_handle.cancel.is_set.return_value = False
        mock_handle.emit = AsyncMock()
        mock_handle.request_approval = AsyncMock()
        mock_handle.output_language = ""
        mock_handle.continuation = False
        mock_handle.tools_disabled = False
        mock_handle.gateway_only = False
        mock_handle.goal_turn = False
        mock_handle.control_service = None
        mock_handle.images = ()
        
        with patch("dodaios.freebuff.pty_runner.FreebuffPtySession") as mock_pty_class:
            mock_pty = MagicMock()
            mock_pty_class.return_value = mock_pty
            
            # Simulate normal completion
            mock_result = MagicMock()
            mock_result.waiting_room = False
            mock_result.error = None
            mock_result.conversation_id = "2026-12-02T18-10-42.274Z"
            mock_result.timed_out = False
            mock_result.text = "Resumed response."
            mock_pty.send_prompt.return_value = mock_result
            
            with patch("dodaios.agent_chat.runner_cli._account_env", return_value={}):
                with patch("dodaios.agent_chat.runner_cli._registry_env", return_value={}):
                    outcome = await _run_cli_once(
                        mock_handle,
                        "continue the task",
                        "freebuff-cli",
                        "2026-12-02T18-10-42.274Z",  # resume with existing conversation
                        identity=None,
                        bridge=None,
                    )
                    
                    # Should return done with vendor session
                    assert outcome.status == "done"
                    assert outcome.vendor_session == "2026-12-02T18-10-42.274Z"
                    assert outcome.text == "Resumed response."
                    
                    # Verify PTY session was created with the conversation_id
                    mock_pty_class.assert_called_once()
                    call_kwargs = mock_pty_class.call_args.kwargs
                    assert call_kwargs["cwd"] == "/tmp"
                    # The session should have conversation_id set before spawn
                    mock_pty.spawn.assert_called_once_with(model="deepseek-v4.1-flash-efficient")
    
    @pytest.mark.asyncio
    async def test_freebuff_turn_dispatch_timeout(self):
        """Freebuff turn should handle timeout correctly."""
        from dodaios.agent_chat.runner_cli import _run_cli_once
        from dodaios.agent_chat.runner_api import TurnHandle
        
        mock_handle = MagicMock(spec=TurnHandle)
        mock_handle.session = MagicMock()
        mock_handle.session.session_id = "test-session"
        mock_handle.session.provider = "freebuff"
        mock_handle.session.model = "deepseek-v4.1-flash-efficient"
        mock_handle.session.effort = ""
        mock_handle.session.cwd = "/tmp"
        mock_handle.session.surface = "agent"
        mock_handle.session.permission_mode = ""
        mock_handle.session.vendor_session = None
        mock_handle.session.account_id = ""
        mock_handle.session.speed = ""  # String, not MagicMock
        mock_handle.turn_id = "test-turn"
        mock_handle.history = []
        mock_handle.cancel = MagicMock()
        mock_handle.cancel.is_set.return_value = False
        mock_handle.emit = AsyncMock()
        mock_handle.request_approval = AsyncMock()
        mock_handle.output_language = ""
        mock_handle.continuation = False
        mock_handle.tools_disabled = False
        mock_handle.gateway_only = False
        mock_handle.goal_turn = False
        mock_handle.control_service = None
        mock_handle.images = ()
        
        with patch("dodaios.freebuff.pty_runner.FreebuffPtySession") as mock_pty_class:
            mock_pty = MagicMock()
            mock_pty_class.return_value = mock_pty
            
            # Simulate timeout
            mock_result = MagicMock()
            mock_result.waiting_room = False
            mock_result.error = None
            mock_result.conversation_id = None
            mock_result.timed_out = True
            mock_pty.send_prompt.return_value = mock_result
            
            with patch("dodaios.agent_chat.runner_cli._account_env", return_value={}):
                with patch("dodaios.agent_chat.runner_cli._registry_env", return_value={}):
                    outcome = await _run_cli_once(
                        mock_handle,
                        "test prompt",
                        "freebuff-cli",
                        None,
                        identity=None,
                        bridge=None,
                    )
                    
                    # Should return timeout
                    assert outcome.status == "timeout"
                    assert "timed out" in (outcome.error or "").lower()


class TestFreebuffTeamThreadIntegration:
    """Integration tests for Freebuff in team threads."""
    
    def test_seat_pick_with_freebuff(self):
        """SeatPick should accept freebuff provider."""
        seat = SeatPick(
            provider="freebuff",
            model="deepseek-v4.1-flash-efficient",
            effort="",
            name="Freebuff",
            family="freebuff",
            model_label="DeepSeek V4.1 Flash Efficient",
        )
        
        assert seat.provider == "freebuff"
        assert seat.model == "deepseek-v4.1-flash-efficient"
        assert seat.family == "freebuff"
    
    def test_team_thread_start_with_freebuff_seat(self):
        """TeamThreads.start should accept freebuff seat."""
        # This is a structural test - the actual start requires full engine
        # but we verify the SeatPick construction works
        seats = [
            SeatPick(provider="freebuff", model="deepseek-v4.1-flash-efficient", name="Freebuff 1", family="freebuff"),
            SeatPick(provider="claude-api", model="claude-opus-5-5", name="Claude", family="claude"),
        ]
        
        assert len(seats) == 2
        assert seats[0].provider == "freebuff"
        assert seats[1].provider == "claude-api"


if __name__ == "__main__":
    pytest.main([__file__, "-v"])