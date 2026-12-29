"""The configurable assistant name must flow into the brain system prompt.

Renaming the assistant via the wake phrase (e.g. to "Micron") must make it
call itself Micron instead of a hardcoded name. These lock that the name
reaches ``_build_system_prompt`` with no contradictory baseline directive.
"""

from __future__ import annotations

import pytest

from dodaios.brain.manager import BrainManager
from dodaios.core.config import WakeWordConfig, load_config


def _manager_with_name(*, wake_phrase: str = "Hey Jarvis") -> BrainManager:
    """A BrainManager with __init__ bypassed — only the attrs the prompt needs."""
    m = BrainManager.__new__(BrainManager)
    m._soul = None
    m._user_profile = None
    m._people = None
    m._core_memory = None
    m._system_prompt_extra = "ROUTER DISCIPLINE BLOCK"
    m._memory_context_suffix = ""
    m._reply_language = "auto"
    cfg = load_config()
    cfg.performance.cache_optimized_prompt = False
    cfg.trigger.wake_word = WakeWordConfig(phrase=wake_phrase)
    m._config = cfg
    return m


@pytest.mark.parametrize(
    ("wake_phrase", "expected"),
    [
        ("Hey Jarvis", "YOUR NAME IS JARVIS"),
        ("Micron", "YOUR NAME IS MICRON"),
        ("Hey Computer", "YOUR NAME IS COMPUTER"),
        ("", "YOUR NAME IS DODAIOS"),
    ],
)
def test_wake_phrase_sets_one_identity_without_contradiction(
    wake_phrase: str, expected: str
) -> None:
    prompt = _manager_with_name(wake_phrase=wake_phrase)._build_system_prompt()
    assert expected in prompt
    assert "nicht Jarvis" not in prompt  # i18n-allow: literal system-prompt string matched in logic
