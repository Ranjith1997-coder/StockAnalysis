"""Structured alert payload v2 builders (analysis, composite setups, fallback)."""
from __future__ import annotations

from lib.alert_payload import build_structured

ANALYSIS = """🔥 [HIGH] NIFTYNXT50: 72679.25 🔴 (-0.16%)
Score: 122.0 | BEARISH (75.0%)
Alignment: ALL_BEARISH (+28.2 bonus)

🟢 BULLISH:
  PCR Extreme: EXTREME_LOW PCR=0.138 ✓confirmed - Excessive call buying - potential reversal up

🔴 BEARISH:
  PCR Bias: Bearish - More calls than puts PCR=0.138 [STRONG/STRENGTHENING]
  MP Align: ALIGNED MP=Bearish PCR=Bearish
    Bearish signal confirmed by both Max Pain and PCR
  OI S/R: Range=72000 - 73000 | S=73000 R=72000

⚪ NEUTRAL:
  IV Rank Extreme: 2026-12-29 IVP=99.6 ATM IV=80.6% (VERY_HIGH)
  🔥 IV PREMIUM [EXTREME] IV=80.6% HV=17.9% Ratio=4.50x Premium=+349.9%
    2026-12-29 [20d(cached)] — seller has edge
  🙂 Regime: VIX=14.1 NORMAL | IV RICH"""

RANGE_SETUP = """🔥 [HIGH] SENSEX: 83180.97 🔴 (-0.49%)
  🎯 RANGE PREMIUM — Iron Condor  [5/6]
  📦 Box: 81500 ←──→ 84000  (3.1% wide)
  ❌ IV overpriced — not confirmed
  ✅ OI walls — Put floor 81500 / Call ceiling 84000
  ✅ Neutral momentum — no volume breakout, no RSI divergence
  ✅ No institutional push — no futures buildup / breakout
  ✅ Max pain magnet — 0.4% below max pain 83500
  ✅ GEX positive regime — POSITIVE MODERATE (+559 Cr)
  ⏱ Mode: 0DTE / Weekly Theta scalp"""

GAMMA_SETUP = """🚨 [CRITICAL] ABC: 100.00 🟢 (+1.2%)
  🚨 GAMMA TRAP — CLOSE SHORTS NOW  [3/4]
  Direction: ⬆️ BULLISH breakout confirmed
  ✅ Wall Breach — OI_CAPITULATION
  ✅ Volume — VOLUME_BREAKOUT
  ❌ Futures — not detected
  ✅ IV Spike — IV_SPIKE 30%"""

SKEW_SETUP = """🔥 [HIGH] XYZ: 500.00 🟢 (+0.5%)
  ⚔️ SKEW FADE — BULLISH CREDIT SPREAD  [3/3]
  ✅ Exhaustion — MODERATE
  ✅ SR wall — 480
  ✅ PCR trap — PCR_REVERSAL
  Trade: ⬆️ Sell bearish side → BULLISH credit spread
  ⏱ Mode: 0DTE / Weekly Theta scalp"""


def test_analysis_payload_factors_levels_and_score():
    s = build_structured(ANALYSIS)
    assert s["symbol"] == "NIFTYNXT50"
    assert s["price"] == "72,679.25" and s["change_pct"] == -0.16
    assert s["priority"] == "HIGH"
    assert s["score"] == 122.0 and s["direction"] == "BEARISH" and s["conviction_pct"] == 75.0
    assert s["alignment"] == "ALL_BEARISH (+28.2 bonus)"
    assert s["is_analysis"] is True and s["setup_data"] is None
    assert [f["label"] for f in s["factors"]["BEARISH"]] == ["PCR Bias", "MP Align"]
    pcr = s["factors"]["BEARISH"][0]
    assert pcr["value"] == "Bearish" and pcr["badge"] == "STRONG/STRENGTHENING"
    assert pcr["detail"] == "More calls than puts PCR=0.138"
    assert s["factors"]["BEARISH"][1]["detail"] == "Bearish signal confirmed by both Max Pain and PCR"
    assert s["levels"] == {"range": "72,000–73,000", "support": "73,000", "resistance": "72,000"}
    neutral_labels = [f["label"] for f in s["factors"]["NEUTRAL"]]
    assert neutral_labels == ["IV Rank Extreme", "IV PREMIUM", "Regime"]
    iv_prem = s["factors"]["NEUTRAL"][1]
    assert iv_prem["badge"] == "EXTREME" and "Ratio=4.50x" in iv_prem["value"]


def test_range_setup_payload():
    s = build_structured(RANGE_SETUP)
    setup = s["setup_data"]
    assert s["is_analysis"] is False and s["direction"] is None
    assert setup["type"] == "RANGE_BOUND_SETUP" and setup["setup_type"] == "IRON_CONDOR"
    assert setup["conditions_met"] == 5 and setup["conditions_total"] == 6
    assert len(setup["conditions"]) == 6
    assert setup["conditions"][0] == {"label": "IV overpriced", "passed": False, "metric": "not confirmed"}
    assert setup["box"]["floor"] == 81500 and setup["box"]["ceiling"] == 84000
    assert setup["box"]["width_pct"] == 3.1 and setup["box"]["spot"] == 83180.97
    assert setup["box"]["max_pain"] == 83500 and setup["box"]["max_pain_dev_pct"] == -0.4
    assert setup["mode"] == "0DTE / Weekly Theta scalp"


def test_gamma_and_skew_setup_payloads():
    gamma = build_structured(GAMMA_SETUP)["setup_data"]
    assert gamma["type"] == "GAMMA_TRAP" and gamma["conditions_met"] == 3
    assert gamma["direction"] == "BULLISH" and gamma["box"] is None
    assert [c["label"] for c in gamma["conditions"]] == ["Wall Breach", "Volume", "Futures", "IV Spike"]
    assert gamma["conditions"][2]["passed"] is False

    skew = build_structured(SKEW_SETUP)["setup_data"]
    assert skew["type"] == "SKEW_FADE_SETUP" and skew["conditions_met"] == 3
    assert skew["direction"] == "BULLISH"
    assert skew["trade_line"] == "Sell bearish side → BULLISH credit spread"
    assert skew["mode"] == "0DTE / Weekly Theta scalp"


def test_fallback_text_lines_for_non_analysis():
    s = build_structured("📋 PAPER TRADE OPENED\nSymbol: NIFTY | Strategy: IRON_CONDOR\nEntry: 25000")
    assert s["is_analysis"] is False and s["setup_data"] is None
    assert s["text_lines"] == ["Symbol: NIFTY | Strategy: IRON_CONDOR", "Entry: 25000"]
