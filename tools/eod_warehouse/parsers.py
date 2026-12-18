"""Normalise NSE F&O bhavcopy (UDIFF and legacy) and index-close CSVs.

UDIFF (from 2024-01 in the archive) is the primary format; the legacy column
layout is parsed too so older downloads (where available) share one schema.
Only index underlyings (NIFTY, BANKNIFTY, FINNIFTY, MIDCPNIFTY, NIFTYNXT50)
are kept: the warehouse is for index-options research.
"""
from __future__ import annotations

import io

import pandas as pd

INDEX_SYMBOLS = ("NIFTY", "BANKNIFTY", "FINNIFTY", "MIDCPNIFTY", "NIFTYNXT50", "SENSEX")
INDEX_CLOSE_NAMES = {
    "Nifty 50": "NIFTY",
    "Nifty Bank": "BANKNIFTY",
    "India VIX": "INDIAVIX",
    "Nifty Next 50": "NIFTYNXT50",
    "Nifty Financial Services": "FINNIFTY",
    "Nifty Midcap Select": "MIDCPNIFTY",
}
OPTION_COLUMNS = [
    "date", "symbol", "expiry", "strike", "option_type", "instrument",
    "open", "high", "low", "close", "last", "prev_close", "underlying", "settle",
    "oi", "oi_change", "volume", "turnover", "trades", "lot_size",
]
INDEX_COLUMNS = [
    "date", "symbol", "index_name", "open", "high", "low", "close",
    "points_change", "change_pct", "pe", "pb", "div_yield",
]
SECTOR_INDEX_MAP = {
    "Nifty Auto": ("AUTO", "Auto"),
    "Nifty Bank": ("BANKNIFTY", "Bank"),
    "Nifty Capital Goods": ("CAPITAL_GOODS", "Capital Goods"),
    "Nifty Capital Markets": ("CAPITAL_MARKETS", "Capital Markets"),
    "Nifty Cement": ("CEMENT", "Cement"),
    "Nifty Chemicals": ("CHEMICALS", "Chemicals"),
    "Nifty Commodities": ("COMMODITIES", "Commodities"),
    "Nifty Construction": ("CONSTRUCTION", "Construction"),
    "Nifty Consumer Durables": ("CONSUMER_DURABLES", "Consumer Durables"),
    "Nifty India Consumption": ("CONSUMPTION", "Consumption"),
    "Nifty India Defence": ("DEFENCE", "Defence"),
    "Nifty Energy": ("ENERGY", "Energy"),
    "Nifty FMCG": ("FMCG", "FMCG"),
    "Nifty Financial Services": ("FINANCIAL_SERVICES", "Financial Services"),
    "Nifty PSU Bank": ("PSU_BANK", "PSU Bank"),
    "Nifty Private Bank": ("PVT_BANK", "Private Bank"),
    "Nifty Healthcare Index": ("HEALTHCARE", "Healthcare"),
    "Nifty Hospitals": ("HOSPITALS", "Hospitals"),
    "Nifty Infrastructure": ("INFRA", "Infrastructure"),
    "Nifty IT": ("IT", "IT"),
    "Nifty Media": ("MEDIA", "Media"),
    "Nifty Metal": ("METAL", "Metal"),
    "Nifty Midcap 150": ("MIDCAP", "Midcap 150"),
    "Nifty Oil & Gas": ("OIL_GAS", "Oil & Gas"),
    "Nifty Pharma": ("PHARMA", "Pharma"),
    "Nifty Power": ("POWER", "Power"),
    "Nifty Realty": ("REALTY", "Realty"),
    "Nifty Retail": ("RETAIL", "Retail"),
    "Nifty Services Sector": ("SERVICES", "Services"),
    "Nifty Telecommunications": ("TELECOM", "Telecom"),
    "Nifty Transportation & Logistics": ("TRANSPORT", "Transport & Logistics"),
    "Nifty India Railways PSU": ("RAILWAYS", "Railways PSU"),
    "Nifty Insurance": ("INSURANCE", "Insurance"),
    "Nifty NBFC": ("NBFC", "NBFC"),
    "Nifty India Digital": ("DIGITAL", "Digital"),
    "Nifty EV & New Age Automotive": ("EV", "EV & Auto"),
}
BENCHMARK_INDEX_MAP = {
    "Nifty 50": ("NIFTY", "Nifty 50"),
    "Nifty 100": ("NIFTY100", "Nifty 100"),
    "Nifty 200": ("NIFTY200", "Nifty 200"),
    "Nifty 500": ("NIFTY500", "Nifty 500"),
}
SECTOR_COLUMNS = [
    "date", "symbol", "name", "index_name", "category", "open", "high", "low", "close",
    "points_change", "change_pct", "pe", "pb", "div_yield",
]


