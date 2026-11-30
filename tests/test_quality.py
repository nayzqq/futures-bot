import alert_engine
import db
import config


def _low_thresholds(monkeypatch):
    monkeypatch.setattr(
        config, "CATEGORY_THRESHOLDS",
        {"market": {"min_signals": 1, "ratio": 0.5},
         "news": {"min_signals": 1, "ratio": 0.5},
         "social": {"min_signals": 5, "ratio": 0.65},
         "liq": {"min_signals": 1, "ratio": 0.5}},
    )


def _seed_two_categories(db_conn, coin="BTC", direction="up"):
    """Два совпавших сигнала (market + news) в одном направлении."""
    db_conn.insert_signal(coin, "src-m", "market", direction, "m", "https://e.com/m")
    db_conn.insert_signal(coin, "src-n", "news", direction, "n1", "https://e.com/n1")
    db_conn.insert_signal(coin, "src-n2", "news", direction, "n2", "https://e.com/n2")


def test_quality_blocks_low_volume_coin(temp_db, monkeypatch):
    """Монета с объёмом ниже порога не должна дать алерт, но попадёт в журнал.
    Это ядро Фазы 3: режем пустышки, но сохраняем их в alert_log для backtest."""
    _low_thresholds(monkeypatch)
    monkeypatch.setattr(config, "QUALITY_MIN_VOLUME_USD", 500000)
    monkeypatch.setattr(config, "QUALITY_MIN_OI_USD", 100000)
    # снапшот с маленьким объёмом
    temp_db.insert_market_snapshot(
        "BTC", "bybit", 60000.0, 0.01, 50.0,
        volume_24h_usd=20000.0, open_interest_usd=5000.0,
    )
    _seed_two_categories(temp_db)

    alerts = alert_engine.check_alerts(["BTC"])

    assert alerts == []  # отфильтрован
    # но кандидат записан в журнал как rejected
    stats = temp_db.get_alert_stats()
    assert stats["rejected"] == 1
    assert stats["accepted"] == 0


def test_quality_allows_liquid_coin(temp_db, monkeypatch):
    """Ликвидная монета проходит фильтр и даёт алерт с качеством."""
    _low_thresholds(monkeypatch)
    monkeypatch.setattr(config, "QUALITY_MIN_VOLUME_USD", 500000)
    monkeypatch.setattr(config, "QUALITY_MIN_OI_USD", 100000)
    temp_db.insert_market_snapshot(
        "BTC", "bybit", 60000.0, 0.01, 50000.0,
        volume_24h_usd=5_000_000.0, open_interest_usd=2_000_000.0,
    )
    _seed_two_categories(temp_db)

    alerts = alert_engine.check_alerts(["BTC"])

    assert len(alerts) == 1
    assert "Качество" in alerts[0]
    assert "BTC" in alerts[0]
    stats = temp_db.get_alert_stats()
    assert stats["accepted"] == 1


def test_quality_flags_fresh_listing_and_trend(temp_db, monkeypatch):
    """Свежий листинг и тренд против сигнала не режут алерт, но маркируются."""
    _low_thresholds(monkeypatch)
    # листинг час назад
    from datetime import datetime, timedelta, timezone
    import json
    with temp_db.get_conn() as conn:
        conn.execute(
            "INSERT INTO listings (exchange, symbol, first_seen_at) VALUES (?, ?, ?)",
            ("mexc", "PEPE",
             (datetime.now(timezone.utc) - timedelta(hours=1)).isoformat()),
        )
        # свежий снапшот: объём ок, но цена упала за 4ч (тренд против up)
        conn.execute(
            "INSERT INTO market_snapshots (coin, exchange, price, funding_rate, "
            "open_interest, created_at, volume_24h_usd, open_interest_usd) "
            "VALUES ('PEPE','mexc',0.5,0.0,50000,?,5000000,200000)",
            ((datetime.now(timezone.utc) - timedelta(minutes=1)).isoformat(),),
        )
        conn.execute(
            "INSERT INTO market_snapshots (coin, exchange, price, funding_rate, "
            "open_interest, created_at, volume_24h_usd, open_interest_usd) "
            "VALUES ('PEPE','mexc',0.55,0.0,50000,?,5000000,200000)",
            ((datetime.now(timezone.utc) - timedelta(hours=4)).isoformat(),),
        )
    _seed_two_categories(temp_db, coin="PEPE")

    alerts = alert_engine.check_alerts(["PEPE"])

    assert len(alerts) == 1
    assert "свежий листинг" in alerts[0]
    assert "против тренда" in alerts[0]


def test_quality_disabled_passes_everything(temp_db, monkeypatch):
    """QUALITY_ENABLED=false отключает фильтры: алерты идут как раньше."""
    _low_thresholds(monkeypatch)
    monkeypatch.setattr(config, "QUALITY_ENABLED", False)
    _seed_two_categories(temp_db)

    alerts = alert_engine.check_alerts(["BTC"])

    assert len(alerts) == 1


def test_alert_log_records_quality_json(temp_db, monkeypatch):
    """Журнал алертов хранит качество и состав категорий (Фаза 6.2)."""
    _low_thresholds(monkeypatch)
    _seed_two_categories(temp_db)

    alert_engine.check_alerts(["BTC"])

    rows = temp_db.get_alert_log(hours=24)
    assert len(rows) == 1
    assert rows[0]["category_count"] == 2
    assert "market" in rows[0]["categories_json"]
    assert "news" in rows[0]["categories_json"]
    assert rows[0]["status"] == "accepted"