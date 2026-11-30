"""
Бумажный счёт (Фаза 2: paper trading).

Виртуальный депозит размером с реальный бюджет пользователя (~$10). Бот
открывает на нём позиции по принятым алертам (status='accepted' из alert_log),
держит их до стоп-лосса, тейк-профита или таймаута и закрывает по рынку.
Никакой реальной торговли: этот счёт отвечает на вопрос «заработала бы
стратегия на выставленных сигналах» — до того, как пользователь рискует
настоящими деньгами.

Модель учёта (маржинальная, как на реальной фьючерсной бирже):
- balance  — свободные средства (cash). При открытии маржа блокируется,
  при закрытии возвращается вместе с PnL.
- equity   = balance + маржа всех открытых позиций + нереализованный PnL.
- Комиссии тейкера берутся с обеих сторон (вход и выход) с номинала.
"""

import logging
from datetime import datetime, timedelta, timezone
from typing import Optional

import config
import db

logger = logging.getLogger("futures-bot.paper")


def _now(at=None) -> datetime:
    value = db.as_utc(at or db.utcnow())
    return value.replace(tzinfo=timezone.utc) if value.tzinfo is None else value.astimezone(timezone.utc)


def ensure_account(at=None) -> dict:
    """Создаёт бумажный счёт при первом обращении, если его ещё нет."""
    with db.get_conn() as conn:
        row = conn.execute("SELECT * FROM paper_account WHERE id=1").fetchone()
        if row is None:
            now = _now(at).isoformat()
            conn.execute(
                "INSERT INTO paper_account (id, initial_balance, balance, created_at) "
                "VALUES (1, ?, ?, ?)",
                (config.PAPER_INITIAL_BALANCE_USD, config.PAPER_INITIAL_BALANCE_USD, now),
            )
            return {"id": 1, "initial_balance": config.PAPER_INITIAL_BALANCE_USD,
                    "balance": config.PAPER_INITIAL_BALANCE_USD, "created_at": now}
        return dict(row)


def get_account() -> Optional[dict]:
    with db.get_conn() as conn:
        row = conn.execute("SELECT * FROM paper_account WHERE id=1").fetchone()
    return dict(row) if row else None


def _record_decision(alert_id: int, reason: str, at=None) -> None:
    with db.get_conn() as conn:
        conn.execute(
            "INSERT OR REPLACE INTO paper_decisions (alert_id, created_at, reason) VALUES (?, ?, ?)",
            (alert_id, _now(at).isoformat(), reason),
        )


