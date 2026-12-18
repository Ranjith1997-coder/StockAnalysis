"""DAT-5: UDIFF/legacy bhavcopy + index-close parsers, store, idempotent backfill."""
from __future__ import annotations

import io
import zipfile

from tools.eod_warehouse.backfill import backfill
from tools.eod_warehouse.parsers import parse_fo_bhavcopy, parse_ind_close, parse_sector_indices
from tools.eod_warehouse.store import coverage, has_day, load_dataset, write_dataset

UDIFF = """TradDt,BizDt,Sgmt,Src,FinInstrmTp,FinInstrmId,ISIN,TckrSymb,SctySrs,XpryDt,FininstrmActlXpryDt,StrkPric,OptnTp,FinInstrmNm,OpnPric,HghPric,LwPric,ClsPric,LastPric,PrvsClsgPric,UndrlygPric,SttlmPric,OpnIntrst,ChngInOpnIntrst,TtlTradgVol,TtlTrfVal,TtlNbOfTxsExctd,SsnId,NewBrdLotQty,Rmks,Rsvd01,Rsvd02,Rsvd03,Rsvd04
2024-01-02,2024-01-02,FO,NSE,IDO,39318,,NIFTY,,2024-01-11,2024-01-11,19500.00,PE,NIFTY2411119500PE,1.80,3.55,1.80,2.55,2.50,2.90,21665.80,2.55,93100,18400,2156,2102372975.00,450,F1,50,,,,,
2024-01-02,2024-01-02,FO,NSE,IDO,56571,,BANKNIFTY,,2024-01-25,2024-01-25,47500.00,CE,BANKNIFTY24JAN47500CE,96.00,125.20,80.00,98.35,98.25,87.10,48000.00,98.35,978950,-3500,16678,17680581782.50,7249,F1,15,,,,,
2024-01-02,2024-01-02,FO,NSE,IDF,70001,,NIFTY,,2024-01-25,2024-01-25,0.00,,NIFTY24JANFUT,21650.00,21700.00,21500.00,21665.80,21660.00,21500.00,21665.80,21665.80,120000,5000,9000,1990000000.00,8000,F1,50,,,,,
2024-01-02,2024-01-02,FO,NSE,STO,114864,,ESCORTS,,2024-01-25,2024-01-25,3150.00,CE,ESCORTS24JAN3150CE,50.15,50.15,26.45,29.85,28.85,50.65,2887.65,29.85,31075,3850,197,172507458.75,147,F1,275,,,,,
"""

LEGACY = """INSTRUMENT,SYMBOL,EXPIRY_DT,STRIKE_PR,OPTION_TY,OPEN,HIGH,LOW,CLOSE,SETTLE_PR,CONTRACTS,OPEN_INT,CHG_IN_OI,TIMESTAMP
OPTIDX,NIFTY,25-Jan-2024,21000,CE,100.0,120.0,90.0,110.5,111.0,500,1000,50,25-Jan-2024
FUTIDX,NIFTY,25-Jan-2024,0,,21600.0,21700.0,21500.0,21650.0,21650.0,9000,120000,5000,25-Jan-2024
FUTSTK,RELIANCE,25-Jan-2024,0,,2500.0,2520.0,2490.0,2510.0,2510.0,1000,50000,100,25-Jan-2024
"""

IND_CLOSE = """Index Name,Index Date,Open Index Value,High Index Value,Low Index Value,Closing Index Value,Points Change,Change(%),Volume,Turnover (Rs. Cr.),P/E,P/B,Div Yield
Nifty 50,02-01-2026,26155.1,26340,26118.4,26328.55,182.0,.7,357547806,23770.13,22.92,3.58,1.28
Nifty Bank,02-01-2026,57000.0,57200.0,56900.0,57100.5,55.0,.1,12345,9000.0,15.0,2.5,.9
India VIX,02-01-2026,13.2,13.8,13.0,13.5,.2,1.5,,,0,0,0
Nifty IT,02-01-2026,35000,35200,34900,35100,100,0.3,1000,100,30,7,1.2
"""


def test_udiff_parser_filters_index_derivatives():
    df = parse_fo_bhavcopy(UDIFF)
    assert len(df) == 3                                   # ESCORTS stock option dropped
    assert set(df["symbol"]) == {"NIFTY", "BANKNIFTY"}
    nifty_pe = df[(df["symbol"] == "NIFTY") & (df["option_type"] == "PE")].iloc[0]
    assert nifty_pe["expiry"] == "2024-01-11"
    assert nifty_pe["strike"] == 19500.0 and nifty_pe["settle"] == 2.55
    assert nifty_pe["oi"] == 93100 and nifty_pe["oi_change"] == 18400
    assert nifty_pe["lot_size"] == 50
    fut = df[df["instrument"] == "FUT"].iloc[0]
    assert fut["option_type"] == "FUT" and fut["symbol"] == "NIFTY"


