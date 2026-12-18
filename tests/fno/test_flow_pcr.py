from lib.fno.flow_pcr import flow_pcr


def test_i7_flow_pcr_band_and_divergence():
    live = {
        100.0: {"CE": {"oi": 1000, "volume": 100, "ltp": 10.0},
                "PE": {"oi": 1500, "volume": 130, "ltp": 12.0}},
        105.0: {"CE": {"oi": 500, "volume": 50, "ltp": 6.0},
                "PE": {"oi": 500, "volume": 80, "ltp": 7.0}},
        200.0: {"CE": {"oi": 9999, "volume": 9999, "ltp": 99.0},
                "PE": {"oi": 1, "volume": 1, "ltp": 99.0}},
    }
    r = flow_pcr(live, spot=100.0, band_pct=0.05)
    assert r["oi_pcr"] == round((1500 + 500) / (1000 + 500), 4)
    assert r["vol_pcr"] == round((130 + 80) / (100 + 50), 4)
    assert r["turnover_pcr"] is not None
    assert r["divergence"] is None
    assert flow_pcr({}, spot=100.0) == {"oi_pcr": None, "vol_pcr": None,
                                        "turnover_pcr": None, "divergence": None}


def test_i7_divergence_flags():
    live = {
        100.0: {"CE": {"oi": 1000, "volume": 100, "ltp": 10.0},
                "PE": {"oi": 1000, "volume": 500, "ltp": 10.0}},
    }
    r = flow_pcr(live, spot=100.0)
    assert r["oi_pcr"] == 1.0 and r["vol_pcr"] == 5.0
    assert r["divergence"] == "BULLISH"
