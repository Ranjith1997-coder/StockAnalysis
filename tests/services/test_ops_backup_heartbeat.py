"""OPS-3 heartbeat ping and OPS-2 backup script."""
from __future__ import annotations

import subprocess
import json
from pathlib import Path

from lib import heartbeat


class _Resp:
    status = 200

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


def test_ping_disabled_without_url(monkeypatch):
    monkeypatch.delenv("HEALTHCHECK_PING_URL", raising=False)
    assert heartbeat.ping() is False


def test_ping_returns_true_on_2xx(monkeypatch):
    monkeypatch.setattr("urllib.request.urlopen", lambda url, timeout: _Resp())
    assert heartbeat.ping("https://hc.example/ping") is True


def test_ping_failure_is_swallowed(monkeypatch):
    def boom(url, timeout):
        raise OSError("offline")

    monkeypatch.setattr("urllib.request.urlopen", boom)
    assert heartbeat.ping("https://hc.example/ping") is False


def test_backup_script_copies_items(tmp_path):
    root = tmp_path / "root"
    (root / "data" / "archive" / "x").mkdir(parents=True)
    (root / "data" / "archive" / "x" / "a.txt").write_text("hello")
    (root / "data" / "paper_ledger.db").write_bytes(b"sqlite")
    (root / "configs").mkdir()
    (root / "configs" / "charges.yaml").write_text("x")
    target = tmp_path / "target"
    script = Path(__file__).resolve().parents[2] / "scripts" / "backup_push.sh"
    out = subprocess.run(
        ["bash", str(script)],
        env={"ROOT": str(root), "BACKUP_TARGET": str(target), "PATH": "/usr/bin:/bin"},
        capture_output=True, text=True, check=True,
    )
    assert "copied" in out.stdout
    assert (target / "data" / "archive" / "x" / "a.txt").read_text() == "hello"
    assert (target / "data" / "paper_ledger.db").read_bytes() == b"sqlite"
    assert (target / "configs" / "charges.yaml").exists()


def test_backup_script_fails_loud_without_target(tmp_path):
    root = tmp_path / "root"
    (root / "configs").mkdir(parents=True)
    (root / "configs" / "charges.yaml").write_text("x")
    script = Path(__file__).resolve().parents[2] / "scripts" / "backup_push.sh"
    out = subprocess.run(
        ["bash", str(script)],
        env={"ROOT": str(root), "PATH": "/usr/bin:/bin"},
        capture_output=True, text=True,
    )
    assert out.returncode != 0
    assert "BACKUP_TARGET" in out.stderr
    status = json.loads((root / "data" / "ops" / "backup_status.json").read_text())
    assert status["last_push_ok"] is False
    assert status["target_configured"] is False
    assert status["reason"] == "TARGET_UNSET"


def test_backup_restore_drill_passes_and_detects_corruption(tmp_path):
    import sys
    import pyarrow as pa
    import pyarrow.parquet as pq

    root = tmp_path / "root"
    (root / "data" / "archive" / "x").mkdir(parents=True)
    (root / "data" / "archive" / "x" / "a.txt").write_text("hello")
    (root / "configs").mkdir()
    (root / "configs" / "charges.yaml").write_text("x")
    target = tmp_path / "target"
    script = Path(__file__).resolve().parents[2] / "scripts" / "backup_push.sh"
    drill = Path(__file__).resolve().parents[2] / "scripts" / "backup_restore_drill.sh"
    env = {"ROOT": str(root), "BACKUP_TARGET": str(target), "PATH": "/usr/bin:/bin"}
    subprocess.run(["bash", str(script)], env=env, capture_output=True, text=True, check=True)
    status = json.loads((root / "data" / "ops" / "backup_status.json").read_text())
    assert status["last_push_ok"] is True
    assert status["target_configured"] is True
    assert "last_push_ts" in status
    pq.write_table(pa.table({"x": [1, 2]}), target / "data" / "sample.parquet")
    out = subprocess.run(
        ["bash", str(drill), str(target)],
        env={"ROOT": str(root), "PYTHON": sys.executable, "PATH": "/usr/bin:/bin"},
        capture_output=True, text=True,
    )
    assert out.returncode == 0, out.stderr + out.stdout
    assert "PASS" in out.stdout
    status = json.loads((root / "data" / "ops" / "backup_status.json").read_text())
    assert status["last_restore_drill_ok"] is True
    assert status["last_push_ok"] is True

    (target / "data" / "bad.parquet").write_bytes(b"not a parquet file")
    bad = subprocess.run(
        ["bash", str(drill), str(target)],
        env={"ROOT": str(root), "PYTHON": sys.executable, "PATH": "/usr/bin:/bin"},
        capture_output=True, text=True,
    )
    assert bad.returncode != 0
    assert "FAIL" in bad.stdout
    status = json.loads((root / "data" / "ops" / "backup_status.json").read_text())
    assert status["last_restore_drill_ok"] is False
