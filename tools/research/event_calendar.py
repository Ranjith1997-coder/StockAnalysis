"""Build data/events_2019_2026.csv mapped to NSE warehouse trading sessions."""
from __future__ import annotations
import re
import sys
from datetime import date, datetime, time
from zoneinfo import ZoneInfo
import pandas as pd

IST = ZoneInfo("Asia/Kolkata"); ET = ZoneInfo("America/New_York")
W = {"Election Result": 4.0, "Election Exit Poll": 2.5, "Union Budget": 2.5,
     "RBI MPC": 1.2, "US FOMC": 1.2, "US CPI": 1.0}
BUDGET = "2019-02-01 2019-07-05 2020-02-01 2021-02-01 2022-02-01 2023-02-01 2024-02-01 2024-07-23 2025-02-01 2026-02-01".split()
ELECT = [("Election Exit Poll", "2019-05-19 18:30"), ("Election Result", "2019-05-23 08:00"),
         ("Election Exit Poll", "2024-06-01 18:30"), ("Election Result", "2024-06-04 08:00")]
RBI = ("2019-02-07 2019-04-04 2019-06-06 2019-08-07 2019-10-04 2019-12-05 "
       "2020-02-06 2020-03-27 2020-05-22 2020-08-06 2020-10-09 2020-12-04 "
       "2021-02-05 2021-04-07 2021-06-04 2021-08-06 2021-10-08 2021-12-08 "
       "2022-02-10 2022-04-08 2022-06-08 2022-08-05 2022-09-30 2022-12-07 "
       "2023-02-08 2023-04-06 2023-06-08 2023-08-10 2023-10-06 2023-12-08 "
       "2024-02-08 2024-04-05 2024-06-07 2024-08-08 2024-10-09 2024-12-06 "
       "2025-02-07 2025-04-09 2025-06-06 2025-08-06 2025-10-01 2025-12-05 "
       "2026-02-06 2026-04-08 2026-06-05 2026-08-05 2026-10-07 2026-12-04").split()
FOMC = ("2019-01-30 2019-03-20 2019-05-01 2019-06-19 2019-07-31 2019-09-18 2019-10-30 2019-12-11 "
        "2020-01-29 2020-04-29 2020-06-10 2020-07-29 2020-09-16 2020-11-05 2020-12-16 "
        "2021-01-27 2021-03-17 2021-04-28 2021-06-16 2021-07-28 2021-09-22 2021-11-03 2021-12-15 "
        "2022-01-26 2022-03-16 2022-05-04 2022-06-15 2022-07-27 2022-09-21 2022-11-02 2022-12-14 "
        "2023-02-01 2023-03-22 2023-05-03 2023-06-14 2023-07-26 2023-09-20 2023-11-01 2023-12-13 "
        "2024-01-31 2024-03-20 2024-05-01 2024-06-12 2024-07-31 2024-09-18 2024-11-07 2024-12-18 "
        "2025-01-29 2025-03-19 2025-05-07 2025-06-18 2025-07-30 2025-09-17 2025-10-29 2025-12-10 "
        "2026-01-28 2026-03-18 2026-04-29 2026-06-17 2026-07-29 2026-09-16 2026-10-28 2026-12-09").split()
CPI_DATES = """2019-01-11 2019-02-13 2019-03-12 2019-04-10 2019-05-10 2019-06-12 2019-07-11 2019-08-13 2019-09-12 2019-10-10 2019-11-13 2019-12-11
2020-01-14 2020-02-13 2020-03-11 2020-04-10 2020-05-12 2020-06-10 2020-07-14 2020-08-12 2020-09-11 2020-10-13 2020-11-12 2020-12-10
2021-01-13 2021-02-10 2021-03-10 2021-04-13 2021-05-12 2021-06-10 2021-07-13 2021-08-11 2021-09-14 2021-10-13 2021-11-10 2021-12-10
2022-01-12 2022-02-10 2022-03-10 2022-04-12 2022-05-11 2022-06-10 2022-07-13 2022-08-10 2022-09-13 2022-10-13 2022-11-10 2022-12-13
2023-01-12 2023-02-14 2023-03-14 2023-04-12 2023-05-10 2023-06-13 2023-07-12 2023-08-10 2023-09-13 2023-10-12 2023-11-14 2023-12-12
2024-01-11 2024-02-13 2024-03-12 2024-04-10 2024-05-15 2024-06-12 2024-07-11 2024-08-14 2024-09-11 2024-10-10 2024-11-13 2024-12-11
2025-01-15 2025-02-12 2025-03-12 2025-04-10 2025-05-13 2025-06-11 2025-07-15 2025-08-12 2025-09-11 2025-10-24 2025-12-18
2026-01-13 2026-02-13 2026-03-11 2026-04-10 2026-05-12 2026-06-10 2026-07-14 2026-08-12 2026-09-11 2026-10-14 2026-11-10 2026-12-10""".split()
CPI26 = "2026-01-13 2026-02-13 2026-03-11 2026-04-10 2026-05-12 2026-06-10 2026-07-14 2026-08-12 2026-09-11 2026-10-14 2026-11-10 2026-12-10".split()


