from __future__ import annotations

import statistics
from dataclasses import dataclass, replace
from datetime import time
from pathlib import Path

import pandas as pd

from tools.options_backtest.loader import MissingCaptureError, load_day

from .book import DayBook
from .simulate import TradeResult, simulate_trade
from .structures import FAMILIES, build_structure

ENTRIES = {"09:45": time(9, 45), "11:00": time(11, 0), "13:00": time(13, 0)}
SHORT_FS = (0.5, 0.75, 1.0, 1.25)
WING_FS = (0.25, 0.5, 0.75)
TARGETS = (0.35, 0.5, 0.65)
STOPS = (1.0, 2.0)
TREND_MODES = ("any", "with_trend", "fade")
TREND_THRESHOLD = 0.0015
KEY = ["family", "short_f", "wing_f", "entry_label", "target", "stop_mult", "trend"]


@dataclass(frozen=True)
class Config:
    family: str
    short_f: float
    wing_f: float
    entry_label: str
    target: float
    stop_mult: float
    trend: str


def configs() -> list[Config]:
    out: list[Config] = []
    for family in FAMILIES:
        for short_f in SHORT_FS:
            for wing_f in WING_FS:
                for entry_label in ENTRIES:
                    for target in TARGETS:
                        for stop_mult in STOPS:
                            for trend in TREND_MODES:
                                out.append(Config(family, short_f, wing_f,
                                                  entry_label, target, stop_mult, trend))
    return out


def day_gate(book: DayBook) -> str | None:
    if not book.expiry:
        return "missing_expiry"
    if book.expiry[:10] < book.date:
        return "stale_expiry"
    if len(book) < 500:
        return "short_capture"
    if not book.spots or not book.straddles:
        return "empty_book"
    ratios = [straddle / spot for spot, straddle in zip(book.spots, book.straddles)]
    median_ratio = statistics.median(ratios)
    if not 0.001 <= median_ratio <= 0.10:
        return "implausible_straddle"
    return None


def trend_allows(mode: str, family: str, move: float) -> bool:
    if mode == "any":
        return True
    up = move >= TREND_THRESHOLD
    down = move <= -TREND_THRESHOLD
    if family == "iron_condor":
        return not up and not down
    if mode == "with_trend":
        return up if family == "put_spread" else down
    return down if family == "put_spread" else up


def run_day(book: DayBook, day_configs: list[Config]) -> tuple[list[TradeResult], dict[str, int]]:
    skips: dict[str, int] = {}
    structures: dict[tuple[str, str, float, float], tuple[int, object] | None] = {}
    for entry_label, entry_time in ENTRIES.items():
        index = book.index_at_or_after(entry_time)
        for family in FAMILIES:
            for short_f in SHORT_FS:
                for wing_f in WING_FS:
                    key = (entry_label, family, short_f, wing_f)
                    if index is None:
                        structures[key] = None
                        continue
                    structures[key] = (index, build_structure(book, index, family, short_f, wing_f))

    results: list[TradeResult] = []
    for config in day_configs:
        slot = structures[(config.entry_label, config.family, config.short_f, config.wing_f)]
        if slot is None:
            skips["no_entry_window"] = skips.get("no_entry_window", 0) + 1
            continue
        index, structure = slot
        if structure is None:
            skips["no_structure"] = skips.get("no_structure", 0) + 1
            continue
        move = book.spots[index] / book.spots[0] - 1.0
        if not trend_allows(config.trend, config.family, move):
            skips["trend_filter"] = skips.get("trend_filter", 0) + 1
            continue
        result = simulate_trade(
            book, structure, index, config.entry_label, config.target, config.stop_mult,
        )
        result = replace(result, short_f=config.short_f, wing_f=config.wing_f,
                         trend=config.trend, day_move=move)
        if result.status != "ok":
            skips[result.reason] = skips.get(result.reason, 0) + 1
        results.append(result)
    return results, skips


