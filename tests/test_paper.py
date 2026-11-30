"""Тесты бумажного счёта (Фаза 2): открытие позиций по алертам,
закрытие по стопу/тейку/таймауту/вручную, лимиты и решения."""
from datetime import datetime, timedelta, timezone

import pytest

import config
import db
import paper


def _make_alert(temp_db, coin="BTC", direction="up", status="accepted",
                price=100.0, exchange="bybit", minutes_ago=1, strength=60,
                categories=("market", "news")):
    """Вставляет алерт прямо в alert_log (минуя alert_engine)."""
    created = (paper._now() - timedelta(minutes=minutes_ago)).isoformat()
    quality = {"allowed": status == "accepted", "score": 70, "flags": [], "filters": {}, "metrics": True}
    with db.get_conn() as conn:
        cur = conn.execute(
            "INSERT INTO alert_log(coin,direction,created_at,price_at_signal,exchange,strength,"
            "category_count,categories_json,signal_ids_json,quality_json,status,message,delivery_status) "
            "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (coin, direction, created, price, exchange, strength, len(categories),
             db.json.dumps(list(categories)), db.json.dumps([1, 2]),
             db.json.dumps(quality, ensure_ascii=False), status, f"{coin} сигнал",
             "pending" if status == "accepted" else "not_applicable"),
        )
        return cur.lastrowid


def _insert_snapshot(temp_db, coin="BTC", price=100.0, exchange="bybit", minutes_ago=0):
    observed = (paper._now() - timedelta(minutes=minutes_ago)).isoformat()
    db.insert_market_snapshot(
        coin, exchange, price, funding_rate=0.01, open_interest=1000000,
        volume_24h_usd=5000000, open_interest_usd=1000000,
        bid=price * 0.999, ask=price * 1.001, spread_pct=0.2,
        observed_at=observed,
    )


def test_ensure_account_created_with_initial_balance(temp_db):
    account = paper.ensure_account()
    assert account["initial_balance"] == config.PAPER_INITIAL_BALANCE_USD
    assert account["balance"] == config.PAPER_INITIAL_BALANCE_USD
    # повторный вызов не создаёт второй счёт
    paper.ensure_account()
    assert paper.get_account()["balance"] == config.PAPER_INITIAL_BALANCE_USD


def test_open_position_from_accepted_alert(temp_db):
    alert_id = _make_alert(temp_db)
    alert = db.get_alert(alert_id)

    trade = paper.open_position_from_alert(alert, price=100.0)

    assert trade is not None
    assert trade["alert_id"] == alert_id
    assert trade["coin"] == "BTC"
    assert trade["direction"] == "up"
    assert trade["entry_price"] == 100.0
    assert trade["leverage"] == config.PAPER_LEVERAGE
    assert abs(trade["margin"] - config.PAPER_INITIAL_BALANCE_USD * config.PAPER_POSITION_FRACTION) < 1e-9
    assert abs(trade["notional"] - trade["margin"] * config.PAPER_LEVERAGE) < 1e-9
    assert trade["quantity"] == pytest.approx(trade["notional"] / 100.0)
    # стоп ниже входа для лонга, тейк выше
    assert trade["stop_price"] == pytest.approx(100.0 * (1 - config.PAPER_STOP_PCT / 100))
    assert trade["take_price"] == pytest.approx(100.0 * (1 + config.PAPER_TAKE_PCT / 100))
    assert trade["entry_fee"] == pytest.approx(trade["notional"] * config.PAPER_FEE_RATE / 100)
    # маржа заблокирована из баланса
    assert paper.get_account()["balance"] == pytest.approx(
        config.PAPER_INITIAL_BALANCE_USD - trade["margin"])


def test_open_position_rejects_filtered_alert(temp_db):
    alert_id = _make_alert(temp_db, status="rejected")
    trade = paper.open_position_from_alert(db.get_alert(alert_id), price=100.0)
    assert trade is None


def test_open_position_ignores_stale_alert(temp_db):
    alert_id = _make_alert(temp_db, minutes_ago=config.PAPER_MAX_ALERT_AGE_MINUTES + 5)
    trade = paper.open_position_from_alert(db.get_alert(alert_id), price=100.0)
    assert trade is None
    # причина зафиксирована в решениях
    reasons = paper.get_rejected_decisions()
    assert any(r["reason"] == "stale_alert" for r in reasons)


def test_open_position_does_not_duplicate(temp_db):
    alert_id = _make_alert(temp_db)
    alert = db.get_alert(alert_id)
    first = paper.open_position_from_alert(alert, price=100.0)
    second = paper.open_position_from_alert(alert, price=100.0)
    assert first is not None
    assert second is None
    assert len(paper.get_open_positions()) == 1


def test_open_position_below_minimum_notional(temp_db, monkeypatch):
    monkeypatch.setattr(config, "PAPER_MIN_NOTIONAL_USD", 1000.0)
    alert_id = _make_alert(temp_db)
    trade = paper.open_position_from_alert(db.get_alert(alert_id), price=100.0)
    assert trade is None
    reasons = paper.get_rejected_decisions()
    assert any(r["reason"] == "below_minimum" for r in reasons)