def fetch_bls_cpi():
    import requests
    hdr = {"User-Agent": "Mozilla/5.0 (research-calendar-audit/1.0)"}
    out = []
    rx = re.compile(r"(Monday|Tuesday|Wednesday|Thursday|Friday),\s+([A-Za-z]+\s+\d{1,2},\s+\d{4})\s*\|?\s*08:30\s*AM\s*\|?\s*Consumer Price Index for\s+([A-Za-z]+\s+\d{4})", re.I)
    for yr in range(2019, 2026):
        url = f"https://www.bls.gov/schedule/{yr}/home.htm"
        resp = requests.get(url, headers=hdr, timeout=20); resp.raise_for_status()
        txt = re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", resp.text))
        hits = rx.findall(txt)
        if len(hits) < 10:
            raise RuntimeError(f"BLS parse failed {url}: {len(hits)} hits")
        for _, dt_str, ref in hits:
            dt = datetime.strptime(dt_str.strip(), "%B %d, %Y").date()
            if dt.year == 2025 and dt.month == 11:
                continue
            out.append((dt.isoformat(), f"US CPI ({ref})"))
    out += [(d, "US CPI (Official BLS 2026)") for d in CPI26]
    return sorted(set(out))


def et_to_ist(day: str, hm):
    return datetime.combine(date.fromisoformat(day), time(*hm), tzinfo=ET).astimezone(IST)


def map_reaction(dt_ist: datetime, nse_dates):
    for d in nse_dates:
        if datetime.combine(d, time(15, 30), tzinfo=IST) > dt_ist:
            return d.isoformat()
    raise ValueError(f"no session after {dt_ist}")


def build(nse_dates: list[date], out_path="data/events_2019_2026.csv"):
    nse = sorted(set(nse_dates)); cutoff = datetime.combine(date(2026, 12, 18), time(15, 30), tzinfo=IST)
    rows = []
    for d in BUDGET:
        rows.append(("Union Budget", datetime.combine(date.fromisoformat(d), time(11, 0), tzinfo=IST), "scheduled"))
    for typ, s in ELECT:
        rows.append((typ, datetime.strptime(s, "%Y-%m-%d %H:%M").replace(tzinfo=IST), "exit poll/result"))
    for d in RBI:
        rows.append(("RBI MPC", datetime.combine(date.fromisoformat(d), time(10, 0), tzinfo=IST), "scheduled MPC"))
    for d in FOMC:
        rows.append(("US FOMC", et_to_ist(d, (14, 0)), "14:00 ET"))
    cpi = [(d, "US CPI") for d in CPI_DATES]
    for d, note in cpi:
        rows.append(("US CPI", et_to_ist(d, (8, 30)), note))
    recs = []
    for typ, dt_ist, note in sorted(rows, key=lambda x: x[1]):
        if dt_ist < datetime(2019, 1, 1, tzinfo=IST) or dt_ist > cutoff:
            continue
        recs.append({"event_type": typ, "announce_datetime_ist": dt_ist.strftime("%Y-%m-%d %H:%M"),
                     "reaction_date_ist": map_reaction(dt_ist, nse), "weight_prior": W[typ], "note": note})
    df = pd.DataFrame(recs); df.to_csv(out_path, index=False); return df


if __name__ == "__main__":
    sys.path.insert(0, ".")
    from tools.eod_warehouse.store import load_dataset
    o = load_dataset("options"); idx = load_dataset("indices")
    common = set(o["date"].unique()) & set(idx["date"].unique())
    nse_dates = sorted({pd.Timestamp(d).date() for d in common})
    df = build(nse_dates)
    print("rows", len(df), df.event_type.value_counts().to_dict())
    print("reaction dates subset of warehouse:", set(df.reaction_date_ist).issubset({d.isoformat() for d in nse_dates}))
    print(df.groupby("event_type").reaction_date_ist.agg(["min", "max"]).to_string())
