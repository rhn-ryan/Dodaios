"""Wake gates for a loud room: fan/charger noise must not wake, speech must.

Phases 0, 2 and 3 of ``docs/plans/wake-false-activation.md``:

* Phase 0 — every candidate decision is recorded (numbers + verdict), so a
  false activation can be diagnosed after the fact.
* Phase 1 (the loud half) — a loud window no longer skips the bias-echo confirm
  on energy alone; loud noise runs the confirm and dies there.
* Phase 2 — a loud-room window whose matched transcript carries no sustained
  speech is suppressed, and a missing VAD engine never blocks a wake.
* Phase 3 — the ambient estimate rises with a loud room, and a window that
  carries no more energy than the room it sits in is suppressed, while a phrase
  spoken over that same room still fires.
"""
from __future__ import annotations

import asyncio
from types import SimpleNamespace

import numpy as np

from dodaios.core.protocols import AudioChunk
from dodaios.speech.rolling_whisper_wake import AmbientNoise, RollingWhisperWake
from dodaios.speech.wake_candidates import CandidateLog
from dodaios.speech.wake_phrase import compile_wake_matcher


def _noise_chunk(seed: int, rms: float, n: int = 1600) -> AudioChunk:
    """A 100 ms broadband-noise chunk whose RMS is approximately ``rms``."""
    rng = np.random.default_rng(seed)
    arr = np.clip(rng.normal(0.0, rms, n), -1.0, 1.0).astype(np.float32)
    return AudioChunk(
        pcm=(arr * 32767.0).astype(np.int16).tobytes(),
        sample_rate=16000,
        timestamp_ns=0,
    )


class _Speech:
    """Speech-likeness stand-in: sustained speech, none, or 'cannot measure'."""

    def __init__(self, verdict: bool | None, speech_ms: int = 900) -> None:
        self._verdict = verdict
        self._speech_ms = speech_ms

    def measure(self, samples: object) -> SimpleNamespace | None:
        if self._verdict is None:  # engine unavailable -> fail open
            return None
        return SimpleNamespace(
            speech_ms=self._speech_ms if self._verdict else 0,
            coverage=0.5 if self._verdict else 0.0,
            has_sustained_speech=self._verdict,
        )


class _ScriptedSTT:
    """Returns ``silence`` until ``phrase_after`` calls, then the phrase.

    Two phases are what a real loud room looks like: first the room is only
    noise (the primed decoder may echo the phrase there), and only later does a
    person actually speak it.
    """

    is_warm = True

    def __init__(self, phrase_after: int = 0, phrase: str = "Hey Nico") -> None:
        self.bias_prompt = phrase
        self._phrase = phrase
        self._phrase_after = phrase_after
        self.calls = 0
        self.unbiased_calls = 0

    async def transcribe_pcm(
        self,
        pcm_bytes: bytes,
        sample_rate: int = 16_000,
        language: str | None = None,
        ignore_initial_prompt: bool = False,
    ) -> SimpleNamespace:
        if ignore_initial_prompt:
            self.unbiased_calls += 1
            text = "Hey Niko"  # a real person is speaking in these scenarios
        else:
            self.calls += 1
            text = self._phrase if self.calls > self._phrase_after else ""
        return SimpleNamespace(text=text, confidence=0.9, segments=())


async def _run(
    *,
    stt: _ScriptedSTT,
    speech: _Speech,
    segments: list[tuple[float, int]],
    log: CandidateLog,
    wait_s: float = 3.0,
) -> list[str]:
    """Drive the detector over ``segments`` = [(rms, chunk_count), ...]."""
    wake = RollingWhisperWake(
        stt,
        pattern=compile_wake_matcher("Hey Nico"),
        poll_interval_s=0.02,
        cooldown_s=0.0,
        min_rms=0.0,
        min_peak=0.0,
        transcribe_timeout_s=5.0,
        speech_likelihood=speech,
        candidates=log,
        phrase="Hey Nico",
    )
    src: asyncio.Queue = asyncio.Queue()
    got: list[str] = []

    async def _iter():
        while True:
            item = await src.get()
            if item is None:
                return
            yield item

    async def _feed() -> None:
        seed = 0
        for rms, count in segments:
            for _ in range(count):
                seed += 1
                await src.put(_noise_chunk(seed, rms))
                await asyncio.sleep(0.005)
        while True:  # keep the buffer live until the test stops the detector
            seed += 1
            await src.put(_noise_chunk(seed, segments[-1][0]))
            await asyncio.sleep(0.005)

    async def _drain() -> None:
        async for keyword in wake.detect(_iter()):
            got.append(keyword)
            return

    feeder = asyncio.create_task(_feed())
    driver = asyncio.create_task(_drain())
    try:
        for _ in range(int(wait_s / 0.05)):
            if got:
                break
            await asyncio.sleep(0.05)
    finally:
        driver.cancel()
        feeder.cancel()
        for task in (driver, feeder):
            try:
                await task
            except (asyncio.CancelledError, Exception):  # noqa: BLE001, S110
                pass
    return got


