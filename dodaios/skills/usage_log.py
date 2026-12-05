"""``SkillUsageLog`` — SQLite backend for skill invocation history.

Privacy-first: only the skill name, trigger, caller, timing and success flag
are persisted. Skill bodies and rendered instructions are never stored.

Wiring (see :func:`record_invocation`): ``SkillRunner.run`` records every
skill execution with its real duration and outcome, and the brain records the
turn-inline and mission dispatch paths where no runner is involved. Reads feed
``evaluate_match`` through :meth:`SkillUsageLog.boost_map`, so a skill that has
been working recently ranks above one that has been failing.

Every write is best-effort: a locked or unreadable ledger must never break a
skill run, so nothing here raises into a caller that is executing a turn.
"""
from __future__ import annotations

import logging
import math
import sqlite3
import threading
import time
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from dodaios.core.paths import ensure_user_dirs, skill_usage_db_path

log = logging.getLogger(__name__)


@dataclass(frozen=True, slots=True)
class SkillUsageStats:
    total_calls: int
    success_calls: int
    avg_duration_ms: int
    last_used_at: int | None


class SkillUsageLog:
    def __init__(self, *, db_path: Path | None = None) -> None:
        self._db_path = db_path or skill_usage_db_path()
        self._lock = threading.Lock()
        self._conn: sqlite3.Connection | None = None
        self._ensure_schema()

    def record(
        self,
        *,
        skill_name: str,
        trigger_type: str = "model",
        caller: str = "model",
        trace_id: str | None = None,
        started_at_ms: int | None = None,
        finished_at_ms: int | None = None,
        duration_ms: int | None = None,
        success: bool = True,
        error: str | None = None,
    ) -> int:
        started = started_at_ms if started_at_ms is not None else int(time.time() * 1000)
        finished = finished_at_ms if finished_at_ms is not None else started
        dur = duration_ms if duration_ms is not None else max(0, finished - started)
        err = (error or "")[:500] if error else None
        with self._write_cursor() as cur:
            cur.execute(
                """
                INSERT INTO skill_invocations (
                    trace_id, skill_name, trigger_type, caller,
                    started_at, finished_at, duration_ms, success, error
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    trace_id,
                    skill_name,
                    trigger_type,
                    caller,
                    started,
                    finished,
                    dur,
                    1 if success else 0,
                    err,
                ),
            )
            return int(cur.lastrowid or 0)

    def count_for(self, skill_name: str, *, since_ms: int | None = None) -> int:
        if since_ms is None:
            sql = "SELECT COUNT(*) FROM skill_invocations WHERE skill_name = ?"
            params: tuple[Any, ...] = (skill_name,)
        else:
            sql = (
                "SELECT COUNT(*) FROM skill_invocations "
                "WHERE skill_name = ? AND started_at >= ?"
            )
            params = (skill_name, since_ms)
        with self._read_cursor() as cur:
            return int(cur.execute(sql, params).fetchone()[0])

    def last_used_at(self, skill_name: str) -> int | None:
        with self._read_cursor() as cur:
            row = cur.execute(
                "SELECT MAX(started_at) FROM skill_invocations WHERE skill_name = ?",
                (skill_name,),
            ).fetchone()
        return int(row[0]) if row and row[0] is not None else None

    def stats_for(self, skill_name: str, *, since_ms: int | None = None) -> SkillUsageStats:
        where = "WHERE skill_name = ?"
        params: list[Any] = [skill_name]
        if since_ms is not None:
            where += " AND started_at >= ?"
            params.append(since_ms)
        with self._read_cursor() as cur:
            total, success, avg_dur, last = cur.execute(
                "SELECT COUNT(*), "
                "       COALESCE(SUM(CASE WHEN success = 1 THEN 1 ELSE 0 END), 0), "
                "       COALESCE(CAST(AVG(duration_ms) AS INTEGER), 0), "
                "       MAX(started_at) "
                f"FROM skill_invocations {where}",
                params,
            ).fetchone()
        return SkillUsageStats(
            total_calls=int(total or 0),
            success_calls=int(success or 0),
            avg_duration_ms=int(avg_dur or 0),
            last_used_at=int(last) if last is not None else None,
        )

    def top_skills(
        self, *, since_ms: int | None = None, limit: int = 10
    ) -> list[tuple[str, int, int]]:
        where = ""
        params: list[Any] = []
        if since_ms is not None:
            where = "WHERE started_at >= ?"
            params.append(since_ms)
        sql = (
            "SELECT skill_name, COUNT(*) AS c, "
            "       COALESCE(SUM(CASE WHEN success = 1 THEN 1 ELSE 0 END), 0) AS s "
            f"FROM skill_invocations {where} GROUP BY skill_name "
            "ORDER BY c DESC, s DESC LIMIT ?"
        )
        params.append(limit)
        with self._read_cursor() as cur:
            rows = cur.execute(sql, params).fetchall()
        return [(str(r[0]), int(r[1]), int(r[2])) for r in rows]

    def delete_for(self, skill_name: str) -> int:
        with self._write_cursor() as cur:
            cur.execute("DELETE FROM skill_invocations WHERE skill_name = ?", (skill_name,))
            return int(cur.rowcount or 0)

    def boost_for(self, skill_name: str, *, since_ms: int | None = None) -> float:
        """Performance boost for ``skill_name`` derived from recent usage.

        Combines invocation count (log-scaled, capped) with the observed
        success rate. Returns ``0.0`` when there is no usage data so callers
        can apply it unconditionally.
        """
        if since_ms is None:
            since_ms = _default_window_start()
        stats = self.stats_for(skill_name, since_ms=since_ms)
        return _boost(stats.total_calls, stats.success_calls)

    def boost_map(
        self, *, since_ms: int | None = None, limit: int = 1000
    ) -> dict[str, float]:
        """Mapping of skill name -> performance boost for all recently used skills."""
        if since_ms is None:
            since_ms = _default_window_start()
        rows = self.top_skills(since_ms=since_ms, limit=max(1, min(limit, 5000)))
        out: dict[str, float] = {}
        for name, count, succ in rows:
            boost = _boost(count, succ)
            if boost > 0.0:
                out[name] = boost
        return out

    def close(self) -> None:
        if self._conn is not None:
            try:
                self._conn.close()
            except Exception:  # noqa: BLE001
                pass
            self._conn = None

    def _ensure_schema(self) -> None:
        ensure_user_dirs()
        self._db_path.parent.mkdir(parents=True, exist_ok=True)
        with self._write_cursor() as cur:
            cur.execute(
                """
                CREATE TABLE IF NOT EXISTS skill_invocations (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    trace_id TEXT,
                    skill_name TEXT NOT NULL,
                    trigger_type TEXT NOT NULL DEFAULT 'model',
                    caller TEXT NOT NULL DEFAULT 'model',
                    started_at INTEGER NOT NULL,
                    finished_at INTEGER,
                    duration_ms INTEGER,
                    success INTEGER NOT NULL DEFAULT 1,
                    error TEXT
                )
                """
            )
            cur.execute(
                "CREATE INDEX IF NOT EXISTS idx_skill_name_time "
                "ON skill_invocations(skill_name, started_at DESC)"
            )
            cur.execute(
                "CREATE INDEX IF NOT EXISTS idx_skill_time ON skill_invocations(started_at DESC)"
            )

    def _connection(self) -> sqlite3.Connection:
        if self._conn is None:
            self._conn = sqlite3.connect(
                self._db_path, isolation_level=None, check_same_thread=False, timeout=5.0
            )
            self._conn.execute("PRAGMA journal_mode=WAL")
            self._conn.execute("PRAGMA synchronous=NORMAL")
            self._conn.execute("PRAGMA foreign_keys=ON")
        return self._conn

    @contextmanager
    def _write_cursor(self) -> Iterator[sqlite3.Cursor]:
        with self._lock:
            conn = self._connection()
            cur = conn.cursor()
            try:
                yield cur
            finally:
                cur.close()

    @contextmanager
    def _read_cursor(self) -> Iterator[sqlite3.Cursor]:
        with self._lock:
            conn = self._connection()
            cur = conn.cursor()
            try:
                yield cur
            finally:
                cur.close()


#: Rolling window the boost is computed over. A week is long enough that one
#: quiet day does not demote a workhorse skill, short enough that a skill the
#: user abandoned in June stops outranking everything in December.
BOOST_WINDOW_DAYS: int = 7

#: Hard ceilings of the two boost components, and of the sum. Deliberately
#: small relative to the corpus-derived match thresholds, because usage is a
#: ranking signal — never an entitlement to capture a turn.
BOOST_COUNT_CAP: float = 0.20
BOOST_SUCCESS_WEIGHT: float = 0.15
BOOST_MAX: float = 0.35


def _default_window_start() -> int:
    return int(time.time() * 1000) - BOOST_WINDOW_DAYS * 24 * 60 * 60 * 1000


def _boost(total_calls: int, success_calls: int) -> float:
    """Boost for one skill from its windowed counters (``0.0`` when unused).

    The frequency component is scaled by the success rate on purpose: raw call
    count alone would reward a skill for being attempted, so a skill that is
    invoked constantly and fails every time would climb the ranking — the
    exact opposite of what a usage ledger is for. With the scale, "often and
    working" wins, "often and broken" earns nothing.
    """
    if total_calls <= 0:
        return 0.0
    success_rate = success_calls / total_calls
    count_boost = min(BOOST_COUNT_CAP, math.log1p(total_calls) * 0.06) * success_rate
    success_boost = BOOST_SUCCESS_WEIGHT * (success_rate - 0.5)
    return max(0.0, min(BOOST_MAX, count_boost + success_boost))


_instance: SkillUsageLog | None = None


def get_skill_usage_log() -> SkillUsageLog:
    global _instance
    if _instance is None:
        _instance = SkillUsageLog()
    return _instance


def set_skill_usage_log(ledger: SkillUsageLog | None) -> None:
    """Swap the process-wide ledger.

    For tests (keep the developer's real file untouched) and for a caller that
    already opened a ledger at an explicit path. ``None`` restores lazy
    creation from :func:`dodaios.core.paths.skill_usage_db_path`.
    """
    global _instance, _boost_cache_at
    _instance = ledger
    _boost_cache.clear()
    _boost_cache_at = 0


def record_invocation(
    skill_name: str,
    *,
    trigger_type: str = "model",
    caller: str = "model",
    trace_id: str | None = None,
    started_at_ms: int | None = None,
    duration_ms: int | None = None,
    success: bool = True,
    error: str | None = None,
) -> None:
    """Record one invocation, swallowing every failure.

    This is the entry point for the execution paths (runner, brain turn
    injection, mission dispatch). Observability is never worth a broken skill
    run, so a missing table, a locked database or a broken import degrades to a
    debug log line and nothing else.
    """
    if not skill_name:
        return
    try:
        finished = int(time.time() * 1000)
        started = started_at_ms if started_at_ms is not None else finished
        get_skill_usage_log().record(
            skill_name=skill_name,
            trigger_type=trigger_type,
            caller=caller,
            trace_id=trace_id,
            started_at_ms=started,
            finished_at_ms=finished,
            duration_ms=duration_ms,
            success=success,
            error=error,
        )
    except Exception:  # noqa: BLE001 — observability must never break a skill run
        log.debug("skill usage not recorded for %s", skill_name, exc_info=True)


#: The matcher asks for the boost map once per turn, and the answer only
#: changes when a skill runs. A short memo keeps that a memory read on the
#: common path instead of a SQLite query on every utterance.
BOOST_CACHE_TTL_MS: int = 30_000

_boost_cache: dict[str, float] = {}
_boost_cache_at: int = 0


def usage_boost_map(*, limit: int = 1000) -> Mapping[str, float]:
    """Best-effort boost map for the matcher; empty when the ledger is closed."""
    global _boost_cache_at
    now = int(time.time() * 1000)
    if _boost_cache_at and now - _boost_cache_at < BOOST_CACHE_TTL_MS:
        return _boost_cache
    try:
        _boost_cache.clear()
        _boost_cache.update(get_skill_usage_log().boost_map(limit=limit))
    except Exception:  # noqa: BLE001 — matching must never break a turn
        log.debug("skill usage boost unavailable", exc_info=True)
        _boost_cache.clear()
    # Stamp even on failure: a broken ledger must not be retried every turn.
    _boost_cache_at = now
    return _boost_cache


__all__ = [
    "SkillUsageLog",
    "SkillUsageStats",
    "BOOST_CACHE_TTL_MS",
    "BOOST_MAX",
    "BOOST_WINDOW_DAYS",
    "get_skill_usage_log",
    "record_invocation",
    "set_skill_usage_log",
    "usage_boost_map",
]
