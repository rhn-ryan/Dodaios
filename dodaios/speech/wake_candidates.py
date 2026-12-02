"""Local record of wake candidates — diagnostics for false activations.

Phase 0 of ``docs/plans/wake-false-activation.md``. A false activation used to
leave NOTHING behind: the log line named the transcript, but not the gate state
that let it through, so every report started from "it fired while the fans were
on" and nothing else. This module keeps the last few dozen candidate windows,
with the numbers each gate looked at, so the Settings "Recent activations" list
and the maintainer can both answer "why did that fire" without a debugger.

Design constraints:

- **Diagnostics only.** Nothing here may change a wake decision, throw into the
  wake loop, or block it on disk I/O. Every entry point is fail-soft: a broken
  record is dropped, never raised.
- **No audio.** A record carries numbers and the transcript, never PCM. The
  existing ``JARVIS_WAKE_DEBUG_WAVS`` opt-in stays the only way to keep audio.
- **Bounded.** ``_MAX_RECORDS`` newest records, stored as one small JSON file
  under the app data dir, rewritten atomically.
"""
from __future__ import annotations

import json
import logging
import threading
import time
import uuid
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

log = logging.getLogger("jarvis.wake.candidates")

#: How many candidates the ring keeps. Fifty covers a noisy afternoon; the file
#: stays a few dozen KB, so it is rewritten rather than appended.
MAX_RECORDS = 50

#: Feedback values a person can give a candidate.
FEEDBACK_ME = "me"
FEEDBACK_NOT_ME = "not_me"
_FEEDBACK_VALUES = frozenset({FEEDBACK_ME, FEEDBACK_NOT_ME})

#: Decision values (kept as plain strings so the file stays readable).
DECISION_FIRED = "fired"
DECISION_SUPPRESSED_SILENCE = "suppressed_silence"
DECISION_SUPPRESSED_ECHO = "suppressed_echo"
DECISION_SUPPRESSED_NO_SPEECH = "suppressed_no_speech"
DECISION_SUPPRESSED_ROOM_NOISE = "suppressed_room_noise"
#: Phase 4's opt-in Strict mode: the phrase was heard and every gate passed,
#: but the person said nothing afterwards — the room (a TV) said it.
DECISION_SUPPRESSED_NO_FOLLOWUP = "suppressed_no_followup"


@dataclass
class WakeCandidate:
    """One matched wake window and the state every gate saw for it."""

    #: Stable id for feedback calls.
    id: str = ""
    #: Epoch seconds when the window was evaluated.
    at: float = 0.0
    engine: str = "stt_match"
    phrase: str = ""
    transcript: str = ""
    match: str = ""
    #: Window energy (raw, before peak normalisation) and its peak.
    rms: float = 0.0
    peak: float = 0.0
    #: Session noise floor and the effective silence gate at match time.
    noise_floor: float = 0.0
    match_gate: float = 0.0
    #: Rise-capable ambient estimate and the window's ratio above it.
    ambient: float = 0.0
    snr: float = 0.0
    #: Silero speech-likeness: -1 means "not measured" (engine unavailable).
    speech_ms: int = -1
    speech_coverage: float = -1.0
    confidence: float = 0.0
    no_speech_probs: list[float] = field(default_factory=list)
    #: ran | skipped_loud | skipped_context | unsupported
    echo_confirm: str = ""
    #: fired | suppressed_*
    decision: str = ""
    #: Short human-readable reason, English, for the log/Settings row.
    reason: str = ""
    #: "" until the person says "this was me" / "this was not me".
    feedback: str = ""

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, raw: dict[str, Any]) -> WakeCandidate:
        known = {f for f in cls.__dataclass_fields__}
        return cls(**{k: v for k, v in raw.items() if k in known})


class CandidateLog:
    """Bounded, persisted ring of :class:`WakeCandidate` records."""

    def __init__(self, path: Path | None = None, max_records: int = MAX_RECORDS) -> None:
        self._path = path
        self._max = max(1, int(max_records))
        self._lock = threading.Lock()
        self._records: list[WakeCandidate] = []
        self._loaded = False

    # -- reading ---------------------------------------------------------
    def recent(self, limit: int | None = None) -> list[dict[str, Any]]:
        """Newest-first snapshot for the API/UI."""
        with self._lock:
            self._load_locked()
            records = self._records if limit is None else self._records[: max(0, int(limit))]
            return [r.to_dict() for r in records]

    # -- writing ---------------------------------------------------------
    def record(self, candidate: WakeCandidate) -> WakeCandidate:
        """Store ``candidate`` and return it with ``id``/``at`` filled in."""
        if not candidate.id:
            candidate.id = uuid.uuid4().hex[:12]
        if not candidate.at:
            candidate.at = time.time()
        try:
            with self._lock:
                self._load_locked()
                self._records.insert(0, candidate)
                del self._records[self._max :]
                self._persist_locked()
        except Exception as exc:  # noqa: BLE001 — diagnostics never break the wake
            log.debug("wake-candidate record dropped: %s", exc)
        return candidate

    def set_feedback(self, candidate_id: str, verdict: str) -> bool:
        """Attach "this was me" / "this was not me" to one record."""
        value = str(verdict or "").strip().lower()
        if value not in _FEEDBACK_VALUES:
            raise ValueError(f"unknown wake-candidate feedback {verdict!r}")
        with self._lock:
            self._load_locked()
            for record in self._records:
                if record.id == candidate_id:
                    record.feedback = value
                    self._persist_locked()
                    return True
        return False

    def clear(self) -> None:
        with self._lock:
            self._records = []
            self._loaded = True
            self._persist_locked()

    # -- persistence -----------------------------------------------------
    def _load_locked(self) -> None:
        if self._loaded:
            return
        self._loaded = True
        path = self._path
        if path is None:
            return
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            # A fresh install (or a cleared data dir) has no candidate file yet —
            # the normal first-run path, not a failure worth a log line.
            return
        except Exception as exc:  # noqa: BLE001 — a corrupt file is not fatal
            log.debug("wake-candidate file unreadable (%s) — starting empty", exc)
            return
        items = raw.get("candidates") if isinstance(raw, dict) else raw
        if not isinstance(items, list):
            return
        records: list[WakeCandidate] = []
        for item in items:
            if isinstance(item, dict):
                try:
                    records.append(WakeCandidate.from_dict(item))
                except Exception:  # noqa: BLE001 — skip a malformed row
                    continue
        self._records = records[: self._max]

    def _persist_locked(self) -> None:
        path = self._path
        if path is None:
            return
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            payload = {"candidates": [r.to_dict() for r in self._records]}
            tmp = path.with_suffix(path.suffix + ".tmp")
            tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=1), encoding="utf-8")
            tmp.replace(path)
        except Exception as exc:  # noqa: BLE001 — an unwritable dir must not matter
            log.debug("wake-candidate file not written: %s", exc)


_LOG: CandidateLog | None = None
_LOG_LOCK = threading.Lock()


def candidate_log() -> CandidateLog:
    """Process-wide candidate log (persisted under the app data dir)."""
    global _LOG
    with _LOG_LOCK:
        if _LOG is None:
            try:
                from dodaios.core.paths import user_data_dir

                path: Path | None = user_data_dir() / "wake" / "candidates.json"
            except Exception:  # noqa: BLE001 — in-memory only if the dir is unknown
                path = None
            _LOG = CandidateLog(path=path)
        return _LOG


def reset_candidate_log_for_tests() -> None:
    """Drop the process-wide log (tests, and a fresh listen session)."""
    global _LOG
    with _LOG_LOCK:
        _LOG = None
