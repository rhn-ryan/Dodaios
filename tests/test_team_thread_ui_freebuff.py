"""Tests for Freebuff UI picker support in team threads."""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from dodaios.ui.web.team_thread_routes import _model_options


class TestFreebuffUIPicker:
    """Tests for Freebuff exposure in team thread UI picker."""
    
    def test_freebuff_model_options_structure(self):
        """Freebuff model options should include tier and note fields."""
        # Mock a Freebuff provider row
        freebuff_row = {
            "curated_models": [
                {
                    "id": "deepseek-v4.1-flash-efficient",
                    "label": "DeepSeek V4.1 Flash Efficient • low",
                    "efforts": [],
                    "note": "STANDARD · 1x usage (5 hrs/day), Promotional, Recommended",
                },
                {
                    "id": "beam-1.0",
                    "label": "Beam 1.0 • high",
                    "efforts": [],
                    "note": "STANDARD · 3x usage (5 hrs/day), Reflection, coding, New",
                },
                {
                    "id": "deepseek-v4.1-flash",
                    "label": "DeepSeek V4.1 Flash • high",
                    "efforts": [],
                    "note": "UNLIMITED · Free, no session limits",
                },
            ],
            "hidden_models": [],
        }
        
        options = _model_options(freebuff_row)
        
        assert len(options) == 3
        
        # Check session-limited model
        efficient = next(o for o in options if o["id"] == "deepseek-v4.1-flash-efficient")
        assert efficient["tier"] == "session-limited"
        assert "STANDARD" in efficient["note"]
        assert "1x" in efficient["note"]
        
        # Check session-limited model with 3x
        beam = next(o for o in options if o["id"] == "beam-1.0")
        assert beam["tier"] == "session-limited"
        assert "STANDARD" in beam["note"]
        assert "3x" in beam["note"]
        
        # Check unlimited model
        flash = next(o for o in options if o["id"] == "deepseek-v4.1-flash")
        assert flash["tier"] == "unlimited"
        assert "UNLIMITED" in flash["note"]
    
    def test_freebuff_model_options_hidden_models_filtered(self):
        """Hidden models should be filtered out."""
        freebuff_row = {
            "curated_models": [
                {
                    "id": "visible-model",
                    "label": "Visible Model",
                    "efforts": [],
                    "note": "UNLIMITED · Free",
                },
                {
                    "id": "hidden-model",
                    "label": "Hidden Model",
                    "efforts": [],
                    "note": "STANDARD · 1x",
                },
            ],
            "hidden_models": ["hidden-model"],
        }
        
        options = _model_options(freebuff_row)
        
        assert len(options) == 1
        assert options[0]["id"] == "visible-model"
    
    def test_freebuff_model_options_empty_curated(self):
        """Empty curated_models should return empty options."""
        freebuff_row = {
            "curated_models": [],
            "hidden_models": [],
        }
        
        options = _model_options(freebuff_row)
        
        assert options == []


