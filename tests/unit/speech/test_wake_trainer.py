"""Unit tests for native custom wake-word trainer storage and safety guarantees."""

from __future__ import annotations

from pathlib import Path

import pytest

from dodaios.speech.wake_trainer import WakeTrainerManager


def test_storage_report_and_safe_cleanup(tmp_path: Path) -> None:
    data_dir = tmp_path / "wake-inaya"
    live_dir = tmp_path / "live"
    pos_dir = data_dir / "real_data" / "pos"
    neg_dir = data_dir / "real_data" / "neg"
    pos_dir.mkdir(parents=True)
    neg_dir.mkdir(parents=True)
    live_dir.mkdir(parents=True)

    live_model = live_dir / "inaya.npz"
    v1_backup = live_dir / "inaya-v1.npz"
    live_model.write_bytes(b"ACTIVE_V2")
    v1_backup.write_bytes(b"BACKUP_V1")

    (pos_dir / "inaya_1.wav").write_bytes(b"a" * 2048)
    (pos_dir / "inaya_2.wav").write_bytes(b"b" * 2048)
    (neg_dir / "bg_1.wav").write_bytes(b"c" * 4096)

    (data_dir / "train.npz").write_bytes(b"t" * 1024)
    (data_dir / "test.npz").write_bytes(b"e" * 512)
    (data_dir / "dev.npz").write_bytes(b"d" * 256)
    (data_dir / "leftover.tmp").write_bytes(b"x" * 128)
    (data_dir / "inaya-v2.npz").write_bytes(b"ACTIVE_V2")  # matches active -> NOT pruned
    (data_dir / "inaya-v3.npz").write_bytes(b"STALE_V3")   # old unused -> pruned
    (data_dir / "inaya-v3.sha256").write_text("deadbeef\n", encoding="utf-8")

    mgr = WakeTrainerManager(data_dir=data_dir, live_model=live_model)
    status = mgr.get_status()
    assert status["pos_count"] == 2
    assert status["neg_count"] == 1
    assert status["backup_v1_exists"] is True

    buckets = {b["id"]: b for b in status["storage"]["buckets"]}
    assert buckets["temp"]["bytes"] == 256 + 128
    assert buckets["old_backups"]["bytes"] == len(b"STALE_V3")
    assert buckets["synth_cache"]["bytes"] == 1024 + 512
    assert buckets["real_data"]["bytes"] == 2048 + 2048 + 4096

    # Clean temp removes dev.npz and leftover.tmp only.
    res_temp = mgr.cleanup("temp")
    assert res_temp["removed_files"] == 2
    assert not (data_dir / "dev.npz").exists()
    assert not (data_dir / "leftover.tmp").exists()
    assert live_model.exists() and v1_backup.exists()

    # Clean old_backups removes inaya-v3.npz + sha256, keeps active v2 & v1 backup.
    res_old = mgr.cleanup("old_backups")
    assert res_old["removed_files"] == 2
    assert not (data_dir / "inaya-v3.npz").exists()
    assert (data_dir / "inaya-v2.npz").exists()
    assert live_model.exists() and v1_backup.exists()

    # Undo removes newest positive take only.
    undo = mgr.undo_last_pos()
    assert undo == {"ok": True, "removed": "inaya_2.wav"}
    assert (pos_dir / "inaya_1.wav").exists()


def test_promote_rejects_path_outside_data_dir(tmp_path: Path) -> None:
    data_dir = tmp_path / "wake-inaya"
    data_dir.mkdir()
    outside = tmp_path / "evil.npz"
    outside.write_bytes(b"bad")
    mgr = WakeTrainerManager(data_dir=data_dir, live_model=tmp_path / "live" / "inaya.npz")
    with pytest.raises(ValueError):
        mgr.promote(str(outside))


def test_cleanup_rejects_unknown_scope(tmp_path: Path) -> None:
    mgr = WakeTrainerManager(data_dir=tmp_path / "w", live_model=tmp_path / "l" / "inaya.npz")
    with pytest.raises(ValueError):
        mgr.cleanup("nuke_everything")
