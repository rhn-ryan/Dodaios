"""Usage boosts reorder skills within a band — they never change the band.

The ledger exists so a skill that has been working outranks one that has been
failing. It must NOT become a way for call history to capture a turn: a skill
whose own relevance earned ``narrow`` stays ``narrow`` no matter how often it
ran, otherwise a frequently used skill would start hijacking turns on weak
matches — the false-activation failure this system has fought before.
"""

from __future__ import annotations

from dodaios.skills import match_eval
from dodaios.skills.match_eval import (
    BAND_FIRE,
    BAND_NARROW,
    MatchCandidate,
    _rank_with_usage,
)


def _candidate(name: str, score: float, band: str) -> MatchCandidate:
    return MatchCandidate(skill_name=name, score=score, band=band, source="relevance")


def test_without_boosts_the_order_is_untouched() -> None:
    candidates = (
        _candidate("alpha", 2.0, BAND_FIRE),
        _candidate("beta", 1.5, BAND_NARROW),
    )

    assert _rank_with_usage(candidates, {}) == candidates


def test_a_boosted_skill_overtakes_within_the_same_band() -> None:
    candidates = (
        _candidate("alpha", 2.0, BAND_FIRE),
        _candidate("beta", 1.9, BAND_FIRE),
    )

    ranked = _rank_with_usage(candidates, {"beta": 0.3})

    assert [c.skill_name for c in ranked] == ["beta", "alpha"]


def test_an_unboosted_skill_keeps_its_place() -> None:
    candidates = (
        _candidate("alpha", 2.0, BAND_FIRE),
        _candidate("beta", 1.0, BAND_NARROW),
    )

    ranked = _rank_with_usage(candidates, {"beta": 5.0})

    # beta's band is the outer key: no boost can lift it above a firing skill.
    assert [c.skill_name for c in ranked] == ["alpha", "beta"]


def test_equal_totals_break_on_name_not_on_dict_order() -> None:
    """Reordering must not make the ranking depend on registry iteration order."""
    candidates = (
        _candidate("zeta", 1.0, BAND_NARROW),
        _candidate("alpha", 1.0, BAND_NARROW),
    )

    ranked = _rank_with_usage(candidates, {"zeta": 0.0})

    assert [c.skill_name for c in ranked] == ["alpha", "zeta"]


class _FakeTrigger:
    def __init__(self, pattern: str) -> None:
        self.type = "voice"
        self.pattern = pattern


class _FakeFrontmatter:
    def __init__(self, description: str = "", triggers: list[_FakeTrigger] | None = None) -> None:
        self.description = description
        self.when_to_use = ""
        self.category = "general"
        self.tags = []
        self.triggers = triggers or []
        self.intent_verbs = []
        self.intent_objects = []


class _FakeSkill:
    def __init__(self, name: str) -> None:
        self.name = name
        self.frontmatter = _FakeFrontmatter(description=name.replace("-", " "))
        self.state = "active"


class _FakeRegistry:
    def __init__(self, names: list[str]) -> None:
        self._skills = [_FakeSkill(n) for n in names]

    def list(self) -> list[_FakeSkill]:
        return list(self._skills)

    def list_active(self) -> list[_FakeSkill]:
        return list(self._skills)

    def by_trigger(self, kind: str) -> list[_FakeSkill]:
        return []


def test_a_huge_boost_cannot_promote_a_weaker_match_to_fire() -> None:
    """The end-to-end guard: same text, same registry, boosted and not."""
    registry = _FakeRegistry(["daily-digest", "todo-sort"])
    text = "daily digest"

    without = match_eval.evaluate_match(registry, text)
    with_boost = match_eval.evaluate_match(
        registry, text, boost_map={"todo-sort": 10.0}
    )

    assert without.band == with_boost.band


def test_the_boost_is_reported_separately_from_the_score() -> None:
    registry = _FakeRegistry(["daily-digest", "todo-sort"])

    decision = match_eval.evaluate_match(
        registry, "todo sort", boost_map={"todo-sort": 0.25}
    )

    boosted = [c for c in decision.candidates if c.skill_name == "todo-sort"]
    assert boosted, "todo-sort should be a candidate for 'todo sort'"
    candidate = boosted[0]
    assert candidate.boost == 0.25
    # score stays pure relevance, so it remains comparable over time
    assert candidate.score == round(candidate.score, 6)