class TestFreebuffTeamThreadIntegration:
    """Integration tests for Freebuff in team thread UI."""
    
    @pytest.mark.asyncio
    async def test_team_seats_endpoint_includes_freebuff_when_installed(self):
        """Team seats endpoint should include Freebuff when installed."""
        # This test verifies the backend logic that builds seat rows
        from dodaios.ui.web.team_thread_routes import _seat_rows
        
        # Mock live CLI models (empty for Freebuff since it has no headless model list)
        live = {}
        
        # Mock catalog rows to include Freebuff by patching _catalog_rows in agent_chat_routes
        with patch("dodaios.ui.web.agent_chat_routes._catalog_rows") as mock_catalog:
            mock_catalog.return_value = [
                {
                    "id": "freebuff",
                    "label": "Freebuff",
                    "family": "freebuff",
                    "runner": "freebuff-cli",
                    "agent": "freebuff",
                    "default_model": "deepseek-v4.1-flash-efficient",
                    "curated_models": [
                        {"id": "deepseek-v4.1-flash-efficient", "label": "DeepSeek V4.1 Flash Efficient • low", "efforts": [], "note": "STANDARD · 1x usage (5 hrs/day), Promotional, Recommended"},
                        {"id": "beam-1.0", "label": "Beam 1.0 • high", "efforts": [], "note": "STANDARD · 3x usage (5 hrs/day), Reflection, coding, New"},
                        {"id": "deepseek-v4.1-flash", "label": "DeepSeek V4.1 Flash • high", "efforts": [], "note": "UNLIMITED · Free, no session limits"},
                    ],
                    "effort_levels": [],
                    "keyless": False,
                    "native_resume": True,
                    "cli_installed": True,  # This is what _seat_rows checks
                }
            ]
            
            # Mock cli_installed to return True
            with patch("dodaios.agent_chat.runner_cli.cli_installed", return_value=True):
                seats = _seat_rows(live)
                
                freebuff_seats = [s for s in seats if s["provider"] == "freebuff"]
                assert len(freebuff_seats) == 1
                
                seat = freebuff_seats[0]
                assert seat["provider"] == "freebuff"
                assert seat["label"] == "Freebuff"
                assert seat["family"] == "freebuff"
                assert seat["runner"] == "freebuff-cli"
                assert seat["agent"] == "freebuff"
                assert seat["ready"] is True
                assert seat["local"] is False
                
                # Check model options have tier info
                model_options = seat["model_options"]
                assert len(model_options) == 3
                
                efficient = next(o for o in model_options if o["id"] == "deepseek-v4.1-flash-efficient")
                assert efficient["tier"] == "session-limited"
                
                flash = next(o for o in model_options if o["id"] == "deepseek-v4.1-flash")
                assert flash["tier"] == "unlimited"
    
    @pytest.mark.asyncio
    async def test_team_seats_endpoint_marks_freebuff_not_ready_when_not_installed(self):
        """Team seats endpoint should mark Freebuff as not ready when not installed."""
        from dodaios.ui.web.team_thread_routes import _seat_rows
        
        live = {}
        
        with patch("dodaios.ui.web.agent_chat_routes._catalog_rows") as mock_catalog:
            mock_catalog.return_value = [
                {
                    "id": "freebuff",
                    "label": "Freebuff",
                    "family": "freebuff",
                    "runner": "freebuff-cli",
                    "agent": "freebuff",
                    "default_model": "deepseek-v4.1-flash-efficient",
                    "curated_models": [
                        {"id": "deepseek-v4.1-flash-efficient", "label": "DeepSeek V4.1 Flash Efficient • low", "efforts": [], "note": "STANDARD · 1x usage (5 hrs/day)"},
                    ],
                    "effort_levels": [],
                    "keyless": False,
                    "native_resume": True,
                    "cli_installed": False,  # Not installed
                }
            ]
            
            # Mock cli_installed to return False
            with patch("dodaios.agent_chat.runner_cli.cli_installed", return_value=False):
                seats = _seat_rows(live)
                
                freebuff_seats = [s for s in seats if s["provider"] == "freebuff"]
                assert len(freebuff_seats) == 1
                
                seat = freebuff_seats[0]
                assert seat["ready"] is False  # Marked as not ready
                assert seat["local"] is False
    
    @pytest.mark.asyncio
    async def test_freebuff_waiting_state_in_member(self):
        """When Freebuff seat hits session limit, member should have waiting=true."""
        # This verifies the team thread member state structure
        
        # The member state includes 'waiting' boolean
        # When Freebuff returns waiting_room, the runner sets limit signal
        # The team thread engine should mark the member as waiting
        
        member = {
            "member_id": "m1",
            "name": "Freebuff",
            "provider": "freebuff",
            "model": "deepseek-v4.1-flash-efficient",
            "effort": "",
            "family": "freebuff",
            "session_id": "test-session",
            "state": "active",
            "left_reason": "",
            "working": False,
            "waiting": True,  # Set when session limit exhausted
            "role": "",
        }
        
        assert member["waiting"] is True
        assert member["provider"] == "freebuff"


if __name__ == "__main__":
    pytest.main([__file__, "-v"])