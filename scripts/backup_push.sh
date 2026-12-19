#!/usr/bin/env bash
# Off-box nightly backup (OPS-2). Configure BACKUP_TARGET (rsync destination,
# e.g. user@host:/backups/stockanalysis or a mounted disk) in the environment.
set -euo pipefail

ROOT="${ROOT:-/home/hacker/StockAnalysis}"
TARGET="${BACKUP_TARGET:-}"
SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
PYBIN="${PYTHON:-python3}"

write_status() {
  "$PYBIN" "$SCRIPT_DIR/backup_status.py" "$ROOT" --kind push --ok "$1" --target-configured "$2" --reason "${3:-}"
}

if [ -z "$TARGET" ]; then
  write_status 0 0 TARGET_UNSET || true
  echo "[backup] ERROR: BACKUP_TARGET not set — refusing to report a successful backup" >&2
  exit 2
fi

ITEMS=()
for rel in data/archive data/analysis_history data/paper_decisions data/models data/pinn_models configs; do
  [ -e "$ROOT/$rel" ] && ITEMS+=("$ROOT/$rel")
done
shopt -s nullglob
for db in "$ROOT"/data/*.db; do ITEMS+=("$db"); done

if [ ${#ITEMS[@]} -eq 0 ]; then
  write_status 0 1 NOTHING_TO_BACKUP || true
  echo "[backup] ERROR: nothing to back up under $ROOT" >&2
  exit 2
fi

trap 'rc=$?; if [ $rc -ne 0 ]; then write_status 0 1 BACKUP_FAILED || true; fi' EXIT

case "$TARGET" in
  *:*) REMOTE=1 ;;
  *)   REMOTE=0 ;;
esac

STAMP="$(date '+%Y-%m-%d %H:%M:%S %Z')"
for item in "${ITEMS[@]}"; do
  rel="${item#"$ROOT"/}"
  dest="$TARGET/$rel"
  if [ "$REMOTE" = "1" ]; then
    # rsync >= 3.2 creates missing remote parents itself
    rsync -a --checksum --mkpath "$item" "$(dirname "$dest")/"
  else
    mkdir -p "$(dirname "$dest")"
    rsync -a --checksum "$item" "$(dirname "$dest")/"
  fi
done
MANIFEST="$(mktemp)"
{
  echo "timestamp=$(date -Is)"
  echo "root=$ROOT"
  echo "items=${#ITEMS[@]}"
  for item in "${ITEMS[@]}"; do echo "item=${item#"$ROOT"/}"; done
} > "$MANIFEST"
if [ "$REMOTE" = "1" ]; then
  rsync -a --mkpath "$MANIFEST" "$TARGET/.backup_manifest.txt"
else
  mkdir -p "$TARGET"
  cp "$MANIFEST" "$TARGET/.backup_manifest.txt"
fi
rm -f "$MANIFEST"
write_status 1 1 ""
echo "[backup] $STAMP copied ${#ITEMS[@]} item(s) to $TARGET"
