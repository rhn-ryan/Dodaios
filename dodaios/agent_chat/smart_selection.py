"""Smart model selection: pick a working model per turn from a saved mode.

``jarvis_chat_selection.smart_mode`` says HOW the chat's model is picked:

* ``manual``       — the persisted ``model`` id is used as-is (pre-smart-mode
  behaviour; every existing install reads as this).
* ``intelligent``  — the best model for THIS turn: a complex prompt gets the
  provider's deep/reasoning pick, a simple one the fast sibling.
* ``fastest``      — the provider's fast sibling always (low latency first).
* ``balanced``     — the provider's chain default, then the first model that
  is not known-limited (the quota-aware behaviour model_fallback has for
  freebuff-cli, generalized).

The resolver never touches the network: it reads the cached provider catalog
(``dodaios.brain.model_catalog``) and the persisted limit/cooldown state
(``dodaios.agent_chat.model_fallback`` + ``dodaios.brain.seat_health``), so a
turn pays no extra latency for routing. It is presentation-free: it returns
ids, and callers decide what to do with them.
"""

from __future__ import annotations

import logging
import re
from typing import TYPE_CHECKING

from dodaios.agent_chat.store import SmartMode

if TYPE_CHECKING:
    from dodaios.agent_chat.store import ChatSelection

log = logging.getLogger(__name__)

#: Markers of a FAST model class, shared with the catalog's fast-class picker.
_FAST_MARKERS = ("flash", "haiku", "mini", "lite", "turbo", "air", "nano")

#: Markers of a DEEP/REASONING model class.
_DEEP_MARKERS = ("pro", "ultra", "opus", "thinking", "reasoning", "max")

_HIGH_COMPLEXITY_RE = re.compile(
    r"\b(?:architect(?:ure)?|refactor|plan(?:ning)?|design|migration|security|audit|"
    r"debug|investigate|root[- ]cause|multi[- ]file|complex|concurrency|distributed|"
    r"implement|analyz|explain|research|write|summar)\w*\b",
    re.IGNORECASE,
)

_LONG_PROMPT = 400


def _task_is_complex(task: str) -> bool:
    """A cheap heuristic, matching model_fallback._task_complexity's shape."""
    return len(task) >= _LONG_PROMPT or bool(_HIGH_COMPLEXITY_RE.search(task or ""))


def _is_fast(model: str) -> bool:
    import re as _re

    tokens = set(_re.split(r"[^a-z0-9]+", (model or "").lower()))
    return any(mark in tokens for mark in _FAST_MARKERS)


def _is_deep(model: str) -> bool:
    import re as _re

    tokens = set(_re.split(r"[^a-z0-9]+", (model or "").lower()))
    return any(mark in tokens for mark in _DEEP_MARKERS)


def _available(model: str) -> bool:
    """Whether the model is not known-limited right now (fail-open)."""
    try:
        from dodaios.agent_chat import model_fallback

        return model_fallback.is_available("api", "", model)
    except Exception:  # noqa: BLE001 — a health read never breaks a turn
        return True


def _catalog_models(provider: str) -> tuple[str, ...]:
    """The provider's cached catalog ids, most relevant first (fail-open)."""
    try:
        from dodaios.brain.model_catalog import ModelCatalog, filter_brain_models, sort_models

        result = ModelCatalog().list_models(provider)
        import asyncio

        models = filter_brain_models(asyncio.get_event_loop().run_until_complete(result).models)
        return tuple(m.id for m in sort_models(provider, models))
    except Exception:  # noqa: BLE001 — no catalog means "no alternatives known"
        log.debug("smart_selection: no cached catalog for %s", provider)
        return ()


def resolve_model(
    selection: ChatSelection,
    *,
    task: str = "",
) -> str:
    """The model id to run THIS turn with, from the saved smart mode.

    ``manual`` returns the persisted id unchanged. The smart modes rank the
    provider's cached catalog: ``intelligent`` by task complexity,
    ``fastest`` fast-class first, ``balanced`` in catalog order, each one
    skipping models known to be limited. An empty catalog falls back to the
    persisted id — smart modes refine a pick, they never replace it with a
    guess.
    """
    if selection.smart_mode is SmartMode.MANUAL or not selection.provider:
        return selection.model

    models = _catalog_models(selection.provider)
    if not models:
        return selection.model

    complex_ = _task_is_complex(task)

    def rank(model: str) -> tuple[int, int]:
        # Primary key by mode; secondary keeps the catalog's relevance order.
        if selection.smart_mode is SmartMode.FASTEST:
            return (0 if _is_fast(model) else 1, models.index(model))
        if selection.smart_mode is SmartMode.INTELLIGENT:
            want_deep = complex_
            is_deep = _is_deep(model)
            is_fast = _is_fast(model)
            if want_deep:
                return (0 if is_deep else (1 if not is_fast else 2), models.index(model))
            return (0 if not is_fast else 1, models.index(model))
        # BALANCED: catalog order is the provider's own preference.
        return (0, models.index(model))

    ordered = sorted(models, key=rank)
    for model in ordered:
        if _available(model):
            return model
    return selection.model
