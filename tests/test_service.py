import service


def test_run_cycle_calls_notifier(monkeypatch):
    result = service.CycleResult(counts={"market": 3}, alerts=["один", "два"])
    monkeypatch.setattr(service, "collect_signals", lambda: result)

    sent = []
    output = service.run_cycle(notifier=sent.append)

    assert sent == ["один", "два"]
    assert output is result


def test_run_cycle_without_notifier(monkeypatch):
    result = service.CycleResult(counts={}, alerts=["x"])
    monkeypatch.setattr(service, "collect_signals", lambda: result)

    assert service.run_cycle() is result


def _patch_collectors(monkeypatch):
    """Общий мок всего сбора, чтобы тесты не ходили в сеть."""
    monkeypatch.setattr(service.market_collector, "collect", lambda tracked: 4)
    monkeypatch.setattr(service.rss_collector, "collect", lambda aliases: 3)
    monkeypatch.setattr(service.reddit_collector, "collect", lambda aliases: 0)
    monkeypatch.setattr(service.liq_collector, "collect", lambda tracked: 1)
    monkeypatch.setattr(service.feargreed_collector, "fetch", dict)


def test_collect_signals_returns_counts(monkeypatch):
    _patch_collectors(monkeypatch)
    monkeypatch.setattr(service.alert_engine, "check_alerts", lambda tracked: ["alert"])

    result = service.collect_signals(aliases={"BTC": ["btc"]})

    assert result.counts == {
        "market": 4, "rss": 3, "reddit": 0, "liq": 1,
    }
    assert result.alerts == ["alert"]


def test_tracked_set_is_built_from_aliases(monkeypatch):
    _patch_collectors(monkeypatch)
    seen = {}

    def fake_market_collect(tracked):
        seen["tracked"] = tracked
        return 0

    monkeypatch.setattr(service.market_collector, "collect", fake_market_collect)
    monkeypatch.setattr(service.alert_engine, "check_alerts", lambda tracked: [])

    service.collect_signals(aliases={"BTC": ["btc"], "ETH": ["eth"]})

    assert seen["tracked"] == {"BTC", "ETH"}


def test_excluded_tickers_not_fetched(monkeypatch):
    _patch_collectors(monkeypatch)
    seen = {}
    monkeypatch.setattr(service.alert_engine, "check_alerts", lambda tracked: [])

    def fake_collect(tracked):
        seen["tracked"] = tracked
        return 0

    monkeypatch.setattr(service.market_collector, "collect", fake_collect)

    service.collect_signals(aliases={"USDT": ["usdt"], "BTC": ["btc"]})

    assert "USDT" not in seen["tracked"]
    assert "BTC" in seen["tracked"]


def test_probe_exchanges_delegates_to_collector(monkeypatch):
    monkeypatch.setattr(service.market_collector, "probe", lambda: {"bybit": True})

    assert service.probe_exchanges() == {"bybit": True}


def test_subscription_coin_added_to_tracked(temp_db, monkeypatch):
    """Монета, на которую подписались вне топ-10, должна попасть в сбор —
    иначе алерты по ноунеймам никогда не сработают."""
    _patch_collectors(monkeypatch)
    temp_db.subscribe(100, "PEPE")

    seen = {"tracked": None}
    monkeypatch.setattr(service.alert_engine, "check_alerts", lambda tracked: [])

    def fake_collect(tracked):
        seen["tracked"] = tracked
        return 0

    monkeypatch.setattr(service.market_collector, "collect", fake_collect)

    service.collect_signals(aliases={"BTC": ["btc"], "ETH": ["eth"]})

    assert "PEPE" in seen["tracked"]
    assert "BTC" in seen["tracked"]


def test_subscription_alias_added_for_news(monkeypatch, temp_db):
    """Подписанная монета получает алиас (вариант упоминания в новостях)."""
    _patch_collectors(monkeypatch)
    temp_db.subscribe(100, "PEPE")
    aliases = {"BTC": ["btc"]}
    service.collect_signals(aliases=aliases)

    assert "PEPE" in aliases
    assert aliases["PEPE"] == ["pepe"]
    assert "BTC" in aliases
