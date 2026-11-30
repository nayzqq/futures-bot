import alert_engine
import config


def _low_thresholds(monkeypatch):
    monkeypatch.setattr(
        config, "CATEGORY_THRESHOLDS",
        {"market": {"min_signals": 1, "ratio": 0.5},
         "news": {"min_signals": 1, "ratio": 0.5},
         "social": {"min_signals": 5, "ratio": 0.65},
         "liq": {"min_signals": 1, "ratio": 0.5}},
    )


def add(db, category, direction, coin="BTC", n=1):
    for i in range(n):
        db.insert_signal(
            coin, f"src-{category}-{i}", category, direction,
            f"signal {i}", f"https://example.com/{category}/{i}",
        )


def test_alert_includes_strength(temp_db, monkeypatch):
    _low_thresholds(monkeypatch)
    add(temp_db, "market", "up")
    add(temp_db, "news", "up")

    alerts = alert_engine.check_alerts(["BTC"])
    assert len(alerts) == 1
    assert "Сила" in alerts[0]
    assert "/100" in alerts[0]


def test_alert_has_counter_signal_warning(temp_db, monkeypatch):
    _low_thresholds(monkeypatch)
    add(temp_db, "market", "up")
    add(temp_db, "news", "up")
    add(temp_db, "liq", "down")

    alerts = alert_engine.check_alerts(["BTC"])
    assert len(alerts) == 1
    assert "Контр-сигнал" in alerts[0]
    assert "liq" in alerts[0].split("Контр-сигнал")[1]


def test_liq_as_confirming_category(temp_db, monkeypatch):
    _low_thresholds(monkeypatch)
    add(temp_db, "market", "down")
    add(temp_db, "liq", "down")

    alerts = alert_engine.check_alerts(["BTC"])
    assert len(alerts) == 1
    assert "market" in alerts[0] and "liq" in alerts[0]


def test_three_categories_stronger_than_two(temp_db, monkeypatch):
    _low_thresholds(monkeypatch)
    monkeypatch.setattr(config, "SIGNAL_STRENGTH_CATEGORY_WEIGHT", 30.0)
    monkeypatch.setattr(config, "SIGNAL_STRENGTH_VOLUME_WEIGHT", 5.0)

    def insert(cats):
        for c in cats:
            temp_db.insert_signal("BTC", f"s-{c}", c, "up", "x", f"https://e.com/{c}/a")

    def extract(text):
        for line in text.splitlines():
            if "Сила:" in line:
                val = line.split("Сила:")[1].split("/")[0].strip()
                val = val.replace("<b>", "").replace("</b>", "")
                return int(val)
        return 0

    # 2 совпавшие категории
    insert(["market", "liq"])
    two = alert_engine.check_alerts(["BTC"])
    assert two

    # свежая БД, без кулдауна между прогонами
    with temp_db.get_conn() as conn:
        conn.execute("DELETE FROM alert_state")
    insert(["market", "liq", "news"])  # + ещё one категория -> добавим сигналы
    three = alert_engine.check_alerts(["BTC"])
    assert three

    assert extract(three[0]) >= extract(two[0])