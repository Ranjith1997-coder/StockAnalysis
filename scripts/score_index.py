#!/usr/bin/env python3
"""Build compact daily score indexes (analysis_history/_scores/<date>.json)."""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from lib.score_index import history_dates, rebuild_all  # noqa: E402


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Build analysis_history score indexes")
    parser.add_argument("--data-dir", default="data", help="data dir containing analysis_history/")
    parser.add_argument("--date", action="append", default=None,
                        help="specific YYYY-MM-DD date (repeatable; default all dates)")
    args = parser.parse_args(argv)
    history_root = Path(args.data_dir) / "analysis_history"
    dates = args.date or history_dates(history_root)
    summary = rebuild_all(history_root, dates=dates)
    print(json.dumps(summary, indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
