"""Tests for Freebuff CLI catalog and probe."""

from __future__ import annotations

import asyncio
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from dodaios.agent_chat.cli_catalog import (
    CatalogCache,
    discover_freebuff_models,
    _FREEBUFF_MODELS,
)
from dodaios.agent_chat.runner_cli import (
    CLI_BINARIES,
    cli_installed,
    freebuff_argv_prefix,
)


class TestFreebuffCLIBinaries:
    """Tests for Freebuff CLI binary registration."""
    
    def test_freebuff_cli_in_binaries(self):
        """freebuff-cli should be registered in CLI_BINARIES."""
        assert "freebuff-cli" in CLI_BINARIES
        assert "freebuff" in CLI_BINARIES["freebuff-cli"]
        assert "freebuff.cmd" in CLI_BINARIES["freebuff-cli"]
        assert "freebuff.exe" in CLI_BINARIES["freebuff-cli"]
    
    def test_cli_installed_returns_true_when_found(self):
        """cli_installed returns True when binary is on PATH."""
        with patch("dodaios.agent_chat.runner_cli._which", return_value="/usr/bin/freebuff"):
            assert cli_installed("freebuff-cli") is True
    
    def test_cli_installed_returns_false_when_missing(self):
        """cli_installed returns False when binary not on PATH."""
        with patch("dodaios.agent_chat.runner_cli._which", return_value=None):
            assert cli_installed("freebuff-cli") is False
    
    def test_freebuff_argv_prefix_returns_binary(self):
        """freebuff_argv_prefix returns [binary] when found."""
        with patch("dodaios.agent_chat.runner_cli._which", return_value="/usr/bin/freebuff"):
            prefix = freebuff_argv_prefix()
            assert prefix == ["/usr/bin/freebuff"]
    
    def test_freebuff_argv_prefix_raises_when_missing(self):
        """freebuff_argv_prefix raises CliUnavailable when binary not found."""
        with patch("dodaios.agent_chat.runner_cli._which", return_value=None):
            from dodaios.agent_chat.runner_cli import CliUnavailable
            with pytest.raises(CliUnavailable):
                freebuff_argv_prefix()