def _stats(frame: pd.DataFrame) -> pd.Series:
    pnl = frame["net_pnl"]
    dates = frame.groupby("date")["net_pnl"].sum()
    return pd.Series({
        "n": len(frame),
        "wins": int((pnl > 0).sum()),
        "win_rate": float((pnl > 0).mean()) if len(frame) else 0.0,
        "net_pnl": float(pnl.sum()),
        "avg_pnl": float(pnl.mean()) if len(frame) else 0.0,
        "total_r": float(frame["r_multiple"].sum()),
        "avg_r": float(frame["r_multiple"].mean()) if len(frame) else 0.0,
        "worst_pnl": float(pnl.min()) if len(frame) else 0.0,
        "avg_max_loss": float(frame["max_loss_rs"].mean()) if len(frame) else 0.0,
        "consistency": float((dates > 0).mean()) if len(dates) else 0.0,
        "target_exits": int((frame["exit_reason"] == "target").sum()),
        "stop_exits": int((frame["exit_reason"] == "stop").sum()),
        "time_exits": int((frame["exit_reason"] == "time").sum()),
        "avg_mae": float(frame["mae_ratio"].mean()) if len(frame) else 0.0,
        "avg_credit": float(frame["credit_per_unit"].mean()) if len(frame) else 0.0,
    })


def summarise(trades: pd.DataFrame, split: str) -> pd.DataFrame:
    ok = trades[trades["status"] == "ok"]
    if ok.empty:
        return pd.DataFrame()
    frames = []
    for label, subset in (("is", ok[ok["date"] < split]), ("oos", ok[ok["date"] >= split])):
        if subset.empty:
            continue
        stats = subset.groupby(KEY, dropna=False).apply(_stats, include_groups=False).reset_index()
        stats = stats.rename(columns={column: f"{label}_{column}" for column in stats.columns
                                      if column not in KEY})
        frames.append(stats)
    if not frames:
        return pd.DataFrame()
    summary = frames[0]
    for extra in frames[1:]:
        summary = summary.merge(extra, on=KEY, how="outer")
    full = ok.groupby(KEY, dropna=False).apply(_stats, include_groups=False).reset_index()
    return summary.merge(full, on=KEY, how="left")


def marginals(ok: pd.DataFrame) -> dict[str, pd.DataFrame]:
    out = {}
    for column in ("family", "short_f", "wing_f", "entry_label", "target", "stop_mult"):
        grouped = ok.groupby(column).apply(_stats, include_groups=False).reset_index()
        out[column] = grouped.sort_values("avg_r", ascending=False)
    out["family_symbol"] = (
        ok.groupby(["family", "symbol"]).apply(_stats, include_groups=False).reset_index()
        .sort_values(["family", "avg_r"], ascending=[True, False])
    )
    return out


def per_symbol(ok: pd.DataFrame) -> pd.DataFrame:
    stats = ok.groupby(["symbol"] + KEY, dropna=False).apply(_stats, include_groups=False).reset_index()
    return stats[stats["n"] >= 4].sort_values(["symbol", "avg_r"], ascending=[True, False])


def _select_ranked(summary: pd.DataFrame, min_is: int, min_oos: int) -> pd.DataFrame:
    if summary.empty:
        return summary
    for column, fill in (("is_n", 0), ("oos_n", 0), ("is_avg_r", -1.0),
                         ("oos_avg_r", -1.0), ("oos_net_pnl", 0.0)):
        if column not in summary.columns:
            summary[column] = fill
    candidates = summary[
        (summary["is_n"].fillna(0) >= min_is)
        & (summary["oos_n"].fillna(0) >= min_oos)
        & (summary["is_avg_r"].fillna(-1) > 0)
        & (summary["oos_avg_r"].fillna(-1) > 0)
    ].copy()
    if candidates.empty:
        candidates = summary[
            (summary["is_n"].fillna(0) >= 1)
            & (summary["oos_n"].fillna(0) >= 1)
            & (summary["is_avg_r"].fillna(-1) > 0)
        ].copy()
    return candidates.sort_values(["oos_avg_r", "oos_net_pnl"], ascending=False)


def _fmt_table(frame: pd.DataFrame, columns: list[str], limit: int = 10) -> str:
    if frame.empty:
        return "_none_"
    shown = frame.head(limit)[columns].copy()
    for column in shown.columns:
        if shown[column].dtype.kind == "f":
            shown[column] = shown[column].round(2)
    header = "| " + " | ".join(str(column) for column in columns) + " |"
    rule = "|" + "---|" * len(columns)
    rows = [
        "| " + " | ".join(str(value) for value in row) + " |"
        for row in shown.itertuples(index=False)
    ]
    return "\n".join([header, rule, *rows])


