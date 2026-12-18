"""Daily append for the EOD warehouse (systemd timer after close).

Covers a 2-day lookback window so a late-published bhavcopy is picked up without
manual intervention; the backfill is idempotent (existing days are skipped).
"""
from __future__ import annotations

from datetime import date, timedelta

from .backfill import backfill


def main(argv: list[str] | None = None) -> int:
    today = date.today()
    stats = backfill(today - timedelta(days=2), today, pause=0.2)
    print(stats)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
