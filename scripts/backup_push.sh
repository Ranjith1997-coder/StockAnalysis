#!/usr/bin/env bash
# Off-box nightly backup (OPS-2). Configure BACKUP_TARGET (rsync destination,
# e.g. user@host:/backups/stockanalysis or a mounted disk) in the environment.
set -euo pipefail

ROOT="${ROOT:-/home/hacker/StockAnalysis}"
TARGET="${BACKUP_TARGET:-}"

if [ -z "$TARGET" ]; then
  echo "[backup] BACKUP_TARGET not set — skipping" >&2
  exit 0
fi

ITEMS=()
for rel in data/archive data/analysis_history data/paper_decisions data/models data/pinn_models configs; do
  [ -e "$ROOT/$rel" ] && ITEMS+=("$ROOT/$rel")
done
shopt -s nullglob
for db in "$ROOT"/data/*.db; do ITEMS+=("$db"); done

if [ ${#ITEMS[@]} -eq 0 ]; then
  echo "[backup] nothing to back up under $ROOT" >&2
  exit 0
fi

STAMP="$(date '+%Y-%m-%d %H:%M:%S %Z')"
for item in "${ITEMS[@]}"; do
  rel="${item#"$ROOT"/}"
  dest="$TARGET/$rel"
  mkdir -p "$(dirname "$dest")"
  rsync -a --checksum "$item" "$(dirname "$dest")/"
done
echo "[backup] $STAMP copied ${#ITEMS[@]} item(s) to $TARGET"