def _num(series) -> pd.Series:
    return pd.to_numeric(series, errors="coerce")


def _date(series, fmt: str | None = None) -> pd.Series:
    return pd.to_datetime(series, format=fmt, errors="coerce").dt.strftime("%Y-%m-%d")


def parse_fo_bhavcopy(text: str) -> pd.DataFrame:
    """Parse either UDIFF or legacy NSE F&O bhavcopy text into OPTION_COLUMNS."""
    if not text or not text.strip():
        return pd.DataFrame(columns=OPTION_COLUMNS)
    header = text.splitlines()[0]
    if "TradDt" in header or "FinInstrmTp" in header:
        return _parse_udiff(text)
    return _parse_legacy(text)


def _parse_udiff(text: str) -> pd.DataFrame:
    df = pd.read_csv(io.StringIO(text), dtype=str)
    df.columns = [c.strip() for c in df.columns]
    need = {"TckrSymb", "XpryDt", "OptnTp", "ClsPric"}
    if not need.issubset(df.columns):
        raise ValueError(f"UDIFF bhavcopy missing columns: {sorted(need - set(df.columns))}")
    df["TckrSymb"] = df["TckrSymb"].str.strip().str.upper()
    df = df[df["TckrSymb"].isin(INDEX_SYMBOLS)].copy()
    df["OptnTp"] = df["OptnTp"].fillna("").str.strip().str.upper()
    ftype = df.get("FinInstrmTp", pd.Series("", index=df.index)).fillna("").str.upper()
    is_option = df["OptnTp"].isin(["CE", "PE"])
    is_future = (~is_option) & ftype.isin(["IDF", "IF"]) if "FinInstrmTp" in df.columns else False
    df = df[is_option | is_future].copy()
    if df.empty:
        return pd.DataFrame(columns=OPTION_COLUMNS)
    fut = ~df["OptnTp"].isin(["CE", "PE"])
    out = pd.DataFrame({
        "date": _date(df["TradDt"] if "TradDt" in df.columns else df["BizDt"]),
        "symbol": df["TckrSymb"],
        "expiry": _date(df["XpryDt"]),
        "strike": _num(df["StrkPric"]),
        "option_type": df["OptnTp"].where(~fut, "FUT"),
        "instrument": pd.Series(fut.map({True: "FUT", False: "OPT"}), index=df.index),
        "open": _num(df["OpnPric"]),
        "high": _num(df["HghPric"]),
        "low": _num(df["LwPric"]),
        "close": _num(df["ClsPric"]),
        "last": _num(df["LastPric"]),
        "prev_close": _num(df["PrvsClsgPric"]),
        "underlying": _num(df["UndrlygPric"]),
        "settle": _num(df["SttlmPric"]),
        "oi": _num(df["OpnIntrst"]),
        "oi_change": _num(df["ChngInOpnIntrst"]),
        "volume": _num(df["TtlTradgVol"]),
        "turnover": _num(df["TtlTrfVal"]),
        "trades": _num(df["TtlNbOfTxsExctd"]),
        "lot_size": _num(df["NewBrdLotQty"]) if "NewBrdLotQty" in df.columns else pd.NA,
    })
    return out.sort_values(["date", "symbol", "expiry", "strike", "option_type"]).reset_index(drop=True)


