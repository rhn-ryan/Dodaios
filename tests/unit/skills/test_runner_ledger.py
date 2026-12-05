"""Every SkillRunner exit lands in the usage ledger — success and failure alike."""

from __future__ import annotations

from pathlib import Path

from dodaios.skills.loader import parse_skill
from dodaios.skills.runner import SkillRunner
from dodaios.skills.usage_log import get_skill_usage_log


def _write_skill(tmp_path: Path, body: str, name: str = "demo") -> Path:
    root = tmp_path / name
    root.mkdir(parents=True, exist_ok=True)
    md = root / "SKILL.md"
    md.write_text(
        "---\n"
        'schema_version: "1"\n'
        f"name: {name}\n"
        "description: Demo skill.\n"
        "---\n"
        f"{body}\n",
        encoding="utf-8",
    )
    return md


async def test_successful_run_is_recorded_with_duration(tmp_path: Path) -> None:
    skill = parse_skill(_write_skill(tmp_path, "Just prose, no tools."))
    runner = SkillRunner(registry=None, tool_registry={})

    result = await runner.run(skill, args={"_trigger": "model"})

    stats = get_skill_usage_log().stats_for("demo")
    assert result.success is True
    assert stats.total_calls == 1
    assert stats.success_calls == 1
    assert stats.last_used_at is not None
    assert stats.avg_duration_ms == result.duration_ms


async def test_failed_run_is_recorded_as_a_failure(tmp_path: Path) -> None:
    skill = parse_skill(_write_skill(tmp_path, "TOOL: gmail-mcp/list_unread {}"))
    runner = SkillRunner(registry=None, tool_registry={})

    result = await runner.run(skill, args={})

    stats = get_skill_usage_log().stats_for("demo")
    assert result.success is False
    assert (stats.total_calls, stats.success_calls) == (1, 0)


async def test_unparsed_skill_still_counts_as_an_attempt(tmp_path: Path) -> None:
    # A skill that failed to parse never renders, but the attempt is real and a
    # user watching "why does this never work" needs to see it.
    md = tmp_path / "broken" / "SKILL.md"
    md.parent.mkdir(parents=True)
    md.write_text("no frontmatter here", encoding="utf-8")
    skill = parse_skill(md)
    runner = SkillRunner(registry=None, tool_registry={})

    result = await runner.run(skill, args={})

    stats = get_skill_usage_log().stats_for(skill.name)
    assert result.success is False
    assert stats.total_calls == 1
    assert stats.success_calls == 0
