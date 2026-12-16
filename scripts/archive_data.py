"""Archive research stores older than their hot retention (INT-3).

    python -m scripts.archive_data --store options [--dry-run]
    python -m scripts.archive_data --store all

Stores: options (180 d hot), analysis (365 d), decisions (730 d). Destinations
default to data/archive/<store> (override with ARCHIVE_ROOT).
"""
from __future__ import annotations

import argparse
import os
import sys
from datetime import date
from pathlib import Path

from lib.archive import ArchiveError, archive_old

REPO = Path(__file__).resolve().parents[1]

STORE_CONFIG = {
    "options": ("data/options_history", 180),
    "analysis": ("data/analysis_history", 365),
    "decisions": ("data/paper_decisions", 730),
}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--store", choices=list(STORE_CONFIG) + ["all"], default="all")
    parser.add_argument("--base", default=None, help="repo root (default: repo)")
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--today", default=None, help="override today (YYYY-MM-DD)")
    args = parser.parse_args(argv)

    base = Path(args.base) if args.base else REPO
    archive_root = Path(os.environ.get("ARCHIVE_ROOT", str(base / "data" / "archive")))
    today = date.fromisoformat(args.today) if args.today else date.today()
    names = list(STORE_CONFIG) if args.store == "all" else [args.store]

    total = 0
    for name in names:
        rel, keep = STORE_CONFIG[name]
        root = base / rel
        if not root.exists():
            continue
        try:
            n = archive_old(root, archive_root / name, keep, today=today, dry_run=args.dry_run)
        except ArchiveError as exc:
            print(f"[archive] {name}: ERROR {exc}", file=sys.stderr)
            return 1
        print(f"[archive] {name}: {n} day(s) {'checked (dry-run)' if args.dry_run else 'archived'}")
        total += n
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
