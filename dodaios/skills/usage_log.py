"""``SkillUsageLog`` — SQLite backend for skill invocation history.

Privacy-first: only the skill name, trigger, caller, timing and success flag
are persisted. Skill bodies and rendered instructions are never stored.
"""
from __future__ import annotations

import logging
import math
import sqlite3
import threading
from collections.abc import Iterator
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
        import time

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

    def top_skills(self, *, since_ms: int | None = None, limit: int = 10) -> list[tuple[str, int, int]]:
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
            import time

            since_ms = int(time.time() * 1000) - 7 * 24 * 60 * 60 * 1000
        stats = self.stats_for(skill_name, since_ms=since_ms)
        total = stats.total_calls
        if total <= 0:
            return 0.0
        success_rate = stats.success_calls / total
        count_boost = min(0.20, math.log1p(total) * 0.06)
        success_boost = 0.15 * (success_rate - 0.5)
        boost = count_boost + success_boost
        return max(0.0, min(0.35, boost))

    def boost_map(
        self, *, since_ms: int | None = None, limit: int = 1000
    ) -> dict[str, float]:
        """Mapping of skill name -> performance boost for all recently used skills."""
        if since_ms is None:
            import time

            since_ms = int(time.time() * 1000) - 7 * 24 * 60 * 60 * 1000
        rows = self.top_skills(since_ms=since_ms, limit=max(1, min(limit, 5000)))
        out: dict[str, float] = {}
        for name, count, succ in rows:
            rate = (succ / count) if count else 0.0
            count_boost = min(0.20, math.log1p(count) * 0.06)
            success_boost = 0.15 * (rate - 0.5)
            boost = count_boost + success_boost
            boost = max(0.0, min(0.35, boost))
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


_instance: SkillUsageLog | None = None


def get_skill_usage_log() -> SkillUsageLog:
    global _instance
    if _instance is None:
        _instance = SkillUsageLog()
    return _instance


__all__ = ["SkillUsageLog", "SkillUsageStats", "get_skill_usage_log"]
