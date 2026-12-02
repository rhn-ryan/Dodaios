"""Strict mode: a wake waits for a spoken follow-up before a session opens.

Phase 4 of ``docs/plans/wake-false-activation.md``. Opt-in, for rooms where the
TV or a video call says the wake phrase: after a match that passed every gate,
the person hears the cue and the session opens only once audio recorded AFTER
the phrase carries speech. Silence means the room said it, not the person.

These tests pin the three things that matter:

* the DEFAULT (off) path is unchanged — a wake fires immediately;
* with it on, a silent room is suppressed and recorded as such;
* it can never brick the wake word: a missing speech verdict fails OPEN.
"""
from __future__ import annotations

import asyncio
from types import SimpleNamespace

import numpy as np

from dodaios.core.protocols import AudioChunk
from dodaios.speech.rolling_whisper_wake import RollingWhisperWake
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

    def __init__(self, verdict: bool | None) -> None:
        self._verdict = verdict
        self.calls = 0

    def measure(self, samples: object) -> SimpleNamespace | None:
        self.calls += 1
        if self._verdict is None:  # engine unavailable -> fail open
            return None
        return SimpleNamespace(
            speech_ms=900 if self._verdict else 0,
            coverage=0.5 if self._verdict else 0.0,
            has_sustained_speech=self._verdict,
        )


class _ContextSTT:
    """Always transcribes the phrase WITH extra words ("... what time is it").

    The extra context is deliberate: an exact-phrase-only match is already
    judged by the Phase 4 two-signal gate, which would mask what Strict mode
    does. A phrase carried inside a longer sentence reaches Strict mode's
    confirmation window, which is what these tests are about.
    """

    is_warm = True

    def __init__(self, text: str = "hey nico what time is it") -> None:
        self.bias_prompt = "Hey Nico"
        self._text = text
        self.calls = 0

    async def transcribe_pcm(
        self,
        pcm_bytes: bytes,
        sample_rate: int = 16_000,
        language: str | None = None,
        ignore_initial_prompt: bool = False,
    ) -> SimpleNamespace:
        self.calls += 1
        return SimpleNamespace(text=self._text, confidence=0.9, segments=())


async def _run(
    *,
    speech: _Speech,
    strict_mode: bool,
    strict_followup_s: float = 1.0,
    log: CandidateLog | None = None,
    cue: list[str] | None = None,
    wait_s: float = 3.0,
) -> tuple[list[str], CandidateLog, _Speech]:
    """Drive the detector over a quiet room that keeps saying the phrase."""

    async def _followup_cue() -> None:
        if cue is not None:
            cue.append("played")

    log = log or CandidateLog(path=None)
    wake = RollingWhisperWake(
        _ContextSTT(),
        pattern=compile_wake_matcher("Hey Nico"),
        poll_interval_s=0.02,
        # Production cooldown: a suppressed Strict-mode window must not re-cue
        # on the same repeating media audio every few seconds.
        cooldown_s=5.0,
        min_rms=0.0,
        min_peak=0.0,
        transcribe_timeout_s=5.0,
        speech_likelihood=speech,
        candidates=log,
        phrase="Hey Nico",
        strict_mode=strict_mode,
        strict_followup_s=strict_followup_s,
        on_followup_needed=_followup_cue,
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
        while True:  # a quiet room, steadily above the audio gates
            seed += 1
            await src.put(_noise_chunk(seed, 0.009))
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
    return got, log, speech


async def test_strict_mode_off_fires_without_waiting() -> None:
    """Default path: a passing match wakes immediately, cue never plays."""
    cue: list[str] = []
    got, log, _ = await _run(
        speech=_Speech(True), strict_mode=False, cue=cue, wait_s=2.0
    )
    assert got, "the default wake path stopped firing"
    assert cue == [], "the confirmation cue played with Strict mode off"
    assert log.recent()[0]["decision"] == "fired"


async def test_strict_mode_fires_once_a_followup_is_heard() -> None:
    """On: the session opens — after the person speaks, not before."""
    cue: list[str] = []
    got, log, _ = await _run(
        speech=_Speech(True), strict_mode=True, cue=cue, wait_s=3.0
    )
    assert got, "a spoken follow-up did not confirm the wake"
    assert cue == ["played"], "the person was never told to speak"
    record = log.recent()[0]
    assert record["decision"] == "fired"
    assert "strict mode" in record["reason"]


async def test_strict_mode_suppresses_a_silent_room() -> None:
    """On: the TV said the phrase and nobody spoke — no session opens."""
    cue: list[str] = []
    got, log, _ = await _run(
        speech=_Speech(False), strict_mode=True, cue=cue, wait_s=3.5
    )
    assert not got, "a silent room opened a session in Strict mode"
    assert cue == ["played"]
    decisions = {r["decision"] for r in log.recent()}
    assert "fired" not in decisions
    assert "suppressed_no_followup" in decisions, decisions
    record = next(
        r for r in log.recent() if r["decision"] == "suppressed_no_followup"
    )
    assert "no spoken follow-up" in record["reason"]


async def test_strict_mode_fails_open_without_a_speech_verdict() -> None:
    """No VAD verdict must never cost a wake — the mode confirms and fires."""
    got, log, _ = await _run(
        speech=_Speech(None), strict_mode=True, wait_s=3.0
    )
    assert got, "a missing speech verdict blocked the wake in Strict mode"
    record = log.recent()[0]
    assert record["decision"] == "fired"
    assert "no speech verdict" in record["reason"]


def test_set_strict_mode_flips_the_live_detector() -> None:
    """The settings switch applies to an armed detector without a mic reload."""
    wake = RollingWhisperWake(
        object(), pattern=compile_wake_matcher("Hey Nico"), strict_mode=False
    )
    assert wake._strict_mode is False  # noqa: SLF001
    wake.set_strict_mode(True, followup_s=30.0)
    assert wake._strict_mode is True  # noqa: SLF001
    # Clamped like the config field: a 30 s window would keep "confirming"
    # long after the person walked away.
    assert wake._strict_followup_s == 10.0  # noqa: SLF001
    wake.set_strict_mode(False)
    assert wake._strict_mode is False  # noqa: SLF001
