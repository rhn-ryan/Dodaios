"""GET/PUT /api/settings/wake-word — bundled Dodaios and custom wake-word REST surface."""

from __future__ import annotations

from types import SimpleNamespace

from fastapi import FastAPI
from fastapi.testclient import TestClient

from dodaios.core.config import WakeWordConfig
from dodaios.ui.web.settings_routes import router


class _FakePipeline:
    """Record live-applied wake plans and activation."""

    def __init__(self) -> None:
        self.applied = None
        self.activation: bool | None = None

    def set_wake_plan(self, plan: object) -> None:
        self.applied = plan

    def set_wake_activation(self, enabled: bool) -> None:
        self.activation = enabled


def _client(
    wake_word: WakeWordConfig | None = None,
    pipeline: object | None = None,
) -> TestClient:
    app = FastAPI()
    app.include_router(router)
    app.state.config = SimpleNamespace(
        trigger=SimpleNamespace(wake_word=wake_word or WakeWordConfig())
    )
    if pipeline is not None:
        app.state.speech_pipeline = pipeline
    return TestClient(app)


def test_get_returns_bundled_dodaios_and_custom_options() -> None:
    body = _client().get("/api/settings/wake-word").json()
    assert body["phrase"] == "Dodaios"
    assert body["engine"] == "auto"
    assert body["enabled"] is False
    assert body["wake_available"] is True
    assert body["language"] == "auto"
    assert "dodaios" in body["engines"]
    assert "auto" in body["engines"] and "stt_match" in body["engines"]
    assert isinstance(body["local_whisper_available"], bool)
    assert "sensitivity" not in body


def test_put_dodaios_resolves_bundled_engine() -> None:
    pipe = _FakePipeline()
    resp = _client(pipeline=pipe).put(
        "/api/settings/wake-word",
        json={"phrase": "Dodaios", "engine": "auto", "persist": False},
    )
    assert resp.status_code == 200
    body = resp.json()
    assert body["ok"] is True
    assert body["resolved_engine"] == "dodaios"
    assert body["wake_available"] is True
    assert body["applied_live"] is True
    assert body["restart_required"] is False
    assert pipe.applied is not None
    assert pipe.applied.engine == "dodaios"


def test_put_custom_phrase_never_resolves_to_a_pretrained_model() -> None:
    pipe = _FakePipeline()
    resp = _client(pipeline=pipe).put(
        "/api/settings/wake-word",
        json={"phrase": "Alexa", "engine": "auto", "persist": False},
    )
    assert resp.status_code == 200
    body = resp.json()
    assert body["ok"] is True
    assert body["resolved_engine"] in ("stt_match", "vosk_kws", "none")
    assert body["applied_live"] is True
    assert body["restart_required"] is False
    assert body["persisted"] is False
    assert pipe.applied is not None
    assert pipe.applied.oww_keyword == "alexa"


def test_put_without_pipeline_reports_restart_required() -> None:
    body = (
        _client()
        .put(
            "/api/settings/wake-word",
            json={"phrase": "Alexa", "engine": "auto", "persist": False},
        )
        .json()
    )
    assert body["applied_live"] is False
    assert body["restart_required"] is True


def test_put_omits_tuning_fields_so_persist_does_not_clobber(monkeypatch) -> None:
    from dodaios.core import config_writer

    captured: dict = {}

    def _fake_set_wake_word(
        phrase,
        *,
        engine=None,
        custom_model_path=None,
        fuzzy_match_ratio=None,
        path=None,
    ):
        captured.update(
            phrase=phrase,
            engine=engine,
            custom_model_path=custom_model_path,
            fuzzy_match_ratio=fuzzy_match_ratio,
        )

    monkeypatch.setattr(config_writer, "set_wake_word", _fake_set_wake_word)

    resp = _client().put(
        "/api/settings/wake-word",
        json={"phrase": "Computer", "engine": "auto", "persist": True},
    )
    assert resp.status_code == 200
    assert resp.json()["persisted"] is True
    assert captured["phrase"] == "Computer"
    assert captured["fuzzy_match_ratio"] is None
    assert "sensitivity" not in captured


def test_put_with_legacy_sensitivity_is_accepted_but_ignored() -> None:
    resp = _client().put(
        "/api/settings/wake-word",
        json={
            "phrase": "Computer",
            "engine": "auto",
            "sensitivity": 0.9,
            "persist": False,
        },
    )
    assert resp.status_code == 200
    assert "sensitivity" not in resp.json()


