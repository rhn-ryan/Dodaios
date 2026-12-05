"""The durable skill usage report — "is this skill any good, and when last?".

The match log answers that for the last 200 utterances in memory and forgets
them on restart. These routes read the SQLite ledger instead, which is what
survives a restart and what the matcher consults when two skills are equally
eligible.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from dodaios.core.config import JarvisConfig
from dodaios.skills import prefs, relevance
from dodaios.skills.registry import SkillRegistry
from dodaios.skills.usage_log import get_skill_usage_log


@pytest.fixture(autouse=True)
def _isolate(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    relevance.clear_index_cache()
    yield
    relevance.clear_index_cache()


def _make_skill(root: Path, name: str) -> None:
    folder = root / name
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "SKILL.md").write_text(
        "---\n"
        'schema_version: "1"\n'
        f"name: {name}\n"
        "description: test skill\n"
        "---\n\n## Body\n",
        encoding="utf-8",
    )


def _client(root: Path) -> TestClient:
    from dodaios.ui.web.skills_routes import router

    registry = SkillRegistry(root, bus=None, state_prefs_loader=prefs.load_state_overrides)
    registry.reload_sync()
    app = FastAPI()
    app.state.skill_registry = registry
    app.state.config = JarvisConfig()
    app.include_router(router)
    return TestClient(app)


@pytest.fixture
def skills_root(tmp_path: Path) -> Path:
    root = tmp_path / "skills_src"
    root.mkdir()
    _make_skill(root, "daily-digest")
    return root


def test_empty_ledger_reports_no_usage_rather_than_failing(skills_root: Path) -> None:
    body = _client(skills_root).get("/api/skills/usage").json()

    assert body["skills"] == []
    assert body["total_calls"] == 0
    assert body["window_days"] == 7


def test_the_report_ranks_by_calls_and_shows_the_earned_boost(
    skills_root: Path,
) -> None:
    ledger = get_skill_usage_log()
    for _ in range(3):
        ledger.record(skill_name="daily-digest", duration_ms=100, success=True)
    ledger.record(skill_name="todo-sort", duration_ms=50, success=False, error="boom")

    body = _client(skills_root).get("/api/skills/usage").json()

    assert [row["skill_name"] for row in body["skills"]] == [
        "daily-digest",
        "todo-sort",
    ]
    digest = body["skills"][0]
    assert (digest["calls"], digest["successes"]) == (3, 3)
    assert digest["success_rate"] == 1.0
    assert digest["avg_duration_ms"] == 100
    assert digest["last_used_at"] is not None
    assert digest["boost"] > 0.0
    # A skill that only fails has earned nothing to rank on.
    assert body["skills"][1]["boost"] == 0.0


def test_a_named_skill_is_reported_even_when_it_never_ran(skills_root: Path) -> None:
    body = _client(skills_root).get("/api/skills/usage?skill=never-used").json()

    assert body["skills"][0]["skill_name"] == "never-used"
    assert body["skills"][0]["calls"] == 0
    assert body["skills"][0]["success_rate"] == 0.0


def test_the_window_is_honoured(skills_root: Path) -> None:
    import time

    ledger = get_skill_usage_log()
    old = int(time.time() * 1000) - 40 * 24 * 60 * 60 * 1000
    ledger.record(skill_name="ancient", started_at_ms=old, finished_at_ms=old)

    wide = _client(skills_root).get("/api/skills/usage?days=90").json()
    narrow = _client(skills_root).get("/api/skills/usage?days=7").json()

    assert [row["skill_name"] for row in wide["skills"]] == ["ancient"]
    assert narrow["skills"] == []


def test_forgetting_a_skill_leaves_the_skill_but_drops_its_history(
    skills_root: Path,
) -> None:
    ledger = get_skill_usage_log()
    ledger.record(skill_name="daily-digest", success=True)
    ledger.record(skill_name="daily-digest", success=True)
    client = _client(skills_root)

    response = client.delete("/api/skills/usage/daily-digest")

    assert response.status_code == 200
    assert response.json()["deleted"] == 2
    assert client.get("/api/skills/usage").json()["skills"] == []
    # The skill itself is untouched — only the memory of using it is gone.
    assert client.get("/api/skills/daily-digest").status_code == 200


def test_usage_does_not_shadow_a_skill_named_usage(skills_root: Path) -> None:
    """/usage is declared before /{name}, so the report cannot be read as a skill."""
    _make_skill(skills_root, "usage")

    body = _client(skills_root).get("/api/skills/usage").json()

    assert "skills" in body