def test_legacy_option_typ_column_is_supported():
    text = LEGACY.replace("OPTION_TY,", "OPTION_TYP,").replace(",CE,", ",CE,")
    df = parse_fo_bhavcopy(text)
    assert "CE" in set(df["option_type"]) and len(df) == 2


def test_legacy_parser_normalises_dates_and_filters_stock_futures():
    df = parse_fo_bhavcopy(LEGACY)
    assert len(df) == 2                                   # FUTSTK dropped, FUTIDX kept
    opt = df[df["option_type"] == "CE"].iloc[0]
    assert opt["date"] == "2024-01-25" and opt["expiry"] == "2024-01-25"
    assert opt["close"] == 110.5 and opt["settle"] == 111.0
    assert set(df["instrument"]) == {"OPT", "FUT"}


def test_index_close_parser_maps_symbols_and_dates():
    df = parse_ind_close(IND_CLOSE)
    assert pd_symbols(df) == {"NIFTY", "BANKNIFTY", "INDIAVIX"}   # Nifty IT dropped
    vix = df[df["symbol"] == "INDIAVIX"].iloc[0]
    assert vix["date"] == "2026-01-02" and vix["close"] == 13.5
    nifty = df[df["symbol"] == "NIFTY"].iloc[0]
    assert nifty["close"] == 26328.55 and nifty["pe"] == 22.92


def pd_symbols(df):
    return set(df["symbol"])


def test_sector_indices_parser_keeps_mapped_sectors_and_benchmarks():
    csv = IND_CLOSE + "\n".join([
        "Nifty Auto,02-01-2026,24000,24200,23900,24100,120,0.5,1000,100,25,5,1.1",
        "Nifty India Defence,02-01-2026,8000,8100,7950,8050,60,0.75,500,50,40,8,0.5",
        "Nifty Something Unknown,02-01-2026,1,1,1,1,0,0,,,,,",
    ])
    df = parse_sector_indices(csv)
    assert set(df["symbol"]) == {"NIFTY", "BANKNIFTY", "IT", "AUTO", "DEFENCE"}
    cats = dict(zip(df["symbol"], df["category"]))
    assert cats["NIFTY"] == "benchmark"
    assert cats["AUTO"] == "sector" and cats["DEFENCE"] == "sector" and cats["BANKNIFTY"] == "sector"
    auto = df[df["symbol"] == "AUTO"].iloc[0]
    assert auto["name"] == "Auto" and auto["close"] == 24100.0 and auto["change_pct"] == 0.5


def test_backfill_sector_indices_dataset(tmp_path):
    ind_csv = (IND_CLOSE + "\nNifty Auto,02-01-2026,24000,24200,23900,24100,120,0.5,1000,100,25,5,1.1").encode()
    stats = backfill("2026-01-02", "2026-01-02", datasets=("sector_indices",), root=tmp_path,
                     fetch_ind=lambda url: ind_csv if "02012026" in url else None, pause=0.0)
    assert stats["written"]["sector_indices"] == 1
    assert has_day("sector_indices", "2026-01-02", tmp_path) is True


def test_store_sector_indices_coverage(tmp_path):
    df = parse_sector_indices(IND_CLOSE + "\nNifty Auto,02-01-2026,24000,24200,23900,24100,120,0.5,1000,100,25,5,1.1")
    write_dataset("sector_indices", "2026-01-02", df, tmp_path)
    cov = coverage(tmp_path)
    assert cov["sector_indices"] == {"days": 1, "first": "2026-01-02", "last": "2026-01-02"}


def test_store_is_idempotent_and_reports_coverage(tmp_path):
    df = parse_ind_close(IND_CLOSE)
    write_dataset("indices", "2026-01-02", df, tmp_path)
    write_dataset("indices", "2026-01-02", df, tmp_path)   # overwrite same day
    cov = coverage(tmp_path)
    assert cov["indices"] == {"days": 1, "first": "2026-01-02", "last": "2026-01-02"}
    assert len(load_dataset("indices", tmp_path)) == 3


def _zip_bytes(text: str) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("BhavCopy_NSE_FO.csv", text)
    return buf.getvalue()


def test_backfill_downloads_parses_skips_and_is_idempotent(tmp_path):
    fo_zip = _zip_bytes(UDIFF)
    ind_csv = IND_CLOSE.encode()

    def fetch_fo(url):
        # 2024-01-02 available; 2024-01-03 missing
        return fo_zip if "20240102" in url else None

    def fetch_ind(url):
        return ind_csv if "02012024" in url else None

    # Mon 2024-01-01 is a holiday (missing); Tue 02=available; Wed 03=missing; Sat 06 weekend
    stats = backfill("2024-01-01", "2024-01-06", root=tmp_path, fetch_fo=fetch_fo,
                     fetch_ind=fetch_ind, pause=0.0)
    assert stats["written"] == {"options": 1, "indices": 1}
    assert stats["missing"] == {"options": 4, "indices": 4}
    assert has_day("options", "2024-01-02", tmp_path)
    assert has_day("indices", "2024-01-02", tmp_path)
    assert len(load_dataset("options", tmp_path)) == 3

    again = backfill("2024-01-01", "2024-01-06", root=tmp_path, fetch_fo=fetch_fo,
                     fetch_ind=fetch_ind, pause=0.0)
    assert again["skipped"] == {"options": 1, "indices": 1}
    assert again["written"] == {"options": 0, "indices": 0}


