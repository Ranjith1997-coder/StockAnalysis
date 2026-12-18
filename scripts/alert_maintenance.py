#!/usr/bin/env python3
"""Alert DB maintenance: legacy payload backfill, text cleanup, retention, vacuum."""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from lib.alerts import (  # noqa: E402
    backfill_structured_payloads,
    clear_legacy_text,
    connect,
    default_db_path,
    purge_old_alerts,
    vacuum_db,
)
from contextlib import closing  # noqa: E402


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="StockAnalysis alerts.db maintenance")
    parser.add_argument("--db", default=None, help="alerts.db path (defaults to ALERTS_DB_PATH/data/alerts.db)")
    parser.add_argument("--backfill", action="store_true", help="build structured payloads for legacy text rows")
    parser.add_argument("--clear-text", action="store_true", help="clear legacy body_text/body_html after backfill")
    parser.add_argument("--purge", action="store_true", help="delete alerts past retention")
    parser.add_argument("--retention-days", type=int, default=90, help="trading alert retention (default 90)")
    parser.add_argument("--system-retention-days", type=int, default=180, help="system alert retention (default 180)")
    parser.add_argument("--vacuum", action="store_true", help="VACUUM the SQLite database")
    parser.add_argument("--dry-run", action="store_true", help="report without deleting")
    args = parser.parse_args(argv)

    db = Path(args.db) if args.db else default_db_path()
    summary: dict = {"db": str(db), "exists": db.exists()}
    if not db.exists():
        print(json.dumps(summary))
        return 1

    summary["size_bytes_before"] = db.stat().st_size
    if args.backfill:
        summary["backfilled"] = 0 if args.dry_run else backfill_structured_payloads(db)
    if args.clear_text:
        summary["text_cleared"] = 0 if args.dry_run else clear_legacy_text(db)
    if args.purge:
        summary["purged"] = purge_old_alerts(
            db, retention_days=args.retention_days,
            system_retention_days=args.system_retention_days, dry_run=args.dry_run,
        )
    if args.vacuum and not args.dry_run:
        vacuum_db(db)
    with closing(connect(db, read_only=True)) as conn:
        summary["rows"] = int(conn.execute("SELECT COUNT(*) FROM alerts").fetchone()[0])
    summary["size_bytes_after"] = db.stat().st_size
    print(json.dumps(summary, indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
