from __future__ import annotations

import argparse
import warnings
from pathlib import Path

from .grid import ENTRIES, run


def parse_list(value: str) -> list[str]:
    return [item.strip() for item in value.split(",") if item.strip()]


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Screen option structures on captured days")
    parser.add_argument("--data-root", default="data/options_history")
    parser.add_argument("--symbols", default="NIFTY,BANKNIFTY,SENSEX")
    parser.add_argument("--dates", required=True)
    parser.add_argument("--split", required=True)
    parser.add_argument("--out", default="data/backtest_results/strategy_lab/run")
    args = parser.parse_args(argv)
    warnings.filterwarnings("ignore", category=FutureWarning)
    dates = sorted(parse_list(args.dates))
    symbols = parse_list(args.symbols)
    print(f"{len(dates)} days x {len(symbols)} symbols; entry points {list(ENTRIES)}")
    run(Path(args.data_root), symbols, dates, args.split, Path(args.out))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
