"""OPS-3 heartbeat ping and OPS-2 backup script."""
from __future__ import annotations

import subprocess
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
