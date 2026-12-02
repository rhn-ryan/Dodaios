"""GET/POST /api/settings/wake-word/activations — the wake diagnostics surface.

Phase 0 of ``docs/plans/wake-false-activation.md``: a false activation must be
reviewable after the fact, and the person must be able to say "this was not me".
"""
from __future__ import annotations

from fastapi import FastAPI
from fastapi.testclient import TestClient

from dodaios.speech.wake_candidates import CandidateLog, WakeCandidate
from dodaios.ui.web.settings_routes import router


def _client() -> TestClient:
    app = FastAPI()
    app.include_router(router)
    return TestClient(app)


def _log_with_record(monkeypatch) -> CandidateLog:
    log = CandidateLog(path=None)
    log.record(
        WakeCandidate(
            decision="fired",
            phrase="Hey Inaya",
            transcript="hey inaya",
            match="hey inaya",
            rms=0.031,
            peak=0.21,
            echo_confirm="skipped_loud",
            speech_ms=900,
            confidence=0.41,
            reason="all wake gates passed",
        )
    )
    monkeypatch.setattr(
        "dodaios.speech.wake_candidates.candidate_log", lambda: log
    )
    return log


def test_get_lists_recent_candidates(monkeypatch) -> None:
    _log_with_record(monkeypatch)
    body = _client().get("/api/settings/wake-word/activations").json()
    assert body["ok"] is True
    assert body["count"] == 1
    record = body["activations"][0]
    assert record["decision"] == "fired"
    assert record["phrase"] == "Hey Inaya"
    assert record["echo_confirm"] == "skipped_loud"
    assert record["feedback"] == ""


def test_feedback_marks_a_false_activation(monkeypatch) -> None:
    log = _log_with_record(monkeypatch)
    candidate_id = log.recent()[0]["id"]
    resp = _client().post(
        f"/api/settings/wake-word/activations/{candidate_id}/feedback",
        json={"verdict": "not_me"},
    )
    assert resp.status_code == 200
    assert resp.json()["feedback"] == "not_me"
    assert log.recent()[0]["feedback"] == "not_me"


def test_feedback_on_an_aged_out_candidate_is_404(monkeypatch) -> None:
    _log_with_record(monkeypatch)
    resp = _client().post(
        "/api/settings/wake-word/activations/nope/feedback", json={"verdict": "me"}
    )
    assert resp.status_code == 404


def test_feedback_rejects_an_unknown_verdict(monkeypatch) -> None:
    log = _log_with_record(monkeypatch)
    candidate_id = log.recent()[0]["id"]
    resp = _client().post(
        f"/api/settings/wake-word/activations/{candidate_id}/feedback",
        json={"verdict": "maybe"},
    )
    assert resp.status_code == 422