def open_position_from_alert(alert, at=None, price=None) -> Optional[dict]:
    """Открывает виртуальную позицию по одному алерту.

    Условия: алерт принят (не отфильтрован), свежий (не старше
    PAPER_MAX_ALERT_AGE_MINUTES) и по нему ещё нет позиции. Если номинал
    получается ниже минимального контракта биржи — позиция не открывается,
    решение фиксируется в paper_decisions (reason='below_minimum'), чтобы
    отчёт показывал, сколько сигналов не влезло в депозит.

    Возвращает строку открытой сделки или None.
    """
    if alert is None or alert["status"] != "accepted":
        return None

    now = _now(at)
    created = db.as_utc(alert["created_at"])
    if (now - created).total_seconds() > config.PAPER_MAX_ALERT_AGE_MINUTES * 60:
        _record_decision(alert["id"], "stale_alert")
        return None

    # по этому алерту уже есть позиция (или решение) — не дублируем
    with db.get_conn() as conn:
        exists = conn.execute("SELECT id FROM paper_trades WHERE alert_id=?", (alert["id"],)).fetchone()
    if exists:
        return None

    account = ensure_account(at=now)
    open_positions = len(get_open_positions())
    if open_positions >= config.PAPER_MAX_OPEN_POSITIONS:
        _record_decision(alert["id"], "max_open_positions")
        return None

    # маржа и номинал
    margin = account["balance"] * config.PAPER_POSITION_FRACTION
    notional = margin * config.PAPER_LEVERAGE
    if notional < config.PAPER_MIN_NOTIONAL_USD:
        _record_decision(alert["id"], "below_minimum")
        return None

    # цена входа: свежая биржевая, иначе цена на момент сигнала из алерта
    entry_price = price
    exchange = alert["exchange"]
    if entry_price is None or entry_price <= 0:
        snapshot = db.get_snapshot_at(alert["coin"], now, max_age_minutes=10, exchange=exchange)
        if snapshot and snapshot["price"]:
            entry_price = snapshot["price"]
            exchange = snapshot["exchange"]
    if not entry_price or entry_price <= 0:
        entry_price = alert["price_at_signal"]
    if not entry_price or entry_price <= 0:
        _record_decision(alert["id"], "no_price")
        return None

    direction = alert["direction"]
    sign = 1 if direction == "up" else -1
    stop_price = entry_price * (1 - sign * config.PAPER_STOP_PCT / 100.0)
    take_price = entry_price * (1 + sign * config.PAPER_TAKE_PCT / 100.0)
    quantity = notional / entry_price
    entry_fee = notional * config.PAPER_FEE_RATE / 100.0

    expires_at = now + timedelta(hours=config.PAPER_TIMEOUT_HOURS)
    with db.get_conn() as conn:
        cur = conn.execute(
            "INSERT INTO paper_trades (alert_id, coin, direction, exchange, entry_price, "
            "margin, notional, leverage, quantity, stop_price, take_price, fee_rate, "
            "entry_fee, opened_at, expires_at, last_checked_at) "
            "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (alert["id"], alert["coin"], direction, exchange, entry_price, margin, notional,
             config.PAPER_LEVERAGE, quantity, stop_price, take_price, config.PAPER_FEE_RATE,
             entry_fee, now.isoformat(), expires_at.isoformat(), now.isoformat()),
        )
        # блокируем маржу (свободные средства уменьшаются)
        conn.execute("UPDATE paper_account SET balance=balance-? WHERE id=1", (margin,))
        trade_id = cur.lastrowid
    _record_equity(now, event="open")
    logger.info("Бумажная позиция #%d: %s %s номинал $%.2f вход %.6g",
                trade_id, alert["coin"], direction, notional, entry_price)
    return get_trade(trade_id)


def open_for_new_alerts(at=None) -> list:
    """Открывает позиции по всем свежим принятым алертам, которых ещё нет
    в портфеле. Вызывается из цикла сбора (service.collect_signals) — после
    того как alert_engine записал кандидатов в alert_log."""
    now = _now(at)
    since = (now - timedelta(minutes=config.PAPER_MAX_ALERT_AGE_MINUTES)).isoformat()
    with db.get_conn() as conn:
        rows = conn.execute(
            "SELECT a.* FROM alert_log a "
            "LEFT JOIN paper_trades t ON t.alert_id = a.id "
            "WHERE a.status='accepted' AND t.id IS NULL AND a.created_at >= ? "
            "ORDER BY a.id ASC",
            (since,),
        ).fetchall()
    opened = []
    for alert in rows:
        trade = open_position_from_alert(alert, at=now)
        if trade:
            opened.append(trade)
    return opened


def get_open_positions() -> list:
    with db.get_conn() as conn:
        rows = conn.execute(
            "SELECT * FROM paper_trades WHERE closed_at IS NULL ORDER BY opened_at ASC"
        ).fetchall()
    return [dict(r) for r in rows]


def get_trade(trade_id: int) -> Optional[dict]:
    with db.get_conn() as conn:
        row = conn.execute("SELECT * FROM paper_trades WHERE id=?", (trade_id,)).fetchone()
    return dict(row) if row else None


