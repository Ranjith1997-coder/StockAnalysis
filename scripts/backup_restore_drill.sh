#!/usr/bin/env bash
# Restore a backup target into a temporary staging dir and verify files are readable.
set -euo pipefail

ROOT="${ROOT:-$(cd "$(dirname "$0")/.." && pwd)}"
TARGET="${1:-${BACKUP_TARGET:-}}"
SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
PY="${PYTHON:-}"
if [ -z "$PY" ]; then
  if [ -x "$ROOT/.venv/bin/python" ]; then
    PY="$ROOT/.venv/bin/python"
  else
    PY="python3"
  fi
fi

write_status() {
  "$PY" "$SCRIPT_DIR/backup_status.py" "$ROOT" --kind drill --ok "$1" --reason "${2:-}"
}

if [ -z "$TARGET" ]; then
  write_status 0 TARGET_UNSET || true
  echo "[restore-drill] ERROR: pass a backup target or set BACKUP_TARGET" >&2
  exit 2
fi
STAGE="$(mktemp -d "${TMPDIR:-/tmp}/sa_restore_drill.XXXXXX")"
trap 'rc=$?; rm -rf "$STAGE"; if [ $rc -ne 0 ]; then write_status 0 DRILL_FAILED || true; fi' EXIT

case "$TARGET" in
  *:*)
    rsync -az --no-perms --no-owner --no-group "$TARGET/" "$STAGE/"
    ;;
  *)
    cp -a "$TARGET/." "$STAGE/"
    ;;
esac

"$PY" - "$STAGE" <<'PYCODE'
import sqlite3
import sys
from pathlib import Path

stage = Path(sys.argv[1])
errors: list[str] = []
counts = {"parquet": 0, "sqlite": 0, "manifest": 0}
try:
    import pyarrow.parquet as pq
except Exception as exc:
    pq = None
    errors.append(f"pyarrow unavailable: {exc}")

for p in sorted(stage.rglob("*.parquet")):
    counts["parquet"] += 1
    if pq is not None:
        try:
            pq.read_metadata(p)
        except Exception as exc:
            errors.append(f"parquet unreadable: {p.relative_to(stage)}: {exc}")

for p in sorted(stage.rglob("*.db")):
    counts["sqlite"] += 1
    try:
        con = sqlite3.connect(f"file:{p}?mode=ro", uri=True)
        try:
            row = con.execute("PRAGMA integrity_check").fetchone()
        finally:
            con.close()
        if not row or row[0] != "ok":
            errors.append(f"sqlite integrity failed: {p.relative_to(stage)}: {row}")
    except Exception as exc:
        errors.append(f"sqlite unreadable: {p.relative_to(stage)}: {exc}")

manifest = stage / ".backup_manifest.txt"
if manifest.exists():
    counts["manifest"] = 1
    text = manifest.read_text(errors="replace")
    if "items=" not in text:
        errors.append("manifest missing item count")

if counts["parquet"] == 0 and counts["sqlite"] == 0 and counts["manifest"] == 0:
    errors.append("backup target is empty or has no verifiable items")

if errors:
    print("[restore-drill] FAIL")
    for e in errors:
        print(f" - {e}")
    raise SystemExit(1)
print(f"[restore-drill] PASS parquet={counts['parquet']} sqlite={counts['sqlite']} manifest={counts['manifest']}")
PYCODE
write_status 1 ""
