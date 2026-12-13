import scanner


class Metrics(dict):
    pass


def _metrics(**overrides):
    values = {
        "price": 100.0,
        "exchange": "bybit",
        "volume_24h_usd": 5_000_000.0,
        "open_interest_usd": 500_000.0,
        "spread_pct": 0.1,
        "funding_rate": 0.01,
    }
    values.update(overrides)
    return Metrics(values)


def test_scan_candidate_ranks_weak_and_confirmed_momentum(monkeypatch):
    monkeypatch.setattr("scanner.config.QUALITY_MIN_VOLUME_USD", 500_000)
    monkeypatch.setattr("scanner.config.QUALITY_MIN_OI_USD", 100_000)

    candidate = scanner.analyze_candidate(
        "BTC", _metrics(), {5: 0.4, 15: 1.2, 60: 1.0}, []
    )

    assert candidate is not None
    assert candidate["direction"] == "up"
    assert candidate["score"] >= 25
    assert candidate["horizon"] == "5м"
    assert candidate["confirmed"]

    conflicting = scanner.analyze_candidate(
        "BTC", _metrics(), {5: 0.4, 15: -1.2, 60: 1.0}, []
    )
    assert conflicting is not None
    assert not conflicting["confirmed"]


def test_scan_candidate_keeps_but_downgrades_illiquid_market(monkeypatch):
    monkeypatch.setattr("scanner.config.QUALITY_MIN_VOLUME_USD", 500_000)
    candidate = scanner.analyze_candidate(
        "TINY", _metrics(volume_24h_usd=10_000),
        {5: -0.5, 15: -1.1, 60: -2.0}, [],
    )
    assert candidate is not None
    assert not candidate["confirmed"]


def test_scan_candidate_returns_neutral_when_history_is_missing():
    candidate = scanner.analyze_candidate("BTC", _metrics(), {}, [])

    assert candidate is not None
    assert candidate["direction"] == "neutral"
    assert candidate["score"] == 0
    assert not candidate["confirmed"]


def test_report_is_explicit_about_non_prediction():
    candidate = {
        "coin": "BTC",
        "direction": "up",
        "score": 70,
        "price": 100.0,
        "exchange": "bybit",
        "confirmed": True,
        "changes": {5: 0.5, 15: 1.2, 60: 1.8},
        "horizon": "1ч",
        "volume": 5_000_000,
        "oi_usd": 500_000,
        "spread_pct": 0.1,
        "funding_rate": 0.01,
        "signal_up": 2,
        "signal_down": 0,
    }

    text = scanner.format_report({"scanned": 10, "candidates": [candidate]})

    assert "не вероятность" in text
    assert "не гарантия" in text
    assert "плечо 1×" in text
    assert "не выставляет ордера" in text
    assert len(text) <= 1024


def test_position_estimate_caps_margin_to_budget(monkeypatch):
    monkeypatch.setattr("scanner.config.POSITION_DEFAULT_AMOUNT_USD", 500.0)
    monkeypatch.setattr("scanner.config.POSITION_DEFAULT_RISK_PCT", 1.0)
    monkeypatch.setattr("scanner.config.POSITION_STOP_PCT", 0.25)

    budget, risk, notional = scanner._position_estimate()

    assert budget == 500.0
    assert risk == 5.0
    assert notional == 500.0