def close_position(trade_id: int, price: float, reason: str, at=None) -> Optional[dict]:
    """Закрывает позицию по текущей цене. Причина: stop/take/timeout/manual.
    Возвращает строку закрытой сделки или None, если сделки нет/уже закрыта."""
    trade = get_trade(trade_id)
    if not trade or trade["closed_at"] is not None:
        return None

    now = _now(at)
    sign = 1 if trade["direction"] == "up" else -1
    exit_fee = trade["notional"] * trade["fee_rate"] / 100.0
    # PnL = (выход - вход) * количество * направление - комиссии обеих сторон
    gross = (price - trade["entry_price"]) * trade["quantity"] * sign
    pnl = gross - trade["entry_fee"] - exit_fee

    with db.get_conn() as conn:
        conn.execute(
            "UPDATE paper_trades SET exit_price=?, exit_fee=?, pnl=?, closed_at=?, "
            "exit_reason=?, last_checked_at=? WHERE id=?",
            (price, exit_fee, pnl, now.isoformat(), reason, now.isoformat(), trade_id),
        )
        # возвращаем маржу + PnL в свободные средства
        conn.execute("UPDATE paper_account SET balance=balance+?+? WHERE id=1",
                     (trade["margin"], pnl))
    _record_equity(now, event=f"close:{reason}")
    closed = get_trade(trade_id)
    logger.info("Бумажная сделка #%d закрыта (%s): PnL %+.2f$",
                trade_id, reason, closed["pnl"] or 0.0)
    return closed


def _unrealized_pnl(trade: dict, price: float) -> Optional[float]:
    if not price:
        return None
    sign = 1 if trade["direction"] == "up" else -1
    gross = (price - trade["entry_price"]) * trade["quantity"] * sign
    return gross - trade["entry_fee"]


def update_open_positions(at=None) -> dict:
    """Проверяет открытые позиции: стоп-лосс, тейк-профит, таймаут.
    Возвращает статистику закрытий для лога."""
    now = _now(at)
    closed = {"stop": 0, "take": 0, "timeout": 0}
    for trade in get_open_positions():
        snapshot = db.get_snapshot_at(trade["coin"], now, max_age_minutes=10, exchange=trade["exchange"])
        price = snapshot["price"] if snapshot else None
        reason = None

        if price:
            if trade["direction"] == "up":
                if price <= trade["stop_price"]:
                    reason = "stop"
                elif price >= trade["take_price"]:
                    reason = "take"
            else:
                if price >= trade["stop_price"]:
                    reason = "stop"
                elif price <= trade["take_price"]:
                    reason = "take"

        if reason is None and _now(trade["expires_at"]) <= now:
            reason = "timeout"

        if reason:
            close_position(trade["id"], price or trade["entry_price"], reason, at=now)
            closed[reason] = closed.get(reason, 0) + 1
        else:
            with db.get_conn() as conn:
                conn.execute("UPDATE paper_trades SET last_checked_at=? WHERE id=?",
                             (now.isoformat(), trade["id"]))
    if closed["stop"] or closed["take"] or closed["timeout"]:
        _record_equity(now, event="cycle")
    return closed


def _record_equity(at=None, event: str = "cycle") -> None:
    """Точка эквити: свободные средства + маржа + нереализованный PnL."""
    account = ensure_account(at=at)
    trades = get_open_positions()
    margin_total = sum(t["margin"] for t in trades)
    unrealized = 0.0
    for t in trades:
        snapshot = db.get_snapshot_at(t["coin"], at, max_age_minutes=60, exchange=t["exchange"])
        if snapshot and snapshot["price"]:
            pnl = _unrealized_pnl(t, snapshot["price"])
            if pnl is not None:
                unrealized += pnl
    equity = account["balance"] + margin_total + unrealized
    with db.get_conn() as conn:
        conn.execute(
            "INSERT INTO paper_equity (created_at, balance, equity, event) VALUES (?, ?, ?, ?)",
            (_now(at).isoformat(), account["balance"], equity, event),
        )


def request_close(trade_id: int, at=None) -> Optional[dict]:
    """Ручное закрытие позиции (команда /paper close <id>): закрывает по
    текущей биржевой цене."""
    trade = get_trade(trade_id)
    if not trade:
        return None
    if trade["closed_at"] is not None:
        return trade
    snapshot = db.get_snapshot_at(trade["coin"], _now(at), max_age_minutes=10, exchange=trade["exchange"])
    price = snapshot["price"] if snapshot else trade["entry_price"]
    return close_position(trade_id, price, "manual", at=at)