class TestDiscoverFreebuffModels:
    """Tests for Freebuff model discovery."""
    
    def test_static_model_catalog_structure(self):
        """Static model catalog has expected structure."""
        assert len(_FREEBUFF_MODELS) >= 3
        for model in _FREEBUFF_MODELS:
            assert "id" in model
            assert "label" in model
            assert "tier" in model
            assert model["tier"] in ("unlimited", "session-limited")
            assert "note" in model
            assert "multiplier" in model
    
    def test_session_limited_models_have_multiplier(self):
        """Session-limited models have positive multiplier."""
        for model in _FREEBUFF_MODELS:
            if model["tier"] == "session-limited":
                assert model["multiplier"] > 0
            else:
                assert model["multiplier"] == 0
    
    @pytest.mark.asyncio
    async def test_freebuff_doctor_check_healthy(self):
        """_freebuff_doctor_check returns True when doctor succeeds."""
        from dodaios.agent_chat.cli_catalog import _freebuff_doctor_check
        
        mock_proc = AsyncMock()
        mock_proc.communicate = AsyncMock(return_value=(b"OK", b""))
        mock_proc.returncode = 0
        
        with patch("asyncio.create_subprocess_exec", return_value=mock_proc):
            result = await _freebuff_doctor_check(["freebuff"], {}, "/tmp")
            assert result is True
    
    @pytest.mark.asyncio
    async def test_freebuff_doctor_check_unhealthy(self):
        """_freebuff_doctor_check returns False when doctor fails."""
        from dodaios.agent_chat.cli_catalog import _freebuff_doctor_check
        
        mock_proc = AsyncMock()
        mock_proc.communicate = AsyncMock(return_value=(b"Error", b""))
        mock_proc.returncode = 1
        
        with patch("asyncio.create_subprocess_exec", return_value=mock_proc):
            result = await _freebuff_doctor_check(["freebuff"], {}, "/tmp")
            assert result is False
    
    @pytest.mark.asyncio
    async def test_freebuff_doctor_check_unauthenticated(self):
        """_freebuff_doctor_check returns False when Freebuff is unauthenticated.
        
        Freebuff doctor output for unauthenticated state typically includes
        login prompts or authentication errors.
        """
        from dodaios.agent_chat.cli_catalog import _freebuff_doctor_check
        
        # Simulate unauthenticated doctor output
        unauth_output = (
            b"Freebuff doctor\n"
            b"Freebuff CLI 0.2.38 on linux x64\n"
            b"\n"
            b"[ERROR] Not logged in. Run `freebuff login` to authenticate.\n"
            b"\n"
            b"1 error found. 9 checks passed.\n"
        )
        
        mock_proc = AsyncMock()
        mock_proc.communicate = AsyncMock(return_value=(unauth_output, b""))
        mock_proc.returncode = 1
        
        with patch("asyncio.create_subprocess_exec", return_value=mock_proc):
            result = await _freebuff_doctor_check(["freebuff"], {}, "/tmp")
            assert result is False
    
    @pytest.mark.asyncio
    async def test_freebuff_doctor_check_session_limited_warning(self):
        """_freebuff_doctor_check returns True even with session-limit warnings.
        
        Session-limited model warnings are not auth failures - the CLI is healthy
        but some models have quota limits.
        """
        from dodaios.agent_chat.cli_catalog import _freebuff_doctor_check
        
        # Simulate doctor output with session-limit warning (but healthy overall)
        warning_output = (
            b"Freebuff doctor\n"
            b"Freebuff CLI 0.2.38 on linux x64\n"
            b"\n"
            b"[WARNING] Session limit reached for DeepSeek V4.1 Flash Fast.\n"
            b"  You have used 5/5 hours today. Quota resets at midnight UTC.\n"
            b"\n"
            b"1 warning found. 9 checks passed.\n"
        )
        
        mock_proc = AsyncMock()
        mock_proc.communicate = AsyncMock(return_value=(warning_output, b""))
        mock_proc.returncode = 0  # Exit code 0 = healthy
        
        with patch("asyncio.create_subprocess_exec", return_value=mock_proc):
            result = await _freebuff_doctor_check(["freebuff"], {}, "/tmp")
            assert result is True
    
    @pytest.mark.asyncio
    async def test_freebuff_doctor_check_timeout(self):
        """_freebuff_doctor_check returns False on timeout."""
        from dodaios.agent_chat.cli_catalog import _freebuff_doctor_check
        
        mock_proc = AsyncMock()
        mock_proc.communicate = AsyncMock(side_effect=asyncio.TimeoutError())
        
        with patch("asyncio.create_subprocess_exec", return_value=mock_proc):
            result = await _freebuff_doctor_check(["freebuff"], {}, "/tmp")
            assert result is False
    
    def test_discover_freebuff_models_healthy(self):
        """discover_freebuff_models returns catalog when doctor healthy."""
        with patch("asyncio.run") as mock_run:
            mock_run.return_value = _FREEBUFF_MODELS
            
            result = discover_freebuff_models(["freebuff"], {}, "/tmp")
            
            assert result == _FREEBUFF_MODELS
            mock_run.assert_called_once()
    
    def test_discover_freebuff_models_unhealthy(self):
        """discover_freebuff_models returns None when doctor unhealthy."""
        with patch("asyncio.run") as mock_run:
            mock_run.return_value = None
            
            result = discover_freebuff_models(["freebuff"], {}, "/tmp")
            
            assert result is None
    
    def test_discover_freebuff_models_exception(self):
        """discover_freebuff_models returns None on exception."""
        with patch("asyncio.run", side_effect=OSError("Not found")):
            result = discover_freebuff_models(["freebuff"], {}, "/tmp")
            assert result is None


class TestCatalogCache:
    """Tests for CatalogCache with Freebuff models."""
    
    def test_cache_returns_cached_models(self):
        """Cache returns cached models within TTL."""
        cache = CatalogCache()
        
        def load():
            return _FREEBUFF_MODELS
        
        # First call loads
        result1 = cache.read("test-key", load)
        assert result1 == _FREEBUFF_MODELS
        
        # Second call returns cached
        result2 = cache.read("test-key", load)
        assert result2 == _FREEBUFF_MODELS
    
    def test_cache_refreshes_after_ttl(self):
        """Cache refreshes after TTL expires."""
        cache = CatalogCache()
        call_count = 0
        
        def load():
            nonlocal call_count
            call_count += 1
            return _FREEBUFF_MODELS
        
        # First call
        cache.read("test-key", load)
        assert call_count == 1
        
        # Manually expire cache entry
        import time
        cache._entries["test-key"] = (time.monotonic() - 400, _FREEBUFF_MODELS)
        
        # Next call should reload
        cache.read("test-key", load)
        assert call_count == 2
    
    def test_cache_backs_off_on_failure(self):
        """Cache uses short TTL for failed probes."""
        cache = CatalogCache()
        
        def load_fail():
            return None
        
        # First call fails
        result1 = cache.read("fail-key", load_fail)
        assert result1 is None
        
        # Immediate second call should still use cache (10s TTL for failures)
        result2 = cache.read("fail-key", load_fail)
        assert result2 is None


if __name__ == "__main__":
    pytest.main([__file__, "-v"])