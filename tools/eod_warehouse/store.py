"""Parquet store: one file per dataset per day + manifest/coverage helpers."""
from __future__ import annotations

import json
import os
from datetime import datetime
from pathlib import Path

import pandas as pd

DEFAULT_ROOT = Path(os.environ.get("EOD_WAREHOUSE_ROOT", "data/eod_warehouse"))
DATASETS = ("options", "indices", "sector_indices")


def _root(root=None) -> Path:
    return Path(root) if root else DEFAULT_ROOT


def day_path(dataset: str, date_str: str, root=None) -> Path:
    return _root(root) / dataset / f"{date_str}.parquet"


def write_dataset(dataset: str, date_str: str, df: pd.DataFrame, root=None) -> Path:
    path = day_path(dataset, date_str, root)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".parquet.tmp")
    df.to_parquet(tmp, index=False)
    tmp.replace(path)
    _update_manifest(dataset, date_str, int(len(df)), root)
    return path


def _update_manifest(dataset: str, date_str: str, rows: int, root=None) -> None:
    manifest_path = _root(root) / "manifest.json"
    manifest_path.parent.mkdir(parents=True, exist_ok=True)
    manifest = {}
    if manifest_path.exists():
        try:
            manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        except json.JSONDecodeError:
            manifest = {}
    ds = manifest.setdefault("datasets", {}).setdefault(dataset, {})
    ds.setdefault("days", {})[date_str] = rows
    dates = sorted(ds["days"])
    ds["first"], ds["last"], ds["days_count"] = dates[0], dates[-1], len(dates)
    ds["rows_total"] = int(sum(ds["days"].values()))
    manifest["updated_at"] = datetime.now().isoformat(timespec="seconds")
    tmp = manifest_path.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(manifest, indent=1), encoding="utf-8")
    tmp.replace(manifest_path)


def has_day(dataset: str, date_str: str, root=None) -> bool:
    return day_path(dataset, date_str, root).exists()


def load_dataset(dataset: str, root=None, start: str | None = None,
                 end: str | None = None) -> pd.DataFrame:
    folder = _root(root) / dataset
    files = sorted(folder.glob("*.parquet")) if folder.exists() else []
    if not files:
        return pd.DataFrame()
    if start or end:
        files = [f for f in files
                 if (not start or f.stem >= start[:10]) and (not end or f.stem <= end[:10])]
    frames = [pd.read_parquet(f) for f in files]
    df = pd.concat(frames, ignore_index=True) if frames else pd.DataFrame()
    if "date" in df.columns and not df.empty:
        if start:
            df = df[df["date"] >= start[:10]]
        if end:
            df = df[df["date"] <= end[:10]]
        df = df.sort_values(["date"] + [c for c in ("symbol", "expiry", "strike", "option_type") if c in df.columns])
    return df.reset_index(drop=True)


def coverage(root=None) -> dict:
    out = {}
    for dataset in DATASETS:
        folder = _root(root) / dataset
        dates = sorted(p.stem for p in folder.glob("*.parquet")) if folder.exists() else []
        out[dataset] = {
            "days": len(dates),
            "first": dates[0] if dates else None,
            "last": dates[-1] if dates else None,
        }
    return out
