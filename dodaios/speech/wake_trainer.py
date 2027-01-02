"""Native in-app custom wake-word trainer, evaluator, and storage manager.

Coordinates local real-voice sample recording, warm-start fine-tuning via the
isolated CPU training venv, versioned promotion with automatic v1 backup, and
safe storage inspection/cleanup so disk usage never piles up silently.
"""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import subprocess
import threading
import time
import wave
from pathlib import Path
from typing import Any

DEFAULT_DATA_DIR = Path.home() / "wake-inaya"
DEFAULT_LIVE_MODEL = Path.home() / ".dodaios-data" / "wake" / "inaya.npz"
DEFAULT_TRAIN_VENV_PY = Path.home() / ".local" / "share" / "wake-train-venv" / "bin" / "python"
CLEANUP_SCOPES = frozenset({"temp", "old_backups", "synth_cache", "neg_clips"})
MAX_LOG_LINES = 40
REAL_DATA_WARN_BYTES = 50 * 1024 * 1024  # 50 MiB


def _dir_size(path: Path) -> int:
    if not path.exists():
        return 0
    if path.is_file():
        return path.stat().st_size
    total = 0
    for item in path.rglob("*"):
        if item.is_file() and not item.is_symlink():
            try:
                total += item.stat().st_size
            except OSError:
                continue
    return total


def _wav_duration(path: Path) -> float:
    try:
        with wave.open(str(path), "rb") as wf:
            return wf.getnframes() / float(wf.getframerate() or 16000)
    except Exception:
        return 0.0


def _sha256_file(path: Path) -> str:
    if not path.is_file():
        return ""
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _format_mb(num_bytes: int) -> str:
    if num_bytes >= 1024 * 1024 * 1024:
        return f"{num_bytes / (1024**3):.2f} GB"
    if num_bytes >= 1024 * 1024:
        return f"{num_bytes / (1024**2):.1f} MB"
    if num_bytes >= 1024:
        return f"{num_bytes / 1024:.0f} KB"
    return f"{num_bytes} B"


class WakeTrainerManager:
    """Thread-safe controller for local wake-model fine-tuning and disk hygiene."""

    def __init__(
        self,
        data_dir: Path | None = None,
        live_model: Path | None = None,
        train_python: Path | None = None,
    ) -> None:
        self.data_dir = Path(data_dir) if data_dir else DEFAULT_DATA_DIR
        self.live_model = Path(live_model) if live_model else DEFAULT_LIVE_MODEL
        self.train_python = Path(train_python) if train_python else DEFAULT_TRAIN_VENV_PY
        self._lock = threading.Lock()
        self._job_state = "idle"  # idle | running | done | error
        self._job_error = ""
        self._job_logs: list[str] = []
        self._last_result: dict[str, Any] | None = None

    @property
    def pos_dir(self) -> Path:
        return self.data_dir / "real_data" / "pos"

    @property
    def neg_dir(self) -> Path:
        return self.data_dir / "real_data" / "neg"

    @property
    def backup_v1(self) -> Path:
        return self.live_model.parent / "inaya-v1.npz"

    @property
    def finetune_script(self) -> Path:
        return self.data_dir / "finetune_inaya.py"

    def _list_candidates(self) -> list[dict[str, Any]]:
        if not self.data_dir.exists():
            return []
        items: list[dict[str, Any]] = []
        live_sha = _sha256_file(self.live_model)
        for p in sorted(self.data_dir.glob("inaya*.npz")):
            sha = _sha256_file(p)
            items.append(
                {
                    "name": p.name,
                    "path": str(p),
                    "bytes": p.stat().st_size,
                    "sha256": sha[:12],
                    "is_active": bool(live_sha and sha == live_sha),
                }
            )
        return items

    def _temp_files(self) -> list[Path]:
        files: list[Path] = []
        if not self.data_dir.exists():
            return files
        dev = self.data_dir / "dev.npz"
        if dev.is_file():
            files.append(dev)
        for pattern in ("*.tmp", "*.part"):
            files.extend(p for p in self.data_dir.glob(pattern) if p.is_file())
        if self.live_model.parent.exists():
            for p in self.live_model.parent.glob("*.tmp"):
                if p.is_file():
                    files.append(p)
        return files

    def _old_backup_files(self) -> list[Path]:
        if not self.data_dir.exists():
            return []
        live_sha = _sha256_file(self.live_model)
        v1_sha = _sha256_file(self.backup_v1)
        old: list[Path] = []
        candidates = sorted(self.data_dir.glob("inaya-v*.npz"))
        for p in candidates:
            sha = _sha256_file(p)
            if sha and (sha == live_sha or sha == v1_sha):
                continue
            old.append(p)
        return old

    def storage_report(self) -> dict[str, Any]:
        pos_files = sorted(self.pos_dir.glob("*.wav")) if self.pos_dir.exists() else []
        neg_files = sorted(self.neg_dir.glob("*.wav")) if self.neg_dir.exists() else []
        real_bytes = sum(p.stat().st_size for p in pos_files + neg_files)
        train_npz = self.data_dir / "train.npz"
        test_npz = self.data_dir / "test.npz"
        synth_bytes = (
            (train_npz.stat().st_size if train_npz.is_file() else 0)
            + (test_npz.stat().st_size if test_npz.is_file() else 0)
        )
        active_bytes = (
            (self.live_model.stat().st_size if self.live_model.is_file() else 0)
            + (self.backup_v1.stat().st_size if self.backup_v1.is_file() else 0)
        )
        old_backups = self._old_backup_files()
        old_backup_bytes = sum(p.stat().st_size for p in old_backups)
        temp_files = self._temp_files()
        temp_bytes = sum(p.stat().st_size for p in temp_files)
        venv_bytes = _dir_size(self.train_python.parent.parent) if self.train_python.exists() else 0

        buckets = [
            {
                "id": "active_model",
                "label": "Active model + v1 safety backup",
                "bytes": active_bytes,
                "display": _format_mb(active_bytes),
                "safety": "keep_required",
                "note": "Always keep — powers live wake detection and rollback.",
            },
            {
                "id": "real_data",
                "label": f"Your recorded clips ({len(pos_files)} pos, {len(neg_files)} neg)",
                "bytes": real_bytes,
                "display": _format_mb(real_bytes),
                "safety": "keep_recommended",
                "note": "Tiny and essential for retraining on your real voice.",
            },
            {
                "id": "synth_cache",
                "label": "Synthetic replay cache (train.npz + test.npz)",
                "bytes": synth_bytes,
                "display": _format_mb(synth_bytes),
                "safety": "optional_delete",
                "note": "Keep while iterating on v3+; safe to delete after you finish tuning.",
            },
            {
                "id": "old_backups",
                "label": f"Older candidate versions ({len(old_backups)} files)",
                "bytes": old_backup_bytes,
                "display": _format_mb(old_backup_bytes),
                "safety": "safe_delete",
                "note": "Safe to delete — keeps active model and v1 rollback backup.",
            },
            {
                "id": "temp",
                "label": f"Temp & unused files ({len(temp_files)} files)",
                "bytes": temp_bytes,
                "display": _format_mb(temp_bytes),
                "safety": "safe_delete",
                "note": "Always safe to delete (dev.npz, leftover .tmp files).",
            },
            {
                "id": "train_venv",
                "label": "Isolated CPU trainer venv",
                "bytes": venv_bytes,
                "display": _format_mb(venv_bytes),
                "safety": "keep_recommended",
                "note": "Needed to run in-app fine-tuning (CPU PyTorch + NumPy/SciPy).",
            },
        ]

        insights: list[str] = []
        if temp_bytes > 0:
            insights.append(
                f"{_format_mb(temp_bytes)} in temp/unused files can be cleared safely now."
            )
        if len(old_backups) >= 2:
            insights.append(
                f"{len(old_backups)} older candidates ({_format_mb(old_backup_bytes)}) "
                "can be pruned safely."
            )
        if real_bytes >= REAL_DATA_WARN_BYTES:
            insights.append(
                f"Recorded clips hit {_format_mb(real_bytes)} — trim extra background "
                "clips to stay lean."
            )
        if synth_bytes > 0:
            insights.append(
                f"Synthetic replay uses {_format_mb(synth_bytes)} — keep for retraining, "
                "or delete it once you're satisfied with the wake model."
            )
        if not insights:
            insights.append("Storage is lean — no excess wake-training files piling up.")

        return {
            "buckets": buckets,
            "total_bytes": active_bytes + real_bytes + synth_bytes + old_backup_bytes + temp_bytes,
            "safe_to_delete_bytes": temp_bytes + old_backup_bytes,
            "safe_to_delete_display": _format_mb(temp_bytes + old_backup_bytes),
            "insights": insights,
        }

    def get_status(self) -> dict[str, Any]:
        pos_files = sorted(self.pos_dir.glob("*.wav")) if self.pos_dir.exists() else []
        neg_files = sorted(self.neg_dir.glob("*.wav")) if self.neg_dir.exists() else []
        neg_seconds = round(sum(_wav_duration(p) for p in neg_files), 1)
        with self._lock:
            job = {
                "state": self._job_state,
                "error": self._job_error,
                "logs": list(self._job_logs[-12:]),
                "result": self._last_result,
            }
        return {
            "ready": self.train_python.is_file() and self.finetune_script.is_file(),
            "has_synth_replay": (self.data_dir / "train.npz").is_file(),
            "pos_count": len(pos_files),
            "neg_count": len(neg_files),
            "neg_seconds": neg_seconds,
            "active_model": str(self.live_model),
            "active_exists": self.live_model.is_file(),
            "active_sha256": _sha256_file(self.live_model)[:12],
            "backup_v1_exists": self.backup_v1.is_file(),
            "candidates": self._list_candidates(),
            "job": job,
            "storage": self.storage_report(),
        }

    def record_sample(self, kind: str, seconds: float) -> dict[str, Any]:
        if kind not in ("pos", "neg"):
            raise ValueError("kind must be 'pos' or 'neg'")
        dur = max(1.0, min(30.0, float(seconds)))
        target_dir = self.pos_dir if kind == "pos" else self.neg_dir
        target_dir.mkdir(parents=True, exist_ok=True)
        stamp = int(time.time() * 1000)
        prefix = "inaya" if kind == "pos" else "bg"
        out_path = target_dir / f"{prefix}_{stamp}.wav"
        proc = subprocess.Popen(
            [
                "ffmpeg", "-nostdin", "-y", "-f", "pulse", "-i", "default",
                "-t", f"{dur:.1f}", "-ar", "16000", "-ac", "1", str(out_path),
            ],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.PIPE,
            text=True,
        )
        try:
            proc.wait(timeout=dur + 4.0)
        except subprocess.TimeoutExpired as exc:
            proc.kill()
            proc.wait()
            out_path.unlink(missing_ok=True)
            raise RuntimeError(
                "Mic capture stalled (PipeWire returned 0 frames). "
                "Check mic mute or restart PipeWire."
            ) from exc
        if proc.returncode != 0:
            err = (proc.stderr.read() if proc.stderr else "").strip().splitlines()
            out_path.unlink(missing_ok=True)
            raise RuntimeError(err[-1] if err else f"ffmpeg exit {proc.returncode}")
        size = out_path.stat().st_size if out_path.exists() else 0
        if size <= 1024:
            out_path.unlink(missing_ok=True)
            raise RuntimeError(f"Empty audio ({size} bytes) — check mic mute or gain.")
        return {"ok": True, "path": str(out_path), "bytes": size, "kind": kind}

    def undo_last_pos(self) -> dict[str, Any]:
        files = sorted(self.pos_dir.glob("*.wav")) if self.pos_dir.exists() else []
        if not files:
            return {"ok": False, "removed": ""}
        last = files[-1]
        last.unlink(missing_ok=True)
        return {"ok": True, "removed": last.name}

    def start_finetune(self, epochs: int = 12, threshold: float = 0.80) -> dict[str, Any]:
        if not self.train_python.is_file() or not self.finetune_script.is_file():
            raise RuntimeError("Training venv or finetune_inaya.py is not installed.")
        pos_n = len(list(self.pos_dir.glob("*.wav"))) if self.pos_dir.exists() else 0
        if pos_n < 6:
            raise ValueError(f"Record at least 6 positive takes first (currently {pos_n}).")
        with self._lock:
            if self._job_state == "running":
                return {"ok": False, "message": "Fine-tuning is already running."}
            self._job_state = "running"
            self._job_error = ""
            self._job_logs = ["Starting local CPU fine-tune…"]
            self._last_result = None

        thread = threading.Thread(
            target=self._run_finetune_thread,
            args=(int(epochs), float(threshold)),
            daemon=True,
        )
        thread.start()
        return {"ok": True, "message": "Fine-tuning started."}

    def _run_finetune_thread(self, epochs: int, threshold: float) -> None:
        try:
            env = os.environ.copy()
            env["OPENBLAS_NUM_THREADS"] = "1"
            env["OMP_NUM_THREADS"] = "2"
            proc = subprocess.Popen(
                [
                    str(self.train_python),
                    str(self.finetune_script),
                    "--pos-dir", str(self.pos_dir),
                    "--neg-dir", str(self.neg_dir),
                    "--base", str(self.live_model),
                    "--epochs", str(epochs),
                    "--threshold", f"{threshold:.2f}",
                ],
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
                env=env,
            )
            result_data: dict[str, Any] | None = None
            assert proc.stdout is not None
            for raw in proc.stdout:
                line = raw.strip()
                if not line:
                    continue
                if line.startswith("RESULT_JSON:"):
                    result_data = json.loads(line.split("RESULT_JSON:", 1)[1])
                else:
                    with self._lock:
                        self._job_logs.append(line)
                        if len(self._job_logs) > MAX_LOG_LINES:
                            self._job_logs = self._job_logs[-MAX_LOG_LINES:]
            rc = proc.wait()
            if rc != 0 or result_data is None:
                with self._lock:
                    self._job_state = "error"
                    self._job_error = self._job_logs[-1] if self._job_logs else f"exit {rc}"
                return
            with self._lock:
                self._last_result = result_data
                self._job_state = "done"
        except Exception as exc:
            with self._lock:
                self._job_state = "error"
                self._job_error = str(exc)

    def promote(self, candidate_path: str) -> dict[str, Any]:
        cand = Path(candidate_path).resolve()
        if cand.parent != self.data_dir.resolve() or not cand.is_file() or cand.suffix != ".npz":
            raise ValueError("Candidate must be a .npz file inside the wake training directory.")
        self.live_model.parent.mkdir(parents=True, exist_ok=True)
        if self.live_model.exists() and not self.backup_v1.exists():
            shutil.copy2(self.live_model, self.backup_v1)
        tmp = self.live_model.with_suffix(".tmp")
        shutil.copy2(cand, tmp)
        tmp.replace(self.live_model)
        digest = _sha256_file(self.live_model)
        self.live_model.with_suffix(".sha256").write_text(f"{digest}\n", encoding="utf-8")
        return {
            "ok": True,
            "live": str(self.live_model),
            "backup": str(self.backup_v1),
            "sha256": digest[:12],
            "restart_required": True,
        }

    def cleanup(self, scope: str) -> dict[str, Any]:
        if scope not in CLEANUP_SCOPES:
            raise ValueError(f"Unsupported cleanup scope: {scope}")
        targets: list[Path] = []
        if scope == "temp":
            targets = self._temp_files()
        elif scope == "old_backups":
            for p in self._old_backup_files():
                targets.append(p)
                sha = p.with_suffix(".sha256")
                if sha.is_file():
                    targets.append(sha)
        elif scope == "synth_cache":
            for name in ("train.npz", "test.npz"):
                p = self.data_dir / name
                if p.is_file():
                    targets.append(p)
        elif scope == "neg_clips" and self.neg_dir.exists():
            targets = sorted(self.neg_dir.glob("*.wav"))

        freed = 0
        removed = 0
        live_res = self.live_model.resolve() if self.live_model.exists() else None
        v1_res = self.backup_v1.resolve() if self.backup_v1.exists() else None
        for p in targets:
            rp = p.resolve()
            if rp == live_res or rp == v1_res:
                continue
            try:
                freed += p.stat().st_size
                p.unlink()
                removed += 1
            except OSError:
                continue
        return {
            "ok": True,
            "scope": scope,
            "removed_files": removed,
            "freed_bytes": freed,
            "freed_display": _format_mb(freed),
            "storage": self.storage_report(),
        }


_DEFAULT_MANAGER: WakeTrainerManager | None = None


def get_wake_trainer() -> WakeTrainerManager:
    global _DEFAULT_MANAGER
    if _DEFAULT_MANAGER is None:
        _DEFAULT_MANAGER = WakeTrainerManager()
    return _DEFAULT_MANAGER