def test_backfill_dry_run_touches_nothing(tmp_path):
    stats = backfill("2024-01-01", "2024-01-05", root=tmp_path, dry_run=True,
                     fetch_fo=lambda u: None, fetch_ind=lambda u: None)
    assert stats["would_write"] == {"options": 5, "indices": 5}
    assert stats["written"] == {"options": 0, "indices": 0}
    assert not (tmp_path / "options").exists()


def test_daily_covers_two_day_lookback(monkeypatch):
    from datetime import date as real_date

    from tools.eod_warehouse import daily

    captured = {}

    class _FakeDate(real_date):
        @classmethod
        def today(cls):
            return cls(2026, 12, 18)

    def fake_backfill(start, end, **kwargs):
        captured["start"], captured["end"], captured["kwargs"] = start, end, kwargs
        return {"written": {"options": 0, "indices": 0}}

    monkeypatch.setattr(daily, "date", _FakeDate)
    monkeypatch.setattr(daily, "backfill", fake_backfill)
    assert daily.main() == 0
    assert captured["start"] == real_date(2026, 12, 16)
    assert captured["end"] == real_date(2026, 12, 18)


POI = ('"Participant wise Open Interest (no. of contracts) in Equity Derivatives as on Dec 17, 2026",,,,,,,,,,,,,,\n'
       'Client Type,Future Index Long,Future Index Short,Option Index Call Long,Option Index Put Long,Option Index Call Short,Option Index Put Short,Total Long,Total Short\n'
       'Client,178968,73483,3975482,2811331,3822310,3349584,14000743,9931710\n'
       'DII,44934,28938,12410,54986,2140,1274,560011,5102541\n'
       'FII,100,200,300,400,500,600,700,800\n'
       'Pro,10,20,30,40,50,60,70,80\n'
       'Total,1000,2000,3000,4000,5000,6000,7000,8000\n')


def test_participant_oi_parser():
    from tools.eod_warehouse.parsers import parse_participant_oi
    df = parse_participant_oi(POI, "2026-12-17")
    assert len(df) == 5
    assert set(df["participant"]) == {"Client", "DII", "FII", "Pro", "Total"}
    client = df[df["participant"] == "Client"].iloc[0]
    assert client["date"] == "2026-12-17"
    assert client["option_index_call_long"] == 3975482
    assert client["option_index_put_short"] == 3349584
    assert client["total_short"] == 9931710


def test_backfill_participant_oi(tmp_path):
    from tools.eod_warehouse.store import load_dataset
    stats = backfill("2026-12-17", "2026-12-17", datasets=("participant_oi",), root=tmp_path,
                     fetch_poi=lambda url: POI.encode() if "17122026" in url else None, pause=0.0)
    assert stats["written"] == {"participant_oi": 1}
    df = load_dataset("participant_oi", tmp_path)
    assert len(df) == 5 and "option_index_call_long" in df.columns


def test_bse_source_url_is_plain_csv_and_parser_keeps_sensex():
    from datetime import date
    from tools.eod_warehouse.parsers import parse_fo_bhavcopy
    from tools.eod_warehouse.sources import bse_fo_bhavcopy_url

    url = bse_fo_bhavcopy_url(date(2026, 12, 17))
    assert url.endswith("BhavCopy_BSE_FO_0_0_0_20261217_F_0000.CSV") and ".zip" not in url
    row = UDIFF.splitlines()[1].replace(",NIFTY,", ",SENSEX,").replace(",NSE,", ",BSE,", 1)
    df = parse_fo_bhavcopy("\n".join([UDIFF.splitlines()[0], row]))
    assert list(df["symbol"]) == ["SENSEX"]


def test_backfill_bse_options_writes_sensex_only(tmp_path):
    from tools.eod_warehouse.store import load_dataset
    header = UDIFF.splitlines()[0]
    sensex_row = UDIFF.splitlines()[1].replace(",NIFTY,", ",SENSEX,").replace(",NSE,", ",BSE,", 1)
    payload = (header + "\n" + sensex_row + "\n").encode()
    stats = backfill("2024-07-08", "2024-07-08", datasets=("options_bse",), root=tmp_path,
                     fetch_bse=lambda url: payload if "20240708" in url else None, pause=0.0)
    assert stats["written"] == {"options_bse": 1}
    df = load_dataset("options_bse", tmp_path)
    assert len(df) == 1 and df.iloc[0]["symbol"] == "SENSEX"