def test_close_on_stop_loss(temp_db):
    # лонг: цена падает до стопа -> стоп-лосс
    alert_id = _make_alert(temp_db)
    trade = paper.open_position_from_alert(db.get_alert(alert_id), price=100.0)
    _insert_snapshot(temp_db, price=trade["stop_price"] - 0.5)

    closed = paper.update_open_positions()

    assert closed["stop"] == 1
    done = db.get_alert(alert_id)  # убеждаемся, что всё прошло
    assert done
    row = paper.get_trade(trade["id"])
    assert row["closed_at"] is not None
    assert row["exit_reason"] == "stop"
    assert row["pnl"] < 0  # стоп всегда в минус (минус комиссии)
    # маржа и PnL вернулись в баланс
    balance = paper.get_account()["balance"]
    assert balance == pytest.approx(config.PAPER_INITIAL_BALANCE_USD + row["pnl"])


def test_close_on_take_profit(temp_db):
    alert_id = _make_alert(temp_db)
    trade = paper.open_position_from_alert(db.get_alert(alert_id), price=100.0)
    _insert_snapshot(temp_db, price=trade["take_price"] + 0.5)

    closed = paper.update_open_positions()

    assert closed["take"] == 1
    row = paper.get_trade(trade["id"])
    assert row["exit_reason"] == "take"
    assert row["pnl"] > 0


def test_close_short_on_stop(temp_db):
    alert_id = _make_alert(temp_db, direction="down")
    trade = paper.open_position_from_alert(db.get_alert(alert_id), price=100.0)
    # у шорта стоп ВЫШЕ входа
    assert trade["stop_price"] > 100.0
    _insert_snapshot(temp_db, price=trade["stop_price"] + 0.5)

    closed = paper.update_open_positions()
    assert closed["stop"] == 1
    row = paper.get_trade(trade["id"])
    assert row["exit_reason"] == "stop"
    assert row["pnl"] < 0


def test_close_on_timeout(temp_db):
    # нет свежего снапшота, срок истёк -> таймаут по цене входа
    alert_id = _make_alert(temp_db, minutes_ago=0)
    trade = paper.open_position_from_alert(db.get_alert(alert_id), price=100.0)

    # таймаут: срок истёк (в прошлом) и нет свежего снапшота
    expired = (paper._now() - timedelta(hours=1)).isoformat()
    with db.get_conn() as conn:
        conn.execute("UPDATE paper_trades SET expires_at=? WHERE id=?", (expired, trade["id"]))

    closed = paper.update_open_positions()
    assert closed["timeout"] == 1
    row = paper.get_trade(trade["id"])
    assert row["exit_reason"] == "timeout"
    assert row["exit_price"] == pytest.approx(100.0)  # по цене входа


def test_open_then_manual_close(temp_db):
    alert_id = _make_alert(temp_db)
    trade = paper.open_position_from_alert(db.get_alert(alert_id), price=100.0)
    _insert_snapshot(temp_db, price=102.0)

    closed = paper.request_close(trade["id"])

    assert closed["exit_reason"] == "manual"
    assert closed["exit_price"] == pytest.approx(102.0)
    assert paper.get_open_positions() == []


def test_update_open_positions_idle_keeps_trade(temp_db):
    alert_id = _make_alert(temp_db)
    trade = paper.open_position_from_alert(db.get_alert(alert_id), price=100.0)
    _insert_snapshot(temp_db, price=100.5)  # внутри коридора

    closed = paper.update_open_positions()

    assert closed == {"stop": 0, "take": 0, "timeout": 0}
    assert paper.get_open_positions()[0]["id"] == trade["id"]


def test_open_for_new_alerts_opens_once(temp_db):
    _make_alert(temp_db)  # accepted
    _make_alert(temp_db, status="rejected")  # rejected - не открываем

    opened = paper.open_for_new_alerts()

    assert len(opened) == 1
    assert len(paper.get_open_positions()) == 1
    # повторный вызов ничего не открывает (уже есть позиция по алерту)
    assert paper.open_for_new_alerts() == []
    assert len(paper.get_open_positions()) == 1


def test_max_open_positions_limit(temp_db, monkeypatch):
    monkeypatch.setattr(config, "PAPER_MAX_OPEN_POSITIONS", 2)
    # минимальный номинал убираем, чтобы лимит позиций проверялся в чистом виде
    # (маржа считается от текущего баланса, и на $10 доля от остатка быстро
    # падает ниже реального минимума контракта)
    monkeypatch.setattr(config, "PAPER_MIN_NOTIONAL_USD", 1.0)
    alert1 = db.get_alert(_make_alert(temp_db, coin="BTC"))
    alert2 = db.get_alert(_make_alert(temp_db, coin="ETH", price=50.0))
    alert3 = db.get_alert(_make_alert(temp_db, coin="SOL", price=20.0))

    assert paper.open_position_from_alert(alert1, price=100.0) is not None
    assert paper.open_position_from_alert(alert2, price=50.0) is not None
    assert paper.open_position_from_alert(alert3, price=20.0) is None

    reasons = paper.get_rejected_decisions()
    assert any(r["reason"] == "max_open_positions" for r in reasons)


def test_account_summary_and_format(temp_db):
    _make_alert(temp_db)
    opened = paper.open_for_new_alerts()
    assert len(opened) == 1

    summary = paper.account_summary()
    assert summary["open_positions"] == 1
    assert summary["open_margin"] == pytest.approx(opened[0]["margin"])
    assert summary["realized_total"] == pytest.approx(0.0)
    assert summary["equity_now"] == pytest.approx(config.PAPER_INITIAL_BALANCE_USD)

    text = paper.format_account()
    assert "Бумажный счёт" in text
    assert "BTC" in text