"""The skill usage ledger: what it records, and how it scores a skill."""

from __future__ import annotations

from pathlib import Path

import pytest

from dodaios.skills.usage_log import (
    BOOST_MAX,
    BOOST_WINDOW_DAYS,
    SkillUsageLog,
    record_invocation,
)


@pytest.fixture()
def ledger(tmp_path: Path) -> SkillUsageLog:
    return SkillUsageLog(db_path=tmp_path / "usage.sqlite")


def _window_start() -> int:
    import time

    return int(time.time() * 1000) - BOOST_WINDOW_DAYS * 24 * 60 * 60 * 1000


def test_record_and_read_back_one_invocation(ledger: SkillUsageLog) -> None:
    ledger.record(skill_name="daily-digest", duration_ms=140, success=True)

    stats = ledger.stats_for("daily-digest")

    assert stats.total_calls == 1
    assert stats.success_calls == 1
    assert stats.avg_duration_ms == 140
    assert stats.last_used_at is not None


def test_stats_count_failures_and_average_duration(ledger: SkillUsageLog) -> None:
    ledger.record(skill_name="daily-digest", duration_ms=100, success=True)
    ledger.record(skill_name="daily-digest", duration_ms=200, success=False, error="boom")

    stats = ledger.stats_for("daily-digest")

    assert (stats.total_calls, stats.success_calls) == (2, 1)
    assert stats.avg_duration_ms == 150


def test_unknown_skill_reads_as_empty_not_as_an_error(ledger: SkillUsageLog) -> None:
    stats = ledger.stats_for("never-used")

    assert stats.total_calls == 0
    assert stats.success_calls == 0
    assert stats.last_used_at is None
    assert ledger.boost_for("never-used") == 0.0


def test_boost_rises_with_success_and_falls_with_failure(ledger: SkillUsageLog) -> None:
    for _ in range(5):
        ledger.record(skill_name="reliable", success=True)
    for _ in range(5):
        ledger.record(skill_name="flaky", success=False, error="boom")

    assert ledger.boost_for("reliable") > ledger.boost_for("flaky")
    # A skill that only ever fails earns nothing, so it can never outrank.
    assert ledger.boost_for("flaky") == 0.0


def test_boost_is_capped(ledger: SkillUsageLog) -> None:
    for _ in range(200):
        ledger.record(skill_name="workhorse", success=True)

    assert ledger.boost_for("workhorse") <= BOOST_MAX


def test_boost_ignores_invocations_outside_the_window(ledger: SkillUsageLog) -> None:
    old = _window_start() - 60_000
    ledger.record(
        skill_name="abandoned",
        started_at_ms=old,
        finished_at_ms=old,
        success=True,
    )

    assert ledger.count_for("abandoned") == 1
    assert ledger.boost_for("abandoned") == 0.0


def test_boost_map_only_carries_positive_boosts(ledger: SkillUsageLog) -> None:
    ledger.record(skill_name="good", success=True)
    ledger.record(skill_name="bad", success=False, error="boom")

    boosts = ledger.boost_map()

    assert set(boosts) == {"good"}
    assert 0.0 < boosts["good"] <= BOOST_MAX


def test_top_skills_ranks_by_calls_then_successes(ledger: SkillUsageLog) -> None:
    for _ in range(3):
        ledger.record(skill_name="three-ok", success=True)
    for _ in range(3):
        ledger.record(skill_name="three-mixed", success=False, error="boom")
    ledger.record(skill_name="one", success=True)

    ranked = ledger.top_skills()

    assert [name for name, _, _ in ranked] == ["three-ok", "three-mixed", "one"]
    assert ranked[0] == ("three-ok", 3, 3)


def test_delete_for_forgets_only_the_named_skill(ledger: SkillUsageLog) -> None:
    ledger.record(skill_name="keep", success=True)
    ledger.record(skill_name="forget", success=True)
    ledger.record(skill_name="forget", success=True)

    assert ledger.delete_for("forget") == 2
    assert ledger.count_for("forget") == 0
    assert ledger.count_for("keep") == 1


def test_record_invocation_never_raises(monkeypatch: pytest.MonkeyPatch) -> None:
    import dodaios.skills.usage_log as usage_log

    def _explode() -> SkillUsageLog:
        raise RuntimeError("ledger unavailable")

    monkeypatch.setattr(usage_log, "get_skill_usage_log", _explode)

    # Observability failing must not break the skill run that calls it.
    record_invocation("daily-digest", success=True)
    assert usage_log.usage_boost_map() == {}


def test_ledger_survives_a_reopen(tmp_path: Path) -> None:
    path = tmp_path / "usage.sqlite"
    SkillUsageLog(db_path=path).record(skill_name="persisted", success=True)
    SkillUsageLog(db_path=path).close()

    reopened = SkillUsageLog(db_path=path)

    assert reopened.count_for("persisted") == 1