def _parse_legacy(text: str) -> pd.DataFrame:
    df = pd.read_csv(io.StringIO(text), dtype=str)
    df.columns = [c.strip().upper() for c in df.columns]
    if "SYMBOL" not in df.columns:
        raise ValueError("unrecognised F&O bhavcopy format")
    df["SYMBOL"] = df["SYMBOL"].str.strip().str.upper()
    df = df[df["SYMBOL"].isin(INDEX_SYMBOLS)].copy()
    if "INSTRUMENT" in df.columns:
        df = df[~df["INSTRUMENT"].str.upper().str.startswith("FUTSTK")].copy()
    opt_col = next((c for c in ("OPTION_TYP", "OPTION_TY", "OPTION_TYPE") if c in df.columns),
                   None)
    opt = (df[opt_col] if opt_col else pd.Series("", index=df.index)).fillna("").str.upper()
    is_opt = opt.isin(["CE", "PE"])
    instr = df.get("INSTRUMENT", pd.Series("", index=df.index)).fillna("").str.upper()
    is_fut = (~is_opt) & instr.str.startswith("FUTIDX")
    df = df[is_opt | is_fut].copy()
    if df.empty:
        return pd.DataFrame(columns=OPTION_COLUMNS)
    opt = opt.loc[df.index]
    fut = ~opt.isin(["CE", "PE"])
    out = pd.DataFrame({
        "date": _date(df.get("TIMESTAMP", df.get("EXPIRY_DT")), "%d-%b-%Y"),
        "symbol": df["SYMBOL"],
        "expiry": _date(df["EXPIRY_DT"], "%d-%b-%Y"),
        "strike": _num(df["STRIKE_PR"]),
        "option_type": opt.where(~fut, "FUT"),
        "instrument": pd.Series(fut.map({True: "FUT", False: "OPT"}), index=df.index),
        "open": _num(df["OPEN"]),
        "high": _num(df["HIGH"]),
        "low": _num(df["LOW"]),
        "close": _num(df["CLOSE"]),
        "last": _num(df.get("LAST", df["CLOSE"])),
        "prev_close": _num(df.get("PREV_CLOSE", df["CLOSE"])),
        "underlying": _num(df.get("UNDERLYING_VALUE", pd.Series(float("nan"), index=df.index))),
        "settle": _num(df.get("SETTLE_PR", df["CLOSE"])),
        "oi": _num(df.get("OPEN_INT", df.get("OPEN_INTEREST", pd.Series(float("nan"), index=df.index)))),
        "oi_change": _num(df.get("CHG_IN_OI", df.get("CHANGE_IN_OI", pd.Series(float("nan"), index=df.index)))),
        "volume": _num(df.get("CONTRACTS", df.get("NO_OF_CONTRACTS", pd.Series(float("nan"), index=df.index)))),
        "turnover": _num(df["VAL_INLAKH"]) * 1e5 if "VAL_INLAKH" in df.columns
                    else pd.Series(float("nan"), index=df.index),
        "trades": pd.Series(float("nan"), index=df.index),
        "lot_size": pd.Series(float("nan"), index=df.index),
    })
    return out.sort_values(["date", "symbol", "expiry", "strike", "option_type"]).reset_index(drop=True)


def parse_ind_close(text: str) -> pd.DataFrame:
    """NSE ind_close_all CSV -> one row per tracked index per day."""
    if not text or not text.strip():
        return pd.DataFrame(columns=INDEX_COLUMNS)
    df = pd.read_csv(io.StringIO(text), dtype=str)
    df.columns = [c.strip() for c in df.columns]
    if "Index Name" not in df.columns or "Index Date" not in df.columns:
        raise ValueError("unrecognised index-close CSV")
    df["Index Name"] = df["Index Name"].str.strip()
    df = df[df["Index Name"].isin(INDEX_CLOSE_NAMES)].copy()
    if df.empty:
        return pd.DataFrame(columns=INDEX_COLUMNS)
    out = pd.DataFrame({
        "date": _date(df["Index Date"], "%d-%m-%Y"),
        "symbol": df["Index Name"].map(INDEX_CLOSE_NAMES),
        "index_name": df["Index Name"],
        "open": _num(df.get("Open Index Value")),
        "high": _num(df.get("High Index Value")),
        "low": _num(df.get("Low Index Value")),
        "close": _num(df.get("Closing Index Value")),
        "points_change": _num(df.get("Points Change")),
        "change_pct": _num(df.get("Change(%)")),
        "pe": _num(df.get("P/E")),
        "pb": _num(df.get("P/B")),
        "div_yield": _num(df.get("Div Yield")),
    })
    return out.sort_values(["date", "symbol"]).reset_index(drop=True)


