"""Rolling-window Whisper wake detection — robust wake without a VAD dependency.

Unlike `whisper_wake.py` (which waits for a VAD endpoint and fails on quiet
mics): here a 2.5-second ring buffer of audio is held and transcribed by
Whisper every 500 ms. If "jarvis" shows up in the transcript — trigger.

Advantages:
- No VAD dependency → also works at a low mic level
- Triggers immediately (500 ms polling interval), not only after speech ends
- Uses Whisper (natively German-capable) → no English-training bias

Disadvantages:
- Higher GPU load (Whisper runs continuously instead of only at utterance end)
- On an RTX 5070 Ti with distil-large-v3: ~80-150 ms per 2.5-second transcription
  = ~20 % GPU usage at a 500 ms poll interval

Parameters:
- `window_s`: buffer length (default 2.5 s — long enough for "Hey Jarvis")
- `poll_interval_s`: how often we transcribe (default 0.5 s)
- `cooldown_s`: don't trigger again immediately after a trigger (default 2 s)
"""
from __future__ import annotations

import asyncio
import logging
import os
import re
import time
import wave
from collections import deque
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import numpy as np

from dodaios.audio.capture import pcm_bytes_to_np
from dodaios.core.protocols import AudioChunk

# ``pattern=`` accepts a compiled regex or a ``WakeMatcher`` (duck-types
# ``.search().group(0)``). There is NO default pattern: the product ships no
# wake word (design 2026-07-07), so every caller passes the configured
# phrase's matcher from the wake plan — the same object the prefix verifier
# uses, so the two STT wake paths can never drift apart (BUG-008).
from dodaios.speech.wake_candidates import (
    DECISION_FIRED,
    DECISION_SUPPRESSED_ECHO,
    DECISION_SUPPRESSED_NO_FOLLOWUP,
    DECISION_SUPPRESSED_NO_SPEECH,
    DECISION_SUPPRESSED_ROOM_NOISE,
    DECISION_SUPPRESSED_SILENCE,
    CandidateLog,
    WakeCandidate,
    candidate_log,
)
from dodaios.core.wake_constants import (
    STT_HALLUCINATION_RE,
    normalize_phrase_for_match,
)
from dodaios.plugins.stt.fwhisper import FasterWhisperProvider, TranscribeBusy

log = logging.getLogger("jarvis.wake.rolling")


# Watchdog directory for debug WAVs
DEBUG_DIR = Path(os.environ.get("JARVIS_DEBUG_DIR", "./data/wake_debug"))

# Production default is OFF. The watchdog WAV dump writes ONE WAV file per
# transcribed wake window SYNCHRONOUSLY inside the poll loop. Left on, it both
# (a) accumulates unbounded — a live box reached 218k files in data/wake_debug/
# 2026-06-29 — and (b) on Windows, writing into a directory that large is slow,
# so the disk I/O lands ON the wake hot path and adds latency to every poll
# (the user's "no delay" requirement). Opt in for debugging with
# JARVIS_WAKE_DEBUG_WAVS=1; otherwise the wake path never touches the disk.
_DEBUG_WAVS_ENV = os.environ.get("JARVIS_WAKE_DEBUG_WAVS", "").strip().lower() in (
    "1", "true", "yes", "on",
)

# Strict mode (Phase 4, opt-in) judges the follow-up on audio recorded AFTER
# the phrase, never on the window that contains the phrase itself — that window
# always carries the person's speech, so measuring it would confirm every wake
# instantly and make the mode a no-op. Half a second of fresh audio is enough
# for the Silero verdict to mean something without eating the whole window.
_STRICT_MIN_FRESH_S = 0.5

# After this many CONSECUTIVE transcription failures (a timeout = the local
# Whisper hung, or a "busy" skip because a prior call is wedged holding the
# model), rebuild the wake model fresh via ``stt.recover()``. Forensic
# 2026-06-29: a custom wake ("Hey Nico") went dead for 2 HOURS — every transcribe
# timed out at 8 s, abandoned, retried, hung again, forever; an app restart did
# not even clear it. The timeout only BOUNDS a hang; it never RECOVERS. A run of
# failures with zero successes is the wedge signature (a legitimate VAD-probe
# overlap clears in 1-2 polls and resets the counter on the next success).
# 2026-06-30 (live logs showed the base/cpu model wedging dozens of times a day,
# each dead window swallowing spoken wakes -> "say it 2-3 times"): lowered 5 -> 2
# so the deaf window is as short as possible. Two consecutive failures with zero
# successes in between is already an unambiguous wedge; a lone transient overlap
# clears on the very next successful poll and resets the counter, so 2 does not
# fire spuriously.
_WEDGE_RECOVER_AFTER_FAILS = 2

# Hard cap on a CONTINUOUS run of ``TranscribeBusy`` polls before the in-flight
# call is declared truly hung and the model is rebuilt. A busy poll right after
# an abandoned timeout is the SAME still-running call, not a second independent
# failure — the old accounting counted it toward ``_WEDGE_RECOVER_AFTER_FAILS``,
# so ONE transcription slower than the 8 s cap (routine under boot/CPU load,
# p95 was measured at 5.3 s under contention) tore down a healthy model, and
# the lazy cold rebuild inside the NEXT poll's 8 s timeout re-wedged — a
# self-perpetuating deaf cycle (live log 2026-07-02 08:21-08:26: three recover
# cycles in 2 minutes while the user was audibly speaking). 20 s tolerates any
# slow-but-alive call (which frees the lock and resets the streak on return)
# while a genuine BUG-036 hang (un-cancellable native call) is still recovered
# in bounded time (~8 s timeout + this cap).
_BUSY_HANG_RECOVER_S = 20.0

# Silence gate on a MATCH (not on the pre-transcription decision). A wake
# Whisper primed with ``initial_prompt=<phrase>`` does not just lift recall — on
# a near-silent / steady-noise window it HALLUCINATES the primed phrase verbatim
# and Jarvis "fires out of complete silence" (live forensic 2026-07-02: 'Hey
# Fable' transcribed at window rms 0.0036-0.0043 — below idle hiss — with nobody
# speaking; the same silent windows also produced random hallucinations like
# 'my own great wrist music.'). The strict phrase matcher cannot help (the text
# IS the phrase) and the bias-echo confirm has holes: it skips a hallucination
# carrying extra invented words, and it fails OPEN when its second STT pass
# errors. The physical discriminator is energy — a genuine spoken wake carries a
# real speech burst whose window rms clears this floor, while a
# silence-hallucination sits at the noise floor. This mirrors the OpenWakeWord
# path's ``CUSTOM_WAKE_MIN_RMS`` silence gate.
#
# Bounds (data-derived — do NOT raise above the quiet-mic recall contract): the
# observed silence-ghost cluster tops out at rms 0.0043 and idle hiss at
# ~0.0046, while a genuine QUIET wake is pinned at window rms ~0.009 by
# tests/unit/speech/test_rolling_whisper_wake_quiet_mic.py. 0.006 sits cleanly
# between — above every observed silence-hallucination, comfortably below the
# quietest genuine wake. It gates ONLY whether a matched transcript is trusted;
# it never blocks transcription, so nothing that could be a wake is skipped.
_MATCH_MIN_SPEECH_RMS = 0.006

# Latency: skip the bias-echo confirm's SECOND transcription when the matched
# window is clearly LOUD. A window at real speaking volume is genuine speech,
# never a silence echo, so the ~0.5 s unbiased re-transcription (measured
# 0.56 s on a warm base/cpu wake model, live log 2026-07-02) is pure delay
# there. Below this level the confirm still runs (the borderline band, where a
# quiet primed hallucination is plausible). This roughly halves wake latency on
# a normal, clearly-spoken wake — every genuine wake in the live log peaked at
# rms 0.027-0.12, well above this bar. Silence is handled earlier and more
# cheaply by the raw energy gate (``_MATCH_MIN_SPEECH_RMS``).
_ECHO_CONFIRM_SKIP_RMS = 0.02