def render_report(
    summary: pd.DataFrame,
    trades: pd.DataFrame,
    excluded: list[tuple[str, str, str]],
    skips: dict[str, int],
    split: str,
    dates: list[str],
) -> str:
    ok = trades[trades["status"] == "ok"]
    ranked = _select_ranked(summary, 6, 5)
    lines = [
        "# Strategy lab report",
        "",
        f"Window: {dates[0]}..{dates[-1]} | in-sample < {split} | out-of-sample >= {split}",
        f"Trades simulated (one lot): {len(ok)} completed, {len(trades) - len(ok)} skipped",
        "",
        "## Excluded day/symbols",
    ]
    if excluded:
        lines += [f"- {symbol} {date}: {reason}" for symbol, date, reason in excluded]
    else:
        lines.append("- none")
    lines += [
        "",
        "## Skip counts",
        *(f"- {reason}: {count}" for reason, count in sorted(skips.items(), key=lambda item: -item[1])),
        "",
        "## Top out-of-sample configs (positive in both halves)",
        _fmt_table(ranked, [
            "family", "trend", "short_f", "wing_f", "entry_label", "target", "stop_mult",
            "is_n", "is_avg_r", "is_net_pnl", "oos_n", "oos_avg_r", "oos_net_pnl",
            "oos_win_rate", "oos_consistency", "avg_r", "worst_pnl",
        ]),
        "",
        "## All trades: parameter marginals",
    ]
    for column, frame in marginals(ok).items():
        if column == "family_symbol":
            continue
        lines += [
            f"### {column}",
            _fmt_table(frame, [column, "n", "avg_r", "net_pnl", "win_rate", "consistency"]),
            "",
        ]
    lines += ["## Family x symbol (all configs)", _fmt_table(
        marginals(ok)["family_symbol"],
        ["family", "symbol", "n", "avg_r", "net_pnl", "win_rate", "consistency"],
        limit=20,
    ), ""]
    symbols = per_symbol(ok)
    lines += ["## Best configs per symbol (full sample, n>=4, indicative only)"]
    for symbol, frame in symbols.groupby("symbol"):
        lines += [
            f"### {symbol}",
            _fmt_table(frame, [
                "family", "trend", "short_f", "wing_f", "entry_label", "target", "stop_mult",
                "n", "avg_r", "net_pnl", "win_rate", "consistency", "worst_pnl",
            ], limit=5),
            "",
        ]
    lines += [
        "## Caveats",
        "- One lot per trade, no SPAN/margin or capital constraint, no directional gates.",
        "- Fills at touch (sell bid / buy ask), 30s chain snapshots; LTP fallback on exits only.",
        f"- {len(dates)} sessions; out-of-sample is {sum(1 for d in dates if d >= split)} of them.",
        "  Treat exact cells as noise; prefer parameter regions that hold across neighbours",
        "  and days.",
        "",
    ]
    return "\n".join(lines)


def run(
    data_root: Path | str,
    symbols: list[str],
    dates: list[str],
    split: str,
    out_dir: Path | str,
) -> str:
    all_results: list[TradeResult] = []
    excluded: list[tuple[str, str, str]] = []
    skip_totals: dict[str, int] = {}
    grid = configs()
    for date in dates:
        for symbol in symbols:
            try:
                day = load_day(data_root, date, symbol)
                book = DayBook.from_day(day)
            except MissingCaptureError as exc:
                excluded.append((symbol, date, f"missing_capture: {exc}"))
                continue
            gate = day_gate(book)
            if gate:
                excluded.append((symbol, date, gate))
                continue
            results, skips = run_day(book, grid)
            all_results.extend(results)
            for reason, count in skips.items():
                skip_totals[reason] = skip_totals.get(reason, 0) + count
            print(f"{date} {symbol}: {len(book)} snapshots, "
                  f"{sum(r.status == 'ok' for r in results)}/{len(results)} trades")
    trades = pd.DataFrame([result.__dict__ for result in all_results])
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    if trades.empty:
        raise SystemExit("no trades simulated")
    trades.to_csv(out / "trades.csv", index=False)
    ok = trades[trades["status"] == "ok"]
    summary = summarise(trades, split)
    summary.to_csv(out / "summary.csv", index=False)
    per_symbol(ok).to_csv(out / "per_symbol.csv", index=False)
    report = render_report(summary, trades, excluded, skip_totals, split, dates)
    (out / "report.md").write_text(report)
    print(report)
    return report