def test_download_model_route_reports_provisioning_result(monkeypatch) -> None:
    from dodaios.speech import wake_model_fetch as wmf

    monkeypatch.setattr(wmf, "resolve_wake_language", lambda _cfg: "en")
    monkeypatch.setattr(wmf, "ensure_vosk_model", lambda lang: f"/models/{lang}")
    monkeypatch.setattr(wmf, "vosk_model_present", lambda _lang: True)

    resp = _client().post("/api/settings/wake-word/download-model")
    assert resp.status_code == 200
    body = resp.json()
    assert body["ok"] is True
    assert body["present"] is True
    assert body["message_code"] == "model_ready"


def test_a_failing_wake_plan_preview_still_saves_the_name(monkeypatch) -> None:
    import dodaios.core.config_writer as config_writer
    import dodaios.speech.wake_phrase as wake_phrase

    def broken_plan(*_args, **_kwargs):
        raise RuntimeError("no wake plan on this machine")

    saved: list[str] = []
    monkeypatch.setattr(wake_phrase, "resolve_wake_plan", broken_plan)
    monkeypatch.setattr(config_writer, "set_wake_word", lambda phrase, **_kw: saved.append(phrase))
    pipe = _FakePipeline()
    resp = _client(pipeline=pipe).put(
        "/api/settings/wake-word",
        json={"phrase": "Jarvis", "engine": "auto", "persist": True},
    )
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["ok"] is True and body["persisted"] is True
    assert saved == ["Jarvis"]
    assert body["resolved_engine"] == "none" and body["wake_available"] is False
    assert pipe.applied is None and body["restart_required"] is True


def test_broken_install_cannot_enable_but_can_disable(monkeypatch, tmp_path) -> None:
    from dodaios import assets
    from dodaios.core import config_writer

    monkeypatch.setattr(assets, "_WAKEWORD_DIR", tmp_path)
    saved = []
    monkeypatch.setattr(config_writer, "set_wake_word_enabled", saved.append)
    client = _client(wake_word=WakeWordConfig(phrase="Dodaios", engine="dodaios"))
    assert not client.get("/api/settings/wake-word").json()["wake_available"]
    assert (
        client.post("/api/settings/wake-word/activation", json={"enabled": True}).status_code == 503
    )
    assert (
        client.post("/api/settings/wake-word/activation", json={"enabled": False}).status_code
        == 200
    )
    assert saved == [False]


def test_activation_live_applies_without_restart(monkeypatch) -> None:
    from dodaios.core import config_writer

    monkeypatch.setattr(config_writer, "set_wake_word_enabled", lambda _enabled: None)
    pipe = _FakePipeline()
    response = _client(pipeline=pipe).post(
        "/api/settings/wake-word/activation", json={"enabled": True}
    )

    assert response.status_code == 200
    assert response.json()["applied_live"] is True
    assert response.json()["restart_required"] is False
    assert pipe.activation is True


def test_activation_without_voice_pipeline_is_persisted_for_next_start(monkeypatch) -> None:
    from dodaios.core import config_writer

    persisted: list[bool] = []
    monkeypatch.setattr(config_writer, "set_wake_word_enabled", persisted.append)
    response = _client().post("/api/settings/wake-word/activation", json={"enabled": False})

    assert response.status_code == 200
    assert response.json()["applied_live"] is False
    assert response.json()["restart_required"] is True
    assert persisted == [False]


def test_activation_reports_a_failed_persist_instead_of_500(monkeypatch) -> None:
    """An unwritable jarvis.toml must not end onboarding (BUG-209).

    This route is the one write the wake-word step (04 of 05 on Windows/Linux)
    cannot avoid — all three of its paths call it — and the step has no Skip.
    Raising here turned a broken/locked config file into a dead first run at
    "HTTP 500". Every sibling settings writer reports `persisted: false` and
    answers 200; this one now does too, and names the reason.
    """
    from dodaios.core import config_writer

    def _boom(_enabled: bool) -> None:
        raise UnicodeDecodeError("utf-8", b"\xe9", 0, 1, "invalid continuation byte")

    monkeypatch.setattr(config_writer, "set_wake_word_enabled", _boom)
    pipe = _FakePipeline()
    response = _client(pipeline=pipe).post(
        "/api/settings/wake-word/activation", json={"enabled": True}
    )

    assert response.status_code == 200
    body = response.json()
    assert body["ok"] is True
    assert body["persisted"] is False
    assert "could not be saved" in body["message"]
    # The raw exception text stays in the server log, never in the response.
    assert "invalid continuation" not in body["message"]
    # The switch still reached the running pipeline — it just will not survive
    # a restart, which is exactly what `persisted` tells the caller.
    assert pipe.activation is True


def test_activation_reports_persisted_on_success(monkeypatch) -> None:
    from dodaios.core import config_writer

    monkeypatch.setattr(config_writer, "set_wake_word_enabled", lambda _enabled: None)
    body = _client().post("/api/settings/wake-word/activation", json={"enabled": True}).json()

    assert body["persisted"] is True
    assert body["message"] == ""