# Session-relative noise-floor calibration (fresh-machine forensics Bug 17 /
# AP-23 audit finding 9). The absolute gates above were measured on the
# maintainer's mic (idle hiss ~0.0046 rms); a quieter laptop input path puts
# REAL speech at 0.003-0.006 rms — below _MATCH_MIN_SPEECH_RMS and partly
# below ``min_peak`` — so a genuine wake was dropped silently. Each energy
# gate is therefore calibrated against the SESSION's own noise floor,
# strictly LOWER-ONLY:
#
#     effective = min(configured_absolute, max(K * floor, absolute_minimum))
#
# On the maintainer's mic every effective gate equals the legacy absolute
# (floor ~0.0046 puts K*floor above each cap), so all historical
# measurements and pins above stay valid. On a quiet mic the gates scale
# down with the floor — and the AP-27 discriminator survives BY
# CONSTRUCTION: a bias-primed silence hallucination sits AT the noise floor
# while the match gate sits at ``_MATCH_GATE_K`` x the floor, on ANY mic
# gain. The absolute minimums keep a muted mic's digital silence
# (rms ~1e-5) below every gate forever.
_FLOOR_INIT = 0.004          # ~the maintainer hiss: gates START at legacy values
_FLOOR_ABS_MIN = 0.0002      # digital-mute numeric noise never defines a floor
_FLOOR_ALPHA = 0.05          # EMA weight per quiet polled window
_FLOOR_QUIET_BAND = 1.5      # a window this close to the floor counts as quiet
_MATCH_GATE_K = 1.4          # ghost ≈ 1.0x floor, quiet genuine wake ≥ ~2x floor
_MATCH_GATE_ABS_MIN = 0.0015
_RMS_GATE_K = 1.2
_RMS_GATE_ABS_MIN = 0.001
_PEAK_GATE_K = 2.5
_PEAK_GATE_ABS_MIN = 0.002

# Ambient estimate that can RISE (Phase 3 of the wake RCA). SessionNoiseFloor is
# deliberately lower-only — it exists to keep a quiet mic working — so it can
# never describe a LOUD room, which is exactly the reported false-activation
# condition (charger on, fans at full tilt, TV playing). This second estimate
# follows the room in both directions, which lets one gate say "this matched
# window carries no more energy than the room it sits in".
#
# Scope is the important part: the gate only applies once the ambient is
# genuinely loud (``_LOUD_ROOM_AMBIENT``, ~the level where the old echo-confirm
# bypass kicked in). A quiet room can never be "too loud to wake", so the
# quiet-mic recall contract is untouched by construction. The margin is
# deliberately small (1.15x, ~1.2 dB) rather than a textbook 6 dB: a genuine
# wake over a loud room measured live at 0.027-0.12 rms against ~0.02 room
# noise is only 1.35x-6x, and a 2x bar would have suppressed real wakes. The
# gate is a floor on "is there any speech energy above the room", not a
# voice-activity classifier — the speech-likeness gate above it does that job.
# Slow attack, faster release (the order matters). A person speaking over a
# loud room must NOT drag the estimate up to their own voice, or the wake ends
# up "too loud to hear" — the reason the rise is a fifth of the fall.
_AMBIENT_ALPHA_RISE = 0.02   # slow toward a louder room
_AMBIENT_ALPHA_FALL = 0.08   # quicker back down when the room calms
_LOUD_ROOM_AMBIENT = 0.012
_LOUD_ROOM_SNR_MIN = 1.15


class SessionNoiseFloor:
    """EMA estimate of the session's noise floor over per-window RMS values.

    Only windows in the quiet band (below ``quiet_band`` x the current floor)
    update the estimate, so speech never drags the floor up; the floor may
    drift up slowly when the ROOM gets noisier (each step is bounded by the
    band) and is clamped to ``abs_min`` so a muted mic cannot zero it.
    """

    def __init__(
        self,
        initial: float = _FLOOR_INIT,
        abs_min: float = _FLOOR_ABS_MIN,
        alpha: float = _FLOOR_ALPHA,
        quiet_band: float = _FLOOR_QUIET_BAND,
    ) -> None:
        self._floor = float(initial)
        self._abs_min = float(abs_min)
        self._alpha = float(alpha)
        self._quiet_band = float(quiet_band)

    @property
    def floor(self) -> float:
        return self._floor

    def update(self, rms: float) -> None:
        if rms < self._floor * self._quiet_band:
            floor = (1.0 - self._alpha) * self._floor + self._alpha * rms
            self._floor = max(floor, self._abs_min)

    def gate(self, configured: float, k: float, abs_min: float) -> float:
        """Lower-only effective gate: never above ``configured``; a
        ``configured <= 0`` keeps the caller's explicit opt-out."""
        if configured <= 0.0:
            return configured
        return min(configured, max(k * self._floor, abs_min))


class AmbientNoise:
    """Session-relative ambient level that may RISE as well as fall.

    ``SessionNoiseFloor`` is lower-only on purpose (a quiet mic must keep
    working), so it can never describe a loud room — the reported
    false-activation condition. This estimate follows the room both ways and
    answers one question at the match site: does this matched window carry any
    more energy than the room it sits in?

    Counting runs on the RAW per-window RMS, before peak normalisation, for
    every polled window (speech included): in a loud room most windows are
    noise, so the estimate converges on the room and a genuine wake still lands
    above it, while the slow fall-back keeps a second of silence from erasing
    what the room is actually doing.
    """

    def __init__(
        self,
        initial: float = _FLOOR_INIT,
        alpha_rise: float = _AMBIENT_ALPHA_RISE,
        alpha_fall: float = _AMBIENT_ALPHA_FALL,
        abs_min: float = _FLOOR_ABS_MIN,
    ) -> None:
        self._ambient = float(initial)
        self._alpha_rise = float(alpha_rise)
        self._alpha_fall = float(alpha_fall)
        self._abs_min = float(abs_min)

    @property
    def ambient(self) -> float:
        return self._ambient

    @property
    def is_loud(self) -> bool:
        """True once the room is loud enough for the room-noise gate to apply."""
        return self._ambient >= _LOUD_ROOM_AMBIENT

    def update(self, rms: float) -> None:
        alpha = self._alpha_rise if rms > self._ambient else self._alpha_fall
        self._ambient = max(
            (1.0 - alpha) * self._ambient + alpha * float(rms), self._abs_min
        )

    def snr(self, rms: float) -> float:
        """Window RMS relative to the ambient estimate (1.0 = at the room level)."""
        if self._ambient <= 0.0:
            return float("inf")
        return float(rms) / self._ambient

    def is_room_noise(self, rms: float, reference: float | None = None) -> bool:
        """True when a LOUD room's matched window is indistinguishable from it.

        ``reference`` lets the caller judge a window against the room level as
        it was BEFORE that window contributed to the estimate.
        """
        level = self._ambient if reference is None else float(reference)
        if level < _LOUD_ROOM_AMBIENT:
            return False
        return float(rms) < level * _LOUD_ROOM_SNR_MIN


