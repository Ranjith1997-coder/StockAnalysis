"""INT-3: archive-before-delete with manifest verification and restore."""
from __future__ import annotations

import json
from datetime import date
from pathlib import Path

import pyarrow as pa
import pyarrow.parquet as pq

from lib.archive import archive_old, restore_archive
from scripts.archive_data import main


def _write_parquet(path: Path, n: int) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    pq.write_table(pa.table({"x": list(range(n))}), path)


def test_archive_old_verifies_deletes_and_restores(tmp_path):
    root = tmp_path / "options_history"
    day_dir = root / "chain" / "NIFTY" / "2026-11-01"
    _write_parquet(day_dir / "0930.parquet", 3)
    _write_parquet(day_dir / "0935.parquet", 5)
    dest = tmp_path / "archive"

    n = archive_old(root, dest, keep_days=30, today=date(2026, 12, 16))

    assert n == 1
    assert not day_dir.exists()
    archive = dest / "2026-11" / "2026-11-01.tar.xz"
    manifest = json.loads((dest / "2026-11" / "2026-11-01.manifest.json").read_text())
    assert manifest["archive"] == archive.name
    assert sum(f["rows"] for f in manifest["files"]) == 8

    out = tmp_path / "restore"
    restore_archive(archive, out)
    files = sorted(out.rglob("*.parquet"))
    assert len(files) == 2
    assert pq.read_table(files[0]).num_rows == 3


def test_dry_run_does_not_touch_sources(tmp_path):
    root = tmp_path / "options_history"
    day_dir = root / "index" / "2026-11-01"
    _write_parquet(day_dir / "a.parquet", 2)
    dest = tmp_path / "archive"
    assert archive_old(root, dest, keep_days=30, today=date(2026, 12, 16), dry_run=True) == 1
    assert day_dir.exists()
    assert not dest.exists()


def test_cli_archives_by_store(tmp_path):
    _write_parquet(tmp_path / "data" / "options_history" / "chain" / "NIFTY" / "2024-01-05" / "x.parquet", 1)
    _write_parquet(tmp_path / "data" / "analysis_history" / "2024-01-05" / "y.parquet", 1)
    assert main(["--store", "all", "--base", str(tmp_path), "--today", "2026-12-16"]) == 0
    assert (tmp_path / "data" / "archive" / "options" / "2024-01" / "2024-01-05.tar.xz").exists()
    assert (tmp_path / "data" / "archive" / "analysis" / "2024-01" / "2024-01-05.tar.xz").exists()