def _log() -> CandidateLog:
    return CandidateLog(path=None)


async def test_candidate_record_shape_is_written_on_a_fire() -> None:
    """Phase 0: a fired wake leaves a diagnosable record, not just a log line."""
    log = _log()
    stt = _ScriptedSTT()
    got = await _run(
        stt=stt,
        speech=_Speech(True),
        segments=[(0.009, 40)],
        log=log,
        wait_s=2.0,
    )
    assert got, "genuine quiet wake was dropped"
    records = log.recent()
    assert records, "no candidate was recorded"
    record = records[0]
    assert record["decision"] == "fired"
    assert record["transcript"] and record["match"]
    for key in ("rms", "peak", "noise_floor", "match_gate", "ambient", "snr"):
        assert isinstance(record[key], float), key
    assert record["speech_ms"] > 0
    assert record["echo_confirm"] == "ran"  # below the loud bar -> confirm runs
    assert record["feedback"] == ""


async def test_fan_noise_window_is_suppressed_by_vad() -> None:
    """Phase 2: a loud room whose matched window carries no speech is noise.

    The room is loud first (the STT returns nothing while the ambient rises),
    then the primed decoder echoes the phrase on the same fan noise. Nothing
    spoke, so nothing may wake.
    """
    log = _log()
    stt = _ScriptedSTT(phrase_after=60)
    got = await _run(
        stt=stt,
        speech=_Speech(False),
        segments=[(0.03, 120)],
        log=log,
        wait_s=4.0,
    )
    assert not got, "a fan-noise window fired the wake"
    decisions = {r["decision"] for r in log.recent()}
    assert "fired" not in decisions
    assert decisions & {"suppressed_no_speech", "suppressed_room_noise"}, decisions


async def test_vad_unavailable_fails_open() -> None:
    """Phase 2: no VAD engine must never mean 'no wake' — the gate passes."""
    log = _log()
    stt = _ScriptedSTT()
    got = await _run(
        stt=stt,
        speech=_Speech(None),
        segments=[(0.009, 40)],
        log=log,
        wait_s=2.0,
    )
    assert got, "a missing speech-likeness engine blocked a genuine wake"
    assert log.recent()[0]["speech_ms"] == -1  # recorded as 'not measured'


async def test_phrase_above_loud_room_fires() -> None:
    """Phase 3: the same loud room, but the phrase is spoken OVER it."""
    log = _log()
    stt = _ScriptedSTT(phrase_after=60)
    got = await _run(
        stt=stt,
        speech=_Speech(True),
        # ~1.5 s of loud room, then speech at real speaking volume above it.
        segments=[(0.03, 120), (0.12, 60)],
        log=log,
        wait_s=4.0,
    )
    assert got, "a phrase spoken over a loud room was suppressed"


async def test_exact_phrase_needs_two_signals() -> None:
    """Phase 4: a bare exact-phrase hit needs speech, not only a second pass.

    A quiet room, so no loud-room gate is armed. The biased decoder returns
    exactly the phrase and the unprimed ear answers with real words — the shape
    that used to fire on one signal. The window carries no sustained speech, so
    the second signal is missing and the wake must not open a session.
    """
    log = _log()
    stt = _ScriptedSTT()
    got = await _run(
        stt=stt,
        speech=_Speech(False),
        segments=[(0.009, 40)],
        log=log,
        wait_s=2.0,
    )
    assert not got, "an exact-phrase-only match fired without a speech signal"
    assert stt.unbiased_calls >= 1, "the second pass never ran"
    decisions = {r["decision"] for r in log.recent()}
    assert "fired" not in decisions
    assert "suppressed_no_speech" in decisions, decisions
    record = next(r for r in log.recent() if r["decision"] == "suppressed_no_speech")
    assert "exact-phrase-only" in record["reason"]


def test_ambient_floor_rises_with_loud_room() -> None:
    """Phase 3: the ambient estimate follows a room in BOTH directions."""
    ambient = AmbientNoise()
    assert not ambient.is_loud
    before = ambient.ambient
    for _ in range(60):
        ambient.update(0.03)
    assert ambient.ambient > before
    assert ambient.is_loud, "a loud room never registered as loud"
    loud = ambient.ambient
    # A fan window at the room level is not a wake; speech above it is.
    assert ambient.is_room_noise(loud * 1.05)
    assert not ambient.is_room_noise(loud * 3.0)
    # Slow fall-back: a moment of quiet does not erase the room level.
    for _ in range(5):
        ambient.update(0.002)
    assert ambient.ambient > loud * 0.5