def _save_wav(pcm_bytes: bytes, sample_rate: int, path: Path) -> None:
    """Writes int16 PCM as a valid WAV file."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with wave.open(str(path), "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)  # int16 = 2 bytes
        wf.setframerate(sample_rate)
        wf.writeframes(pcm_bytes)


def _segment_no_speech_probs(transcript: Any) -> list[float]:
    probs: list[float] = []
    for seg in getattr(transcript, "segments", ()) or ():
        if not isinstance(seg, dict):
            continue
        value = seg.get("no_speech_prob")
        if value is None:
            continue
        try:
            probs.append(float(value))
        except (TypeError, ValueError):
            continue
    return probs


def _reliable_wake_transcript(
    transcript: Any,
    *,
    min_confidence: float,
    max_no_speech_prob: float,
) -> bool:
    try:
        confidence = float(getattr(transcript, "confidence", 0.0) or 0.0)
    except (TypeError, ValueError):
        confidence = 0.0
    if confidence < min_confidence:
        return False
    return not any(
        prob > max_no_speech_prob for prob in _segment_no_speech_probs(transcript)
    )


class RollingWhisperWake:
    """Rolling-Window Wake-Detection per Whisper-Transkription."""

    def __init__(
        self,
        stt: FasterWhisperProvider,
        # Either a compiled regex or a WakeMatcher — both expose
        # ``.search(text)`` returning an object with ``.group(0)``. REQUIRED:
        # there is no shipped default wake pattern (design 2026-07-07).
        pattern: Any,
        window_s: float = 1.8,        # shorter = less silence share = higher avg RMS
        # 2026-06-30 ("~0.5 s delay"): 0.3 -> 0.2 so a spoken custom wake reaches
        # the bar within one snappier poll. The gates skip silence cheaply, so the
        # extra polls only transcribe when a window actually passes the audio
        # gates — negligible extra cost, a visibly faster reaction.
        poll_interval_s: float = 0.12,
        cooldown_s: float = 5.0,      # longer cooldown → less over-triggering
        sample_rate: int = 16_000,
        # 2026-04-22 (3rd iteration): RMS/peak gates back down to low. The
        # user's headset input level is very quiet (typically rms 0.01-0.02
        # at normal speaking volume). Higher gates blocked genuine "Hey Jarvis".
        # Protection against hallucinations now comes from the pattern alone:
        # Whisper hallucinates "JARVIS.", "Vielen Dank.", "Thank you" — none of  # i18n-allow
        # these match our pattern (only "hey/hi/hallo" + the jarv- stem).
        # Whisper does get called a bit more often as a result (more GPU load),
        # but the trigger behavior is correct — exactly what the user wants.
        min_rms: float = 0.003,
        # 2026-06-29 (mission "wake only triggers when shouting"): the raw peak
        # gate runs BEFORE transcription on a quiet mic, so a normal-volume
        # custom wake ("Hey Nico") whose window peaks below the legacy 0.02 was
        # dropped silently — only a shout cleared it. 2026-06-30: lowered further
        # 0.012 -> 0.008 because a downloader on an even quieter built-in laptop
        # mic still peaked below 0.012. 0.008 still sits well above the ~0.0046
        # idle-hiss level (pinned gated by test_stats_count_a_sub_peak_window),
        # and the ``min_rms`` silence guard (pinned >= 0.003) plus the confidence +
        # no_speech + pattern gates remain the real false-positive guards on
        # whatever does reach Whisper.
        min_peak: float = 0.008,
        save_debug_wavs: bool = False,  # Watchdog-Modus — OFF in prod (env opt-in)
        heartbeat_interval_s: float = 3.0,
        # Peak normalization instead of a fixed gain: measures the audio peak,
        # dynamically applies whatever gain is needed to reach -3 dBFS.
        # Substitutes for a missing Windows/hardware mic boost WITHOUT clipping.
        # During silence/quiet noise the gain is capped (max_gain_db).
        target_peak_dbfs: float = -3.0,
        max_gain_db: float = 40.0,
        language: str = "de",  # input language, not output
        # faster-whisper's exp(avg_logprob) score is harsh on 1-2 word wake
        # chunks: live, cleanly-heard custom-name wakes land at ~0.28-0.52 (real
        # samples 2026-06-23: "Ruben." 0.318, "Hey Ruhm" 0.365, "Hey Ruben" 0.52).
        # A 0.45 floor rejected EVERY genuine wake (142 rejects / 0 accepts in one
        # evening). That floor was built to suppress *prompt-bias* hallucinations,
        # but the bias is now disabled (build_wake_whisper passes initial_prompt
        # =None), so the pattern itself is the hallucination guard — a random
        # mis-hear does not match the specific wake phrase — and the
        # ``max_no_speech_prob`` gate below still rejects silence/noise. Keep only
        # a low sanity floor that still drops a near-zero-confidence transcript
        # (regression: a 0.2-confidence match must stay rejected).
        # 2026-06-29 (mission "wake fails repeatedly / only when shouting"): 0.28
        # sat at the very BOTTOM of the measured genuine-wake band (0.28-0.52), so
        # a quiet-but-correct wake under-scored it and was rejected — louder =
        # higher confidence = accepted, which IS the "only when shouting" symptom.
        # Lowered to 0.22: still strictly above the 0.2 hallucination floor the
        # regression test pins, but it no longer clips the quiet tail of genuine
        # wakes. The phrase pattern + no_speech gate remain the real guards.
        min_wake_confidence: float = 0.22,
        max_no_speech_prob: float = 0.6,
        # Hard ceiling on a SINGLE transcription. Live forensic 2026-06-29
        # (data/jarvis_desktop.log): the local faster-whisper ``transcribe_pcm``
        # hung mid-session (no error, no return) and, with no cap, the poll loop
        # blocked on that one ``await`` forever — the chunk consumer stayed alive
        # (audio kept flowing, max-rms up to 0.27 while the user spoke) but ZERO
        # transcripts were produced for 12 min and the custom wake word ("Hey
        # Nico") was permanently dead. A genuine transcription of a ~1.8 s window
        # is ~0.1 s (GPU) to ~1 s (CPU base), so a multi-second cap never cuts a
        # real one but lets the loop ABANDON a hung call and re-poll fresh audio
        # (self-healing — the "no dead state blocks waking" guarantee). Mirrors
        # the OWW prefix-verifier's _WAKE_VERIFY_TIMEOUT_S. Set high enough to
        # tolerate a slow/loaded CPU box (€5-VPS doctrine); <= 0 disables the cap.
        transcribe_timeout_s: float = 8.0,
        # Boot serialisation (TTU forensic 2026-07-02): how long to wait for the
        # provider's one-off warm-up (owned by the pipeline's deferred loader)
        # before this loop warms the model itself as a fallback owner. Polling
        # transcribe WHILE the model loads used to cascade: 8 s timeout ->
        # TranscribeBusy -> self-heal recover() threw the half-loaded model away
        # -> reload from scratch under the boot CPU storm (114.7 s for a ~4 s
        # load). The poll phase therefore starts only on a warm model.
        warm_wait_fallback_s: float = 20.0,
        # How long a CONTINUOUS TranscribeBusy streak may run before the
        # in-flight call counts as truly hung (see _BUSY_HANG_RECOVER_S).
        busy_hang_recover_s: float = _BUSY_HANG_RECOVER_S,
        # Speech-energy floor a MATCHED window must clear to be trusted. A
        # bias-primed decoder hallucinates the phrase on silence; a real wake
        # carries a speech burst above this floor (see _MATCH_MIN_SPEECH_RMS).
        # <= 0 disables the gate (tests that inject pre-transcribed text).
        match_min_rms: float = _MATCH_MIN_SPEECH_RMS,
        # Speech-likeness scorer (Phase 2): any object exposing
        # ``measure(float32 samples) -> SpeechWindow | None``. ``None`` builds
        # the bundled-Silero default; a scorer that cannot measure returns
        # ``None`` and every gate that needs it passes (fail-open — a missing
        # VAD must never brick the wake word). Tests inject a stub here.
        speech_likelihood: Any | None = None,
        # Candidate diagnostics ring (Phase 0). Defaults to the process-wide
        # log under the app data dir; None-value records are never written.
        candidates: CandidateLog | None = None,
        # The configured wake phrase, recorded with each candidate so a log line
        # explains itself after the phrase is renamed.
        phrase: str = "",
        # Phase 4 optional Strict mode (docs/plans/wake-false-activation.md).
        # OFF by default. When on, a match that passed EVERY gate does not fire
        # yet: the person hears ``on_followup_needed`` and must speak within
        # ``strict_followup_s``; if the window stays speechless the match was
        # the room (a TV saying the phrase) and no session opens. This is for
        # media-talking rooms — it costs a pause on every genuine bare wake.
        strict_mode: bool = False,
        strict_followup_s: float = 4.0,
        # Played once when a match enters the Strict-mode confirmation window.
        # The cue is what makes the delay fair: without it the person cannot
        # know that speaking is what confirms the wake. Async, awaited in the
        # poll loop; any failure is swallowed (an earcon must never cost a wake).
        on_followup_needed: Any | None = None,
    ) -> None:
        self._stt = stt
        self._pattern = pattern
        self._warm_wait_fallback_s = float(warm_wait_fallback_s)
        self._busy_hang_recover_s = float(busy_hang_recover_s)
        self._window_samples = int(window_s * sample_rate)
        self._poll_interval_s = poll_interval_s
        self._cooldown_s = cooldown_s
        self._sample_rate = sample_rate
        self._min_rms = min_rms
        # Caller flag OR the env opt-in. Default OFF so the wake poll loop never
        # does synchronous disk I/O (latency) or accretes a huge WAV dir in prod.
        self._save_debug_wavs = bool(save_debug_wavs) or _DEBUG_WAVS_ENV
        self._heartbeat_interval_s = heartbeat_interval_s
        self._target_peak = float(10.0 ** (target_peak_dbfs / 20.0))  # -3 dBFS ≈ 0.707
        self._max_gain_factor = float(10.0 ** (max_gain_db / 20.0))    # 40 dB = 100x
        self._min_peak = min_peak
        # Pin wake transcription to a fixed language — auto-detect on 1.8s
        # chunks often falsely flips to EN (user speaks DE, Whisper
        # hallucinates "Thank you"). None = auto (not recommended).
        self._language: str | None = language
        self._min_wake_confidence = min_wake_confidence
        self._max_no_speech_prob = max_no_speech_prob
        self._transcribe_timeout_s = float(transcribe_timeout_s)
        self._match_min_rms = float(match_min_rms)
        # Session-relative gate calibration — see SessionNoiseFloor above.
        self._noise_floor = SessionNoiseFloor()
        # Room level that may rise, for the loud-room gate (see AmbientNoise).
        self._ambient = AmbientNoise()
        self._phrase = str(phrase or "")
        # Injected scorer. Production (pipeline.py) supplies a SpeechLikelihood
        # built from the bundled Silero model; callers that do not (unit tests,
        # wake_bench) keep None and the gates that need it fail open, exactly
        # as before the scorer existed. We deliberately do NOT auto-construct
        # here: doing so would change the default behaviour every direct
        # constructor (including tests) inherited, and would silently re-enable
        # gates on synthetic audio.
        self._speech = speech_likelihood
        self._candidates = candidates if candidates is not None else candidate_log()
        # Strict mode (Phase 4, opt-in). The window is clamped for the same
        # reason the config field is: a 0 s window is a silent no-op and a
        # 30 s one keeps the microphone "confirming" long after the person
        # walked away.
        self._strict_mode = bool(strict_mode)
        self._strict_followup_s = min(10.0, max(1.0, float(strict_followup_s)))
        self._on_followup_needed = on_followup_needed
        # Statistics for the heartbeat
        self._chunks_seen = 0
        self._total_bytes = 0
        self._max_rms = 0.0
        self._last_transcript = ""
        self._last_heartbeat_t = time.time()
        # Per-session debug counters (mirrors OpenWakeWordProvider.stats() so the
        # two wake paths report the same way). They make the stt_match path's
        # "wake never fires / sometimes stops entirely" diagnosable: a user can
        # see how many windows were evaluated, how many were too quiet to even
        # transcribe (gated_peak / gated_rms), how many reached Whisper, and why
        # each transcript was dropped — instead of a silent dead listener.
        self._stat_windows_polled = 0
        self._stat_gated_rms = 0
        self._stat_gated_peak = 0
        self._stat_transcribed = 0
        self._stat_empty = 0
        self._stat_rejected_unreliable = 0
        self._stat_rejected_no_match = 0
        self._stat_matched = 0
        self._stat_suppressed_cooldown = 0
        self._stat_suppressed_echo = 0
        self._stat_suppressed_silence = 0
        self._stat_suppressed_no_speech = 0
        self._stat_suppressed_room_noise = 0
        self._stat_suppressed_no_followup = 0

    def _record_candidate(self, candidate: WakeCandidate) -> None:
        """Log one candidate decision and keep it for the Settings list.

        Phase 0 of the wake RCA: a false activation must be diagnosable after
        the fact. One INFO line carries every gate input, so a live log answers
        "why did that fire" without a debugger, and the same record lands in the
        bounded ring the API/UI reads. Diagnostics only — every failure here is
        swallowed, because losing a log line must never cost a wake.
        """
        try:
            if len(candidate.transcript) > 240:
                candidate.transcript = candidate.transcript[:240] + "…"
            log.info(
                "wake-candidate: %s match=%r rms=%.4f peak=%.3f gate=%.4f "
                "floor=%.4f ambient=%.4f snr=%.2f speech=%dms cov=%.2f "
                "conf=%.2f echo=%s transcript=%r reason=%s",
                candidate.decision or "unknown",
                candidate.match,
                candidate.rms,
                candidate.peak,
                candidate.match_gate,
                candidate.noise_floor,
                candidate.ambient,
                candidate.snr,
                candidate.speech_ms,
                candidate.speech_coverage,
                candidate.confidence,
                candidate.echo_confirm or "-",
                candidate.transcript,
                candidate.reason,
            )
            self._candidates.record(candidate)
        except Exception as exc:  # noqa: BLE001 — a record must never break the wake
            log.debug("wake-candidate not recorded: %s", exc)

    def _effective_min_rms(self) -> float:
        return self._noise_floor.gate(self._min_rms, _RMS_GATE_K, _RMS_GATE_ABS_MIN)

    def _effective_min_peak(self) -> float:
        return self._noise_floor.gate(self._min_peak, _PEAK_GATE_K, _PEAK_GATE_ABS_MIN)

    def _effective_match_min_rms(self) -> float:
        return self._noise_floor.gate(
            self._match_min_rms, _MATCH_GATE_K, _MATCH_GATE_ABS_MIN
        )

    def stats(self) -> dict[str, int]:
        """Snapshot of this listen session's wake-evaluation counters.

        Keys: ``windows_polled`` (snapshots that reached the audio gates),
        ``gated_rms`` / ``gated_peak`` (dropped as silence / sub-speech BEFORE
        Whisper), ``transcribed`` (Whisper calls), ``empty`` (blank transcript),
        ``rejected_unreliable`` (confidence/no_speech gate), ``rejected_no_match``
        (transcript did not contain the wake phrase), ``matched`` (wake yielded),
        ``suppressed_cooldown`` (in the debounce window). Surfaced in the
        heartbeat log; the analogue of ``OpenWakeWordProvider.stats()``.
        """
        return {
            "windows_polled": self._stat_windows_polled,
            "gated_rms": self._stat_gated_rms,
            "gated_peak": self._stat_gated_peak,
            "transcribed": self._stat_transcribed,
            "empty": self._stat_empty,
            "rejected_unreliable": self._stat_rejected_unreliable,
            "rejected_no_match": self._stat_rejected_no_match,
            "matched": self._stat_matched,
            "suppressed_cooldown": self._stat_suppressed_cooldown,
            "suppressed_echo": self._stat_suppressed_echo,
            "suppressed_silence": self._stat_suppressed_silence,
            "suppressed_no_speech": self._stat_suppressed_no_speech,
            "suppressed_room_noise": self._stat_suppressed_room_noise,
            "suppressed_no_followup": self._stat_suppressed_no_followup,
        }

    async def _is_prompt_echo(
        self,
        match: Any,
        window_text: str,
        pcm_bytes: bytes,
        *,
        window_rms: float,
        speech: Any = None,
    ) -> tuple[bool, str]:
        """True when a matched candidate is the bias prompt ECHOING, not speech.

        Ghost-activation forensic (live log 2026-07-02, five activations in
        ~30 min with media audio in the room): the wake Whisper is primed with
        ``initial_prompt="<phrase>"`` so the weak model resolves ambiguous
        noise/breath windows to EXACTLY the primed text — transcript
        ``'Hey Fable'`` at rms 0.0037, verbatim, no surrounding words. The
        strict matcher cannot help: the text IS the full phrase. Removing the
        bias is no fix either (recall collapses 100 % -> 62.5 %, measured).

        The tell-tale is the ECHO SIGNATURE (the transcript consists of the
        phrase and NOTHING else) — genuine speech usually carries context.
        Such candidates get ONE unbiased second pass over the SAME window: an
        unprimed ear hears *something* wherever real speech exists (even a
        mis-hearing), but hears nothing — or a known hallucination
        boilerplate — on the noise the primed model echoed over. Costs one
        extra local transcribe only on exact-phrase candidates. Fail-open on
        infrastructure errors: a broken confirm must never eat a real wake.

        CRITICAL — this must NEVER require the unbiased pass to reproduce the
        wake WORD. The whole reason for the bias prompt is that the unprimed
        base model cannot transcribe a hard proper-noun wake ('Mythos' ->
        'Mütos'/'Mut', 'Fable' -> 'Farbe'); demanding it there rejects EVERY
        genuine wake (live recall-kill 2026-07-02). "Heard any real speech" is
        the only safe test here; the word-agnostic SILENCE guard is the raw
        energy gate at the match site (``_match_min_rms``), not this transcript.

        Returns ``(is_echo, what_the_confirm_did)`` — the second value exists so
        the candidate record (Phase 0) can show whether the confirm ran or was
        skipped, which is the one thing that made the loud-room misfires
        undiagnosable.
        """
        bias = getattr(self._stt, "bias_prompt", None)
        if not bias:
            return False, "unsupported"  # unprimed model -> echoes are impossible
        window_tokens = normalize_phrase_for_match(window_text)
        matched_tokens = normalize_phrase_for_match(match.group(0))
        if len(window_tokens) > len(matched_tokens):
            return False, "skipped_context"  # speech around the phrase -> no echo
        # Latency fast-path: a clearly-loud window IS real speech — but only if
        # something other than level says so. Loudness alone used to be enough
        # (`rms >= 0.02 => not an echo`), which skipped the confirm for exactly
        # the windows a loud room produces: fans and charger whine clear 0.02 on
        # their own, so the one gate that separates a spoken wake from a primed
        # echo was disabled whenever the room was noisy (the reported bug).
        # Now the fast path needs the speech-likeness gate to confirm sustained
        # speech; loud noise falls through to the unbiased pass.
        if window_rms >= _ECHO_CONFIRM_SKIP_RMS:
            if speech is not None and getattr(speech, "has_sustained_speech", False):
                return False, "skipped_loud"
            # With a real speech scorer present but reporting NO sustained
            # speech, or with no scorer at all, fall through to the unbiased
            # second pass instead of trusting the level. Skipping it here is
            # exactly what let primed prompt echoes fire in a loud room.
            log.info(
                "echo-confirm: loud window (rms=%.4f) with no sustained speech "
                "(%s) — running the unbiased pass instead of trusting the level",
                window_rms,
                getattr(speech, "as_dict", lambda: {})(),
            )
        try:
            timeout_s = self._transcribe_timeout_s
            if timeout_s > 0:
                async with asyncio.timeout(timeout_s):
                    transcript = await self._stt.transcribe_pcm(
                        pcm_bytes,
                        language=self._language,
                        ignore_initial_prompt=True,
                    )
            else:
                transcript = await self._stt.transcribe_pcm(
                    pcm_bytes,
                    language=self._language,
                    ignore_initial_prompt=True,
                )
        except TypeError:
            return False, "unsupported"  # no unbiased pass -> legacy behaviour
        except Exception as exc:  # noqa: BLE001 — fail-open, never eat a wake
            log.warning(
                "echo-confirm: unbiased pass failed (%s) — accepting the wake",
                exc,
            )
            return False, "ran"
        # ``raw_text`` first: providers now clean their transcript, and wake
        # verification must judge what the recognizer EMITTED, not an edited
        # version of it. A cleaned string would also break the pairing with the
        # word-agnostic audio checks (energy at the match site, candidate
        # shape), which are measured against the raw decode (AP-27).
        unbiased = (
            getattr(transcript, "raw_text", "") or transcript.text or ""
        ).strip()
        if unbiased and STT_HALLUCINATION_RE.search(unbiased) is None:
            log.info(
                "echo-confirm: unprimed ear heard %r — genuine wake", unbiased[:60]
            )
            return False, "ran"
        log.info(
            "echo-confirm: SUPPRESSED prompt echo — biased transcript was "
            "exactly the phrase but the unprimed ear heard %r",
            unbiased[:60],
        )
        return True, "ran"

    def set_strict_mode(
        self, enabled: bool, *, followup_s: float | None = None
    ) -> None:
        """Live-apply the opt-in Strict mode (safe from another thread).

        Only flips what happens AFTER a match, so the armed detector and the
        open microphone are left alone — no audio is dropped by a settings
        switch. A window already waiting for its follow-up keeps its deadline.
        """
        self._strict_mode = bool(enabled)
        if followup_s is not None:
            self._strict_followup_s = min(10.0, max(1.0, float(followup_s)))

    async def _play_followup_cue(self) -> None:
        """Signal that Strict mode is waiting for the spoken follow-up.

        Awaited once per confirmation window. Never raises: a failed earcon
        (no output device, muted UI, a headless host) must not cost the wake —
        the window still runs, the person just hears nothing.
        """
        callback = self._on_followup_needed
        if callback is None:
            return
        try:
            result = callback()
            if asyncio.iscoroutine(result):
                await result
        except Exception as exc:  # noqa: BLE001 — the cue is never load-bearing
            log.debug("rolling-whisper: follow-up cue failed: %s", exc)

    async def detect(
        self, chunks: AsyncIterator[AudioChunk]
    ) -> AsyncIterator[str]:
        """Consumes audio chunks, yields the matched keyword on a hit.

        The chunk consumer and the (slow, blocking) Whisper transcription run as
        TWO concurrent tasks. The consumer keeps the rolling ring-buffer pinned
        to the freshest ``window_s`` of audio; a separate poll loop snapshots the
        current window every ``poll_interval_s`` and transcribes THAT.

        Why two tasks (forensic 2026-06-22): the old single loop did
        ``await transcribe_pcm`` *inside* the consume loop, so while a CPU "base"
        transcription ran for ~0.5-1 s no new chunks were pulled. They backed up
        in the upstream fanout queue (observed ``wsp_q=100``) and every following
        transcription ran on ~3 s-stale audio — the "huge lag". With
        the consumer decoupled, the buffer is always live and the transcription
        sees the newest window, never a backlog.
        """
        # Ring-Buffer: float32 samples im [-1, 1] Bereich. Held in a 1-element
        # list so the consumer closure mutates it in place without ``nonlocal``.
        buffer: deque[np.ndarray] = deque()
        buf_len = [0]
        # Monotonic sample counter across the whole session. Strict mode uses it
        # to slice the portion of the rolling window recorded AFTER the phrase
        # (see _STRICT_MIN_FRESH_S).
        total_samples = [0]
        # Monotonic audio revision shared with the poll task. A stalled source
        # leaves the rolling window unchanged; re-transcribing that identical
        # PCM every poll only burns inference/API capacity and can delay the
        # authoritative utterance request that follows a real wake.
        buffer_revision = [0]
        stopped = asyncio.Event()

        async def _consume() -> None:
            """Drain audio into the rolling window — fast, never blocks on STT."""
            try:
                async for chunk in chunks:
                    samples = pcm_bytes_to_np(chunk.pcm)
                    buffer.append(samples)
                    buf_len[0] += len(samples)
                    total_samples[0] += len(samples)
                    buffer_revision[0] += 1

                    # Update heartbeat statistics (live RMS per chunk)
                    self._chunks_seen += 1
                    self._total_bytes += len(chunk.pcm)
                    chunk_rms = float(np.sqrt(np.mean(samples * samples) + 1e-12))
                    if chunk_rms > self._max_rms:
                        self._max_rms = chunk_rms

                    # Emit the heartbeat regularly — even when Whisper matched nothing
                    now_hb = time.time()
                    if now_hb - self._last_heartbeat_t >= self._heartbeat_interval_s:
                        dbfs = 20.0 * np.log10(max(self._max_rms, 1e-12))
                        log.info(
                            "💓 wake-heartbeat: chunks=%d bytes=%dKB "
                            "max-rms=%.4f (%.1f dBFS) last-transcript=%r | "
                            "windows=%d gated[rms=%d peak=%d] transcribed=%d "
                            "rejected[unreliable=%d no_match=%d] matched=%d "
                            "(conf_floor=%.2f peak_gate=%.3f noise_floor=%.4f)",
                            self._chunks_seen,
                            self._total_bytes // 1024,
                            self._max_rms,
                            dbfs,
                            self._last_transcript[:80],
                            self._stat_windows_polled,
                            self._stat_gated_rms,
                            self._stat_gated_peak,
                            self._stat_transcribed,
                            self._stat_rejected_unreliable,
                            self._stat_rejected_no_match,
                            self._stat_matched,
                            self._min_wake_confidence,
                            self._effective_min_peak(),
                            self._noise_floor.floor,
                        )
                        self._chunks_seen = 0
                        self._total_bytes = 0
                        self._max_rms = 0.0
                        self._last_heartbeat_t = now_hb

                    # Discard older samples when the buffer gets too long
                    while buf_len[0] > self._window_samples:
                        oldest = buffer[0]
                        overflow = buf_len[0] - self._window_samples
                        if len(oldest) <= overflow:
                            buffer.popleft()
                            buf_len[0] -= len(oldest)
                        else:
                            buffer[0] = oldest[overflow:]
                            buf_len[0] -= overflow
            finally:
                stopped.set()

        consumer = asyncio.create_task(_consume(), name="rolling-whisper-consume")
        last_trigger_t = 0.0
        # Self-heal counter: consecutive transcribe failures with no success.
        # Reset on any successful transcription. Only failures of DISTINCT
        # calls count — a TranscribeBusy right after an abandoned timeout is
        # the SAME in-flight call still running, tracked separately via
        # ``busy_since`` (see the busy handler below and _BUSY_HANG_RECOVER_S).
        consecutive_fail = 0
        # Start of the current continuous TranscribeBusy streak (None = the
        # last poll was not busy). A streak longer than
        # ``self._busy_hang_recover_s`` is a TRUE hang -> rebuild.
        busy_since: float | None = None
        # Cross-snapshot join state: final token of the previous RELIABLE
        # transcript + when it was seen (see the join at the match site).
        prev_tail = ""
        prev_tail_t = 0.0
        # Strict mode (Phase 4, opt-in) confirmation state: the candidate whose
        # gates all passed (not yet a decision), the sample counter at that
        # moment, and the deadline the person must speak by.
        strict_pending: WakeCandidate | None = None
        strict_start_samples = 0
        strict_deadline = 0.0

        # Boot serialisation state — see the warm gate inside the poll loop.
        warm_wait_t0 = time.time()
        warm_wait_logged = False
        fallback_warmed = False
        last_polled_revision = -1
        # Set when recover() dropped the model MID-SESSION: the warm gate then
        # re-warms immediately (this loop owns it — the boot deferred loader
        # only runs once) instead of lazily rebuilding INSIDE the next poll's
        # transcribe timeout, which under load re-wedged and cascaded (live
        # log 2026-07-02 08:21-08:26).
        rewarm_owed = False

        def _recover_wedged(reason: str) -> None:
            nonlocal busy_since, consecutive_fail, rewarm_owed
            # GPU-upgrade backstop: the background hot-swap attaches the proven
            # base/cpu provider to the turbo instance (``_wake_gpu_fallback``).
            # A wedge on THAT model means the one-off GPU inference probe was
            # wrong for this host, so rebuilding the same CUDA model would just
            # wedge again (the AP-25 deaf cycle). Swap straight back to the
            # still-warm base model and persist the bad verdict so every later
            # build (and restart) stays on CPU until the ctranslate2 runtime
            # changes. No re-warm owed — the fallback kept its loaded model.
            fallback = getattr(self._stt, "_wake_gpu_fallback", None)
            if fallback is not None:
                log.error(
                    "rolling-whisper: %s on the GPU wake model — swapping back "
                    "to the base/cpu fallback and marking the GPU probe bad "
                    "(self-heal, no restart).",
                    reason,
                )
                try:
                    from dodaios.plugins.stt import mark_wake_gpu_bad

                    mark_wake_gpu_bad()
                except Exception as exc:  # noqa: BLE001 — heal must never crash
                    log.warning(
                        "rolling-whisper: could not persist the bad GPU "
                        "verdict: %s", exc,
                    )
                self._stt = fallback
                busy_since = None
                consecutive_fail = 0
                return
            recover = getattr(self._stt, "recover", None)
            if callable(recover):
                log.error(
                    "rolling-whisper: %s — rebuilding the wedged wake model "
                    "(self-heal, no restart).",
                    reason,
                )
                try:
                    recover()
                except Exception as exc:  # noqa: BLE001 — heal must never crash
                    log.warning("rolling-whisper: model recover() failed: %s", exc)
                rewarm_owed = True
            busy_since = None
            consecutive_fail = 0

        def _note_transcribe_fail() -> int:
            nonlocal consecutive_fail
            consecutive_fail += 1
            failed = consecutive_fail
            if consecutive_fail >= _WEDGE_RECOVER_AFTER_FAILS:
                _recover_wedged(
                    f"{consecutive_fail} consecutive transcribe failures"
                )
            return failed

        try:
            while not stopped.is_set():
                # Wall-clock poll cadence — independent of the chunk arrival rate
                # and, crucially, of how long the previous transcription took.
                await asyncio.sleep(self._poll_interval_s)

                # --- Boot serialisation: poll only a WARM model -----------
                # The pipeline's deferred loader owns the one-off model
                # warm-up. Poking ``transcribe_pcm`` while that load is in
                # flight used to cascade (8 s timeout -> TranscribeBusy ->
                # recover() threw the half-loaded model away -> reload under
                # the boot storm; 114.7 s instead of ~4 s, TTU forensic
                # 2026-07-02). Skip the transcribe phase (and the self-heal
                # fail counting) until ``is_warm``; if nobody warms the model
                # within the fallback window (unusual wiring), warm it from
                # HERE once — exactly one loader either way. Providers
                # without the flag (fakes, cloud STT) count as warm. The
                # audio consumer keeps the rolling buffer live throughout.
                if not getattr(self._stt, "is_warm", True):
                    if rewarm_owed:
                        # Mid-session self-heal: recover() just dropped the
                        # model. Rebuild + prime it HERE, off the transcribe
                        # timeout, so the next poll meets a hot model instead
                        # of a cold load racing an 8 s deadline (the cascade).
                        rewarm_owed = False
                        warm = getattr(self._stt, "warm_up", None)
                        if callable(warm):
                            t_rewarm = time.time()
                            log.info(
                                "rolling-whisper: re-warming the rebuilt wake "
                                "model off the poll path (mid-session self-heal)."
                            )
                            try:
                                await asyncio.to_thread(warm)
                                log.info(
                                    "rolling-whisper: rebuilt wake model warm "
                                    "in %.1f s — polling resumes.",
                                    time.time() - t_rewarm,
                                )
                            except Exception as exc:  # noqa: BLE001
                                log.warning(
                                    "rolling-whisper: re-warm failed (%s) — "
                                    "lazy load on the next poll.",
                                    exc,
                                )
                    elif (
                        not fallback_warmed
                        and time.time() - warm_wait_t0 > self._warm_wait_fallback_s
                    ):
                        fallback_warmed = True
                        log.info(
                            "rolling-whisper: wake model still cold after %.0f s "
                            "— warming it from the poll loop (fallback owner).",
                            self._warm_wait_fallback_s,
                        )
                        warm = getattr(self._stt, "warm_up", None)
                        if callable(warm):
                            try:
                                await asyncio.to_thread(warm)
                            except Exception as exc:  # noqa: BLE001 — lazy load still works
                                log.warning(
                                    "rolling-whisper: fallback warm-up failed: %s",
                                    exc,
                                )
                    else:
                        if not warm_wait_logged:
                            warm_wait_logged = True
                            log.info(
                                "rolling-whisper: waiting for the wake model "
                                "warm-up before polling (buffer keeps filling)."
                            )
                        continue
                if warm_wait_logged:
                    warm_wait_logged = False
                    log.info(
                        "rolling-whisper: wake model warm — polling starts "
                        "(waited %.1f s).",
                        time.time() - warm_wait_t0,
                    )

                now = time.time()
                # Cooldown after the last trigger
                if now - last_trigger_t < self._cooldown_s:
                    self._stat_suppressed_cooldown += 1
                    continue
                # No audio arrived since the previous evaluation. Reusing the
                # exact same window cannot reveal a wake that was not there on
                # the last pass, so avoid a redundant STT request.
                revision = buffer_revision[0]
                if revision == last_polled_revision:
                    continue
                # Not enough audio in the buffer yet
                if buf_len[0] < self._sample_rate:  # At least 1 s.
                    continue

                # Snapshot the freshest window. ``list(buffer)`` + concat run
                # synchronously (no await), so the consumer cannot interleave a
                # mutation mid-snapshot in this single-threaded loop.
                if not buffer:
                    continue
                audio_np = np.concatenate(list(buffer))
                if len(audio_np) < self._sample_rate:
                    continue
                last_polled_revision = revision
                # A full window reached the audio gates — this is one wake
                # evaluation attempt (the denominator for the gate counters).
                self._stat_windows_polled += 1

                # Volume check (RMS) — no Whisper call during silence. Every
                # polled window first feeds the session noise-floor estimate
                # (quiet windows only — see SessionNoiseFloor), which scales
                # the energy gates down on a quiet mic, lower-only.
                rms = float(np.sqrt(np.mean(audio_np * audio_np) + 1e-12))
                # The room level BEFORE this window can bias it (see AmbientNoise).
                ambient_before = self._ambient.ambient
                self._ambient.update(rms)
                self._noise_floor.update(rms)

                # Strict mode (Phase 4, opt-in) confirmation window. A match
                # that passed every gate is still only a candidate here: the
                # person heard the cue and the session opens only once audio
                # recorded AFTER the phrase contains speech. A silent window
                # means the room said the phrase (a TV, a video call) and the
                # person did not.
                #
                # Judged on speech-likeness alone, never on transcript content:
                # the follow-up IS the person's real request, which by design
                # does not contain the wake phrase (AP-27). Runs before the
                # energy gates because the follow-up may arrive at whatever
                # volume the person speaks at.
                if strict_pending is not None:
                    fresh = len(audio_np) - max(
                        0, total_samples[0] - strict_start_samples
                    )
                    if fresh >= int(self._sample_rate * _STRICT_MIN_FRESH_S):
                        follow_speech = None
                        if self._speech is not None:
                            try:
                                follow_speech = self._speech.measure(audio_np[-fresh:])
                            except Exception as exc:  # noqa: BLE001 — never brick
                                log.debug(
                                    "rolling-whisper: follow-up speech-likeness "
                                    "failed: %s",
                                    exc,
                                )
                                follow_speech = None
                        sustained = getattr(
                            follow_speech, "has_sustained_speech", None
                        )
                        if sustained is not False:
                            # Heard a spoken follow-up — or the scorer has no
                            # verdict, which fails OPEN (same rule as every
                            # other VAD gate): strict mode may never cost a
                            # wake it cannot judge.
                            candidate = strict_pending
                            strict_pending = None
                            last_trigger_t = now
                            self._stat_matched += 1
                            candidate.decision = DECISION_FIRED
                            candidate.reason = (
                                "strict mode: spoken follow-up heard"
                                if sustained
                                else "strict mode: no speech verdict — accepted"
                            )
                            self._record_candidate(candidate)
                            log.info(
                                "rolling-whisper: WAKE matched %r — strict-mode "
                                "follow-up confirmed (%.2f s after the phrase)",
                                candidate.match,
                                now - (strict_deadline - self._strict_followup_s),
                            )
                            yield candidate.match
                            continue
                    if now >= strict_deadline:
                        candidate = strict_pending
                        strict_pending = None
                        # A media loop that repeats the phrase must not re-cue
                        # every few seconds: the rejection enters the normal
                        # wake cooldown, exactly like a fired wake does.
                        last_trigger_t = now
                        self._stat_suppressed_no_followup += 1
                        candidate.decision = DECISION_SUPPRESSED_NO_FOLLOWUP
                        candidate.reason = (
                            "strict mode: no spoken follow-up within "
                            f"{self._strict_followup_s:.0f} s"
                        )
                        self._record_candidate(candidate)
                        log.info(
                            "rolling-whisper: SUPPRESSED match %r — strict mode "
                            "heard no follow-up within %.1f s (the room said "
                            "the phrase, the person did not)",
                            candidate.match,
                            self._strict_followup_s,
                        )
                        continue
                    continue

                if rms < self._effective_min_rms():
                    self._stat_gated_rms += 1
                    continue

                # Peak gate: don't bother Whisper at all on pure noise
                peak = float(np.max(np.abs(audio_np)))
                effective_min_peak = self._effective_min_peak()
                if peak < effective_min_peak:
                    # No Whisper call — too quiet for speech. Log the measured
                    # peak so "wake stopped working" on a quiet mic is visible as
                    # "your audio peaks below the gate", not silent nothing.
                    self._stat_gated_peak += 1
                    log.debug(
                        "rolling-whisper: window gated (peak=%.4f < %.4f) — too quiet",
                        peak, effective_min_peak,
                    )
                    continue

                # Whisper call with peak normalization (dynamic gain)
                try:
                    if peak > 1e-6:
                        # Compute the gain needed to reach the target peak, but cap it
                        gain = min(self._target_peak / peak, self._max_gain_factor)
                    else:
                        gain = 1.0
                    boosted = audio_np * gain
                    applied_db = 20.0 * np.log10(max(gain, 1e-12))
                    pcm_bytes = (
                        np.clip(boosted, -1.0, 1.0) * 32767.0
                    ).astype(np.int16).tobytes()
                    log.debug("whisper-gain applied=%.1f dB (peak-in=%.3f)", applied_db, peak)
                    # Bounded transcription: a hung local-Whisper call must not
                    # freeze the poll loop forever (the 12-min silent-wedge
                    # forensic). On timeout we abandon THIS call and re-poll fresh
                    # audio so the wake self-heals instead of dying. timeout<=0
                    # disables the cap. We use ``asyncio.timeout`` (3.11+), NOT
                    # ``asyncio.wait_for``: wait_for SWALLOWS an external
                    # cancellation when the inner coroutine completes in the same
                    # tick (a fast/instant STT), which would make detect() ignore
                    # its own ``aclose``/cancel and loop forever on shutdown.
                    # ``asyncio.timeout`` raises TimeoutError only on ITS deadline
                    # and lets an external CancelledError propagate untouched.
                    if self._transcribe_timeout_s > 0:
                        async with asyncio.timeout(self._transcribe_timeout_s):
                            transcript = await self._stt.transcribe_pcm(
                                pcm_bytes, language=self._language
                            )
                    else:
                        transcript = await self._stt.transcribe_pcm(
                            pcm_bytes, language=self._language
                        )
                    self._stat_transcribed += 1
                    consecutive_fail = 0  # a success clears the wedge streak
                    busy_since = None
                except TimeoutError:
                    # A call STARTED (the lock was free), overran the cap and
                    # was abandoned — its worker thread keeps running. Any
                    # previous busy streak ended when this call took the lock.
                    busy_since = None
                    log.warning(
                        "Rolling-Whisper transcription aborted after %.1fs "
                        "(hung STT, %d in a row) — re-polling, wake stays alive",
                        self._transcribe_timeout_s,
                        _note_transcribe_fail(),
                    )
                    continue
                except TranscribeBusy:
                    # The SAME in-flight call (usually one an earlier timeout
                    # abandoned) still holds the model — NOT a new failure.
                    # Counting it toward the wedge threshold let ONE
                    # slow-but-alive transcription (>8 s under CPU load) tear
                    # down a healthy model; the lazy cold rebuild inside the
                    # next poll's timeout then re-wedged — the deaf cascade in
                    # the 2026-07-02 live log. Skip the poll. Only a busy
                    # streak longer than ``busy_hang_recover_s`` is a TRUE
                    # hang (BUG-036, un-cancellable native call) -> rebuild.
                    now_busy = time.time()
                    if busy_since is None:
                        busy_since = now_busy
                        log.info(
                            "rolling-whisper: transcription still in flight — "
                            "skipping this poll (not counted as a failure)."
                        )
                    elif now_busy - busy_since >= self._busy_hang_recover_s:
                        _recover_wedged(
                            "in-flight transcription stuck for "
                            f">{self._busy_hang_recover_s:.0f} s (true hang)"
                        )
                    continue
                except Exception as exc:  # noqa: BLE001
                    busy_since = None
                    log.warning(
                        "Rolling-Whisper transcription failed (%d in a row): %s",
                        _note_transcribe_fail(), exc,
                    )
                    continue

                # See the note at the echo-confirm pass: wake reads the
                # recognizer's own output, never the cleaned one.
                text = (
                    getattr(transcript, "raw_text", "") or transcript.text or ""
                ).strip()
                self._last_transcript = text

                # Watchdog: save the WAV so the user/I can review the recording
                if self._save_debug_wavs:
                    try:
                        pcm_bytes_for_wav = (
                            np.clip(audio_np, -1.0, 1.0) * 32767.0
                        ).astype(np.int16).tobytes()
                        ts = time.strftime("%H%M%S")
                        safe_text = re.sub(r"[^\w\-]+", "_", text[:40]) or "empty"
                        wav_path = DEBUG_DIR / f"wake_{ts}_rms{rms:.3f}_{safe_text}.wav"
                        _save_wav(pcm_bytes_for_wav, self._sample_rate, wav_path)
                    except Exception as exc:  # noqa: BLE001
                        log.warning("WAV save failed: %s", exc)

                if not text:
                    self._stat_empty += 1
                    log.info("rolling-whisper: rms=%.4f text=<empty>", rms)
                    continue

                if not _reliable_wake_transcript(
                    transcript,
                    min_confidence=self._min_wake_confidence,
                    max_no_speech_prob=self._max_no_speech_prob,
                ):
                    self._stat_rejected_unreliable += 1
                    log.info(
                        "rolling-whisper: rejected unreliable wake transcript "
                        "rms=%.4f confidence=%.3f (floor %.2f) no_speech=%r text=%r",
                        rms,
                        float(getattr(transcript, "confidence", 0.0) or 0.0),
                        self._min_wake_confidence,
                        _segment_no_speech_probs(transcript),
                        text,
                    )
                    continue

                log.info("rolling-whisper: rms=%.4f text=%r", rms, text)
                # Cross-snapshot prefix join: a short spoken phrase can still
                # straddle two windows (one snapshot ends with "Hey", the next
                # starts with the name). The strict full-phrase matcher
                # (2026-07-02, fire-only-on-the-phrase mandate) needs prefix +
                # core ADJACENT, so prepend the FINAL token of the previous
                # reliable transcript when it is fresh (within one window
                # span). A stale tail must never join — an old "hey" plus a
                # bare name minutes later is exactly the false fire the strict
                # matcher exists to prevent.
                joined = text
                if (
                    prev_tail
                    and now - prev_tail_t <= self._window_samples / self._sample_rate
                ):
                    joined = f"{prev_tail} {text}"
                prev_tail = text.rsplit(None, 1)[-1] if text else ""
                prev_tail_t = now
                m = self._pattern.search(joined)
                if m:
                    candidate = WakeCandidate(
                        engine="stt_match",
                        phrase=self._phrase,
                        transcript=joined,
                        match=m.group(0),
                        rms=rms,
                        peak=peak,
                        noise_floor=self._noise_floor.floor,
                        match_gate=self._effective_match_min_rms(),
                        ambient=ambient_before,
                        snr=self._ambient.snr(rms),
                        confidence=float(getattr(transcript, "confidence", 0.0) or 0.0),
                        no_speech_probs=_segment_no_speech_probs(transcript),
                    )
                    # Silence gate (BEFORE the bias-echo confirm, zero STT cost):
                    # a match on a near-silent window is a bias-prompt
                    # hallucination, not a spoken wake — the "fires out of
                    # complete silence" bug. A genuine wake carries a speech
                    # burst that clears this floor; a hallucination sits at the
                    # noise floor. This is the layer that catches the ghosts the
                    # exact-phrase echo confirm misses: a hallucination with
                    # extra invented words (which skips the confirm) or one the
                    # confirm accepts because its second pass errored.
                    match_gate = candidate.match_gate
                    if match_gate > 0.0 and rms < match_gate:
                        self._stat_suppressed_silence += 1
                        candidate.decision = DECISION_SUPPRESSED_SILENCE
                        candidate.reason = (
                            f"window rms {rms:.4f} below the silence gate "
                            f"{match_gate:.4f}"
                        )
                        log.info(
                            "rolling-whisper: SUPPRESSED near-silent match %r in "
                            "%r (rms=%.4f < %.4f) — bias-prompt hallucination on "
                            "silence, not a spoken wake",
                            m.group(0), joined, rms, match_gate,
                        )
                        self._record_candidate(candidate)
                        continue
                    # Speech-likeness (Phase 2), scored on the RAW window — never
                    # the peak-normalised one, whose whole job is to lift quiet
                    # audio toward speech level. One pass serves both the
                    # loud-room gate below and the echo confirm's latency fast
                    # path. Fail-open: no scorer, no measurement, or no verdict
                    # means every gate that needs it passes.
                    speech = None
                    try:
                        if self._speech is not None:
                            speech = self._speech.measure(audio_np)
                    except Exception as exc:  # noqa: BLE001 — never brick the wake
                        log.debug("rolling-whisper: speech-likeness failed: %s", exc)
                        speech = None
                    if speech is not None:
                        candidate.speech_ms = int(getattr(speech, "speech_ms", -1))
                        candidate.speech_coverage = float(
                            getattr(speech, "coverage", -1.0)
                        )
                    # Loud-room gate (Phase 3): in a room that is loud on its
                    # own, a matched window carrying no more energy than the
                    # room is the room talking, not a wake. Only ever armed when
                    # the ambient is genuinely loud, so a quiet mic keeps the
                    # full quiet-wake band (see _LOUD_ROOM_AMBIENT).
                    if self._ambient.is_room_noise(rms, ambient_before):
                        self._stat_suppressed_room_noise += 1
                        candidate.decision = DECISION_SUPPRESSED_ROOM_NOISE
                        candidate.reason = (
                            f"window rms {rms:.4f} is at the loud room level "
                            f"{ambient_before:.4f} (needs "
                            f"{_LOUD_ROOM_SNR_MIN:.2f}x)"
                        )
                        log.info(
                            "rolling-whisper: SUPPRESSED match %r in %r — window "
                            "rms %.4f is not above the loud room level %.4f",
                            m.group(0), joined, rms, ambient_before,
                        )
                        self._record_candidate(candidate)
                        continue
                    # Speech-likeness gate (Phase 2), LOUD ROOMS ONLY: a fan,
                    # charger or hum window carries energy but no sustained
                    # speech, which is exactly how the reported false fires get
                    # through.
                    #
                    # Scoping this to a loud room is deliberate and narrower than
                    # the plan's "before trusting a match": in a quiet room the
                    # silence gate and the echo confirm already separate speech
                    # from hallucination, and demanding Silero speech there would
                    # add a way for a quiet genuine wake to die — the repeated
                    # "only wakes when I shout" regression this codebase keeps
                    # fighting (see _MATCH_MIN_SPEECH_RMS). A loud room cannot
                    # hide that trade-off: it IS the reported condition, and a
                    # window that Whisper heard the phrase in almost always
                    # carries 250 ms of real speech if a person said it.
                    # Suppressions above 0.012 ambient are therefore accepted as
                    # the price of killing the fan/charger fires.
                    sustained = getattr(speech, "has_sustained_speech", None)
                    if (
                        sustained is False
                        and ambient_before >= _LOUD_ROOM_AMBIENT
                    ):
                        self._stat_suppressed_no_speech += 1
                        candidate.decision = DECISION_SUPPRESSED_NO_SPEECH
                        candidate.reason = (
                            f"only {candidate.speech_ms} ms of speech-like audio "
                            f"in the window (coverage "
                            f"{candidate.speech_coverage:.2f})"
                        )
                        log.info(
                            "rolling-whisper: SUPPRESSED match %r in %r — no "
                            "sustained speech in the window (%d ms, coverage "
                            "%.2f, rms=%.4f)",
                            m.group(0), joined, candidate.speech_ms,
                            candidate.speech_coverage, rms,
                        )
                        self._record_candidate(candidate)
                        continue
                    # Does the window contain the phrase and nothing else? The
                    # window's own transcript, not a join with a previous
                    # window's tail — the same text the echo gate judges below.
                    phrase_only = len(
                        normalize_phrase_for_match(text)
                    ) == len(normalize_phrase_for_match(m.group(0)))
                    # Bias-echo gate: a candidate whose transcript is EXACTLY
                    # the primed phrase may be the initial_prompt echoing on
                    # noise (ghost activations, live 2026-07-02). One unbiased
                    # second pass over the same window separates the two.
                    is_echo, echo_state = await self._is_prompt_echo(
                        m, text, pcm_bytes, window_rms=rms, speech=speech
                    )
                    candidate.echo_confirm = echo_state
                    if is_echo:
                        self._stat_suppressed_echo += 1
                        candidate.decision = DECISION_SUPPRESSED_ECHO
                        candidate.reason = (
                            "biased transcript was exactly the phrase and the "
                            "unprimed ear heard nothing"
                        )
                        self._record_candidate(candidate)
                        continue
                    # Two-signal confirmation (Phase 4). An EXACT-phrase-only
                    # candidate bypasses context entirely, and on a biased
                    # decoder that is the shape of both a genuine bare wake and
                    # a prompt echo that the unbiased pass happened to answer
                    # with a random word. The unbiased pass is one independent
                    # signal; the speech-likeness verdict is the second. Demand
                    # both before firing this shape. Only for a biased decoder
                    # (no prompt, no echo) and only when the scorer HAS a
                    # verdict — a missing engine still fails open, so this can
                    # never brick the wake word. In a loud room the no-speech
                    # case was already suppressed above, so this closes the
                    # quiet-room version of the same ghost.
                    if (
                        phrase_only
                        and getattr(self._stt, "bias_prompt", None)
                        and speech is not None
                        and getattr(speech, "has_sustained_speech", None) is False
                    ):
                        self._stat_suppressed_no_speech += 1
                        candidate.decision = DECISION_SUPPRESSED_NO_SPEECH
                        candidate.reason = (
                            "exact-phrase-only match without a second speech "
                            f"signal ({candidate.speech_ms} ms of speech-like "
                            f"audio, coverage {candidate.speech_coverage:.2f})"
                        )
                        log.info(
                            "rolling-whisper: SUPPRESSED exact-phrase-only match "
                            "%r — the unprimed ear heard speech but the window "
                            "carries none (%d ms, coverage %.2f, rms=%.4f)",
                            m.group(0), candidate.speech_ms,
                            candidate.speech_coverage, rms,
                        )
                        self._record_candidate(candidate)
                        continue
                    # Strict mode (Phase 4, opt-in): the gates are all green,
                    # but the session opens only after the person speaks. The
                    # cue tells them so; the confirmation window itself is
                    # handled at the top of the loop. Without a speech scorer
                    # there is nothing to judge with, so the mode fails open
                    # and this wake fires exactly like a normal one.
                    if self._strict_mode and self._speech is not None:
                        strict_pending = candidate
                        strict_start_samples = total_samples[0]
                        strict_deadline = now + self._strict_followup_s
                        log.info(
                            "rolling-whisper: match %r passed every gate — "
                            "strict mode, waiting up to %.1f s for a spoken "
                            "follow-up",
                            m.group(0),
                            self._strict_followup_s,
                        )
                        await self._play_followup_cue()
                        continue
                    self._stat_matched += 1
                    last_trigger_t = now
                    candidate.decision = DECISION_FIRED
                    candidate.reason = "all wake gates passed"
                    self._record_candidate(candidate)
                    log.info(
                        "rolling-whisper: WAKE matched %r in %r", m.group(0), joined
                    )
                    yield m.group(0)
                else:
                    self._stat_rejected_no_match += 1
        finally:
            consumer.cancel()
            try:
                await consumer
            except (asyncio.CancelledError, Exception):  # noqa: BLE001, S110
                pass