def parse_sector_indices(text: str) -> pd.DataFrame:
    """NSE ind_close_all CSV -> curated sector + benchmark index rows for RRG."""
    if not text or not text.strip():
        return pd.DataFrame(columns=SECTOR_COLUMNS)
    df = pd.read_csv(io.StringIO(text), dtype=str)
    df.columns = [c.strip() for c in df.columns]
    if "Index Name" not in df.columns or "Index Date" not in df.columns:
        raise ValueError("unrecognised index-close CSV")
    df["Index Name"] = df["Index Name"].str.strip()
    names = set(SECTOR_INDEX_MAP) | set(BENCHMARK_INDEX_MAP)
    df = df[df["Index Name"].isin(names)].copy()
    if df.empty:
        return pd.DataFrame(columns=SECTOR_COLUMNS)
    symbols, labels, categories = [], [], []
    for name in df["Index Name"]:
        if name in SECTOR_INDEX_MAP:
            sym, label = SECTOR_INDEX_MAP[name]
            symbols.append(sym)
            labels.append(label)
            categories.append("sector")
        else:
            sym, label = BENCHMARK_INDEX_MAP[name]
            symbols.append(sym)
            labels.append(label)
            categories.append("benchmark")
    out = pd.DataFrame({
        "date": _date(df["Index Date"], "%d-%m-%Y"),
        "symbol": symbols,
        "name": labels,
        "index_name": df["Index Name"].to_numpy(),
        "category": categories,
        "open": _num(df.get("Open Index Value")),
        "high": _num(df.get("High Index Value")),
        "low": _num(df.get("Low Index Value")),
        "close": _num(df.get("Closing Index Value")),
        "points_change": _num(df.get("Points Change")),
        "change_pct": _num(df.get("Change(%)")),
        "pe": _num(df.get("P/E")),
        "pb": _num(df.get("P/B")),
        "div_yield": _num(df.get("Div Yield")),
    })
    return out.sort_values(["date", "symbol"]).reset_index(drop=True)


PARTICIPANT_COLUMNS = [
    "date", "participant", "future_index_long", "future_index_short",
    "future_stock_long", "future_stock_short", "option_index_call_long",
    "option_index_put_long", "option_index_call_short", "option_index_put_short",
    "option_stock_call_long", "option_stock_put_long", "option_stock_call_short",
    "option_stock_put_short", "total_long", "total_short",
]


def parse_participant_oi(text: str, date_str: str) -> pd.DataFrame:
    """NSE nsccl fao_participant_oi_DDMMYYYY.csv (banner line + header + 5 rows).

    Values are numbers of contracts per Client/DII/FII/Pro/Total.
    """
    if not text or not text.strip():
        return pd.DataFrame(columns=PARTICIPANT_COLUMNS)
    lines = text.splitlines()
    hdr_idx = next((i for i, ln in enumerate(lines) if "Client Type" in ln), None)
    if hdr_idx is None:
        raise ValueError("participant OI file: header 'Client Type' not found")
    import io as _io
    df = pd.read_csv(_io.StringIO("\n".join(lines[hdr_idx:])), dtype=str)
    df.columns = [c.replace('"', "").strip() for c in df.columns]
    df["Client Type"] = df["Client Type"].str.replace('"', "").str.strip()
    df = df[df["Client Type"].isin(["Client", "DII", "FII", "Pro", "Total"])].copy()
    rename = {
        "Client Type": "participant", "Future Index Long": "future_index_long",
        "Future Index Short": "future_index_short", "Future Stock Long": "future_stock_long",
        "Future Stock Short": "future_stock_short", "Option Index Call Long": "option_index_call_long",
        "Option Index Put Long": "option_index_put_long", "Option Index Call Short": "option_index_call_short",
        "Option Index Put Short": "option_index_put_short", "Option Stock Call Long": "option_stock_call_long",
        "Option Stock Put Long": "option_stock_put_long", "Option Stock Call Short": "option_stock_call_short",
        "Option Stock Put Short": "option_stock_put_short", "Total Long": "total_long",
        "Total Short": "total_short",
    }
    df = df.rename(columns=rename)
    df["date"] = date_str
    for col in PARTICIPANT_COLUMNS[2:]:
        if col in df.columns:
            df[col] = pd.to_numeric(df[col].str.replace(",", ""), errors="coerce")
    keep = [c for c in PARTICIPANT_COLUMNS if c in df.columns]
    return df[keep].reset_index(drop=True)
