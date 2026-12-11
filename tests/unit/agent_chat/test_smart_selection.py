"""Tests for dodaios.agent_chat.smart_selection — the smart model modes.

The resolver is pure over its inputs (catalog ids, saved mode, task text) with
the limit state fail-open, so these tests need no network and no process.
"""

from __future__ import annotations

from unittest.mock import patch

from dodaios.agent_chat.smart_selection import (
    _is_deep,
    _is_fast,
    _task_is_complex,
    resolve_model,
)
from dodaios.agent_chat.store import ChatSelection, SmartMode


class TestHeuristics:
    def test_fast_markers(self) -> None:
        assert _is_fast("claude-haiku-4-5") is True
        assert _is_fast("gemini-3.5-flash") is True
        assert _is_fast("gpt-5.5-mini") is True
        assert _is_fast("claude-opus-4-8") is False
        # "mini" as a substring must not classify "gemini" (word tokens only).
        assert _is_fast("gemini-3.1-pro") is False

    def test_deep_markers(self) -> None:
        assert _is_deep("claude-opus-4-8") is True
        assert _is_deep("gpt-5.5-pro") is True
        assert _is_deep("glm-5.3") is False
        assert _is_deep("claude-haiku-4-5") is False

    def test_task_complexity(self) -> None:
        assert _task_is_complex("please refactor the module architecture") is True
        assert _task_is_complex("hi") is False
        assert _task_is_complex("x" * 400) is True


class TestResolveModel:
    def test_manual_passthrough(self) -> None:
        sel = ChatSelection(provider="freellmapi", model="claude-haiku-4-5")
        assert resolve_model(sel) == "claude-haiku-4-5"

    def test_manual_passthrough_even_with_task(self) -> None:
        sel = ChatSelection(provider="freellmapi", model="claude-haiku-4-5")
        assert resolve_model(sel, task="refactor everything") == "claude-haiku-4-5"

    def test_empty_catalog_falls_back_to_saved_model(self) -> None:
        sel = ChatSelection(provider="freellmapi", model="saved", smart_mode=SmartMode.FASTEST)
        with patch(
            "dodaios.agent_chat.smart_selection._catalog_models", return_value=()
        ):
            assert resolve_model(sel) == "saved"

    def test_fastest_prefers_fast_class(self) -> None:
        sel = ChatSelection(provider="x", model="glm-5.3", smart_mode=SmartMode.FASTEST)
        catalog = ("glm-5.3", "glm-5.3-flash", "glm-5.3-pro")
        with patch(
            "dodaios.agent_chat.smart_selection._catalog_models", return_value=catalog
        ):
            assert resolve_model(sel) == "glm-5.3-flash"

    def test_intelligent_picks_deep_for_complex_task(self) -> None:
        sel = ChatSelection(provider="x", model="", smart_mode=SmartMode.INTELLIGENT)
        catalog = ("glm-5.3-flash", "glm-5.3", "glm-5.3-pro")
        with patch(
            "dodaios.agent_chat.smart_selection._catalog_models", return_value=catalog
        ):
            assert resolve_model(sel, task="refactor the architecture") == "glm-5.3-pro"

    def test_intelligent_avoids_fast_for_simple_task(self) -> None:
        sel = ChatSelection(provider="x", model="", smart_mode=SmartMode.INTELLIGENT)
        catalog = ("glm-5.3-flash", "glm-5.3", "glm-5.3-pro")
        with patch(
            "dodaios.agent_chat.smart_selection._catalog_models", return_value=catalog
        ):
            # A simple task wants a non-fast model; the plain glm-5.3 is first
            # in catalog order among the non-fast candidates.
            assert resolve_model(sel, task="hi") == "glm-5.3"

    def test_balanced_keeps_catalog_order(self) -> None:
        sel = ChatSelection(provider="x", model="glm-5.3", smart_mode=SmartMode.BALANCED)
        catalog = ("glm-5.3", "glm-5.3-flash")
        with patch(
            "dodaios.agent_chat.smart_selection._catalog_models", return_value=catalog
        ):
            assert resolve_model(sel) == "glm-5.3"

    def test_limited_model_is_skipped(self) -> None:
        sel = ChatSelection(provider="x", model="glm-5.3", smart_mode=SmartMode.FASTEST)
        catalog = ("glm-5.3-flash", "glm-5.3")

        def _limited_flash(model: str) -> bool:
            # _available(model) → True means usable; the flash model is NOT.
            return model != "glm-5.3-flash"

        with (
            patch("dodaios.agent_chat.smart_selection._catalog_models", return_value=catalog),
            patch("dodaios.agent_chat.smart_selection._available", side_effect=_limited_flash),
        ):
            assert resolve_model(sel) == "glm-5.3"

    def test_everything_limited_falls_back_to_saved_model(self) -> None:
        sel = ChatSelection(provider="x", model="saved", smart_mode=SmartMode.FASTEST)
        catalog = ("glm-5.3-flash", "glm-5.3")
        with (
            patch("dodaios.agent_chat.smart_selection._catalog_models", return_value=catalog),
            patch("dodaios.agent_chat.smart_selection._available", return_value=False),
        ):
            assert resolve_model(sel) == "saved"

    def test_no_provider_uses_saved_model(self) -> None:
        sel = ChatSelection(provider="", model="saved", smart_mode=SmartMode.INTELLIGENT)
        assert resolve_model(sel) == "saved"