def get_closed_positions(limit: int = 25) -> list:
    with db.get_conn() as conn:
        rows = conn.execute(
            "SELECT * FROM paper_trades WHERE closed_at IS NOT NULL "
            "ORDER BY COALESCE(closed_at, opened_at) DESC LIMIT ?", (limit,),
        ).fetchall()
    return [dict(r) for r in rows]


def get_equity_history(points: int = 100) -> list:
    with db.get_conn() as conn:
        rows = conn.execute(
            "SELECT * FROM (SELECT * FROM paper_equity ORDER BY id DESC LIMIT ?) "
            "ORDER BY id ASC", (points,),
        ).fetchall()
    return [dict(r) for r in rows]


def get_rejected_decisions(points: int = 30) -> list:
    """Последние решения «не открывать» с причинами (для /paper и отчёта)."""
    with db.get_conn() as conn:
        rows = conn.execute(
            "SELECT p.*, a.coin, a.direction FROM paper_decisions p "
            "JOIN alert_log a ON a.id=p.alert_id ORDER BY p.created_at DESC LIMIT ?",
            (points,),
        ).fetchall()
    return [dict(r) for r in rows]


REASON_LABELS = {
    "stop": "стоп-лосс",
    "take": "тейк-профит",
    "timeout": "таймаут",
    "manual": "вручную",
    "below_minimum": "номинал < минимального контракта",
    "max_open_positions": "лимит открытых позиций",
    "stale_alert": "алерт устарел",
    "no_price": "нет цены входа",
}


def account_summary() -> dict:
    """Сводка счёта для команд и ежедневного отчёта."""
    account = ensure_account()
    trades = get_open_positions()
    equity = account["balance"] + sum(t["margin"] for t in trades)
    # нереализованный PnL добавляем из последней точки эквити, если она свежая
    history = get_equity_history(1)
    realized_total = sum(t["pnl"] or 0.0 for t in get_closed_positions(10000))
    return {
        "balance": account["balance"],
        "initial_balance": account["initial_balance"],
        "open_positions": len(trades),
        "open_margin": sum(t["margin"] for t in trades),
        "realized_total": realized_total,
        "equity_now": equity,
        "history": history,
    }


def format_account() -> str:
    """Текст для команды /paper."""
    account = ensure_account()
    trades = get_open_positions()
    closed = get_closed_positions(10000)
    realized = sum(t["pnl"] or 0.0 for t in closed)
    change = account["initial_balance"] and (account["balance"] - account["initial_balance"]) / account["initial_balance"] * 100

    lines = [
        f"<b>📒 Бумажный счёт</b> (никакой реальной торговли)",
        f"Депозит: {account['initial_balance']:.2f}$ | Свободно: <b>{account['balance']:.2f}$</b> "
        f"({change:+.1f}%)",
        f"Открыто позиций: {len(trades)}/{config.PAPER_MAX_OPEN_POSITIONS}",
        f"Реализованный PnL: <b>{realized:+.2f}$</b>",
    ]

    if trades:
        lines.append("")
        lines.append("<b>Открытые:</b>")
        for t in trades[: config.PAPER_MAX_OPEN_POSITIONS]:
            direction = "🚀 лонг" if t["direction"] == "up" else "🔻 шорт"
            lines.append(
                f"• #{t['id']} <b>{t['coin']}</b> {direction}, номинал {t['notional']:.2f}$ "
                f"(вход {t['entry_price']:,.4g}$)"
            )
        lines.append("Закрыть вручную: <code>/paper close ID</code>")

    if closed:
        won = sum(1 for t in closed if (t["pnl"] or 0.0) > 0)
        lines.append("")
        lines.append(f"Закрыто: {len(closed)} (в плюс {won}/{len(closed)})")

    decisions = get_rejected_decisions(5)
    if decisions:
        lines.append("")
        lines.append("Последние «не открыли»:")
        for d in decisions:
            label = REASON_LABELS.get(d["reason"], d["reason"])
            lines.append(f"• {d['coin']}: {label}")

    lines.append("")
    lines.append("Стратегия открывает позицию по каждому принятому алерту. "
                 "Это проверка сигналов, а не торговля.")
    return "\n".join(lines)