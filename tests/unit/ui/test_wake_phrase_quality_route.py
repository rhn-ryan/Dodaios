"""PUT /api/settings/wake-word carries a phrase-quality hint (Phase 4).

The hint warns that the phrase is a media quote or made of everyday words. It
must appear in the save response and must never prevent the save.
"""
from __future__ import annotations

from fastapi import FastAPI
from fastapi.testclient import TestClient

from dodaios.ui.web.settings_routes import router


def _client() -> TestClient:
    app = FastAPI()
    app.include_router(router)
    return TestClient(app)


def _put(phrase: str) -> dict:
    resp = _client().put(
        "/api/settings/wake-word",
        json={"phrase": phrase, "engine": "auto", "persist": False},
    )
    assert resp.status_code == 200, resp.text
    return resp.json()


def test_saving_a_media_quote_warns_and_still_saves() -> None:
    body = _put("Hakuna matata")
    assert body["ok"] is True
    assert body["phrase"] == "Hakuna matata"
    quality = body["phrase_quality"]
    assert quality is not None
    assert quality["code"] == "media_quote"
    assert quality["suggestion"]


def test_saving_a_distinct_phrase_has_no_hint() -> None:
    body = _put("Hey Inaya")
    assert body["ok"] is True
    assert body["phrase_quality"] is None
