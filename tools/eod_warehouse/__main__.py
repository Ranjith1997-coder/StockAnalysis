"""CLI: DAT-5 EOD warehouse.

    python -m tools.eod_warehouse backfill --from 2024-01-01 --to 2026-12-17
    python -m tools.eod_warehouse status
"""
from __future__ import annotations

import argparse
import json

from .backfill import backfill
from .store import coverage


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="cmd", required=True)

    bf = sub.add_parser("backfill", help="download and store EOD data")
    bf.add_argument("--from", dest="start", required=True)
    bf.add_argument("--to", dest="end", required=True)
    bf.add_argument("--datasets", default="options,indices",
                    help="comma-separated: options,indices,sector_indices")
    bf.add_argument("--root", default=None)
    bf.add_argument("--force", action="store_true")
    bf.add_argument("--dry-run", action="store_true")
    bf.add_argument("--pause", type=float, default=0.2)

    st = sub.add_parser("status", help="coverage of the local warehouse")
    st.add_argument("--root", default=None)

    dl = sub.add_parser("daily", help="fetch recent missing sector_indices days (20:00 positional EOD)")
    dl.add_argument("--days-back", type=int, default=5)
    dl.add_argument("--root", default=None)
    dl.add_argument("--no-retry", action="store_true")

    args = parser.parse_args(argv)
    if args.cmd == "status":
        print(json.dumps(coverage(args.root), indent=1))
        return 0
    if args.cmd == "daily":
        from .daily import update_sector_indices
        retries = (0,) if args.no_retry else (0, 300, 900, 1800)
        summary = update_sector_indices(days_back=args.days_back, retries=retries, root=args.root)
        print(json.dumps(summary, indent=1))
        return 0

    datasets = tuple(d.strip() for d in args.datasets.split(",") if d.strip())

    def _progress(dataset, day, stats):
        print(f"[eod] {dataset}: {stats['written'][dataset]} days written (last {day})", flush=True)

    stats = backfill(
        args.start, args.end, datasets=datasets, root=args.root,
        force=args.force, dry_run=args.dry_run, pause=args.pause, progress=_progress,
    )
    print(json.dumps(stats))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
