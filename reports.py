"""
Ежедневный отчёт по работе бота (Фаза 7).

Собирает за сутки: сколько собрано сигналов и алертов (принято/отклонено),
точность прогнозов по журналу alert_log, состояние бумажного счёта (Фаза 2)
и здоровье сбора. Отправляется раз в день в Telegram (
dailymaintenance в run_once.py / cron в main.py).
"""

import html
from datetime import datetime, timedelta, timezone

import config
import db
import paper


def _moscow_now() -> datetime:
    return datetime.now(timezone(timedelta(hours=3)))


def daily_text(now=None) -> str:
    """Текст ежедневного отчёта (HTML, без служебных деталей)."""
    now = now or _moscow_now()
    date_str = now.strftime("%d.%m.%Y")

    # --- Сигналы и алерты за сутки ---
    coins = db.get_tracked_coins()
    total_signals = 0
    for coin in coins:
        total_signals += len(db.get_recent_signals(coin, 24 * 60))
    alert_stats = db.get_alert_stats(hours=24)
    snapshots = db.snapshot_count()

    lines = [
        f"<b>📊 Отчёт за {date_str}</b>",
        "",
        f"Монет под колпаком: <b>{len(coins)}</b>",
        f"Сигналов за 24ч: <b>{total_signals}</b>",
        f"Алерты (принято/отклонено): <b>{alert_stats['accepted']}</b> / "
        f"<b>{alert_stats['rejected']}</b>",
        f"Снапшотов цен в базе: {snapshots}",
    ]

    # --- Точность прогнозов за сутки (если есть данные) ---
    try:
        import backtest
        report = backtest.analyze(days=1, horizon="1h", source="alerts")
        h = report.get("horizons", {}).get("1h") or {}
        evaluated = h.get("evaluated", 0)
        if evaluated > 0:
            hit = h.get("successful", 0)
            acc = hit / evaluated * 100 if evaluated else 0
            net = h.get("expected_net_return_pct")
            net_txt = f"{net:+.2f}%" if net is not None else "н/д"
            lines.extend([
                "",
                f"Точность прогнозов за сутки (1ч): <b>{hit}/{evaluated}</b> "
                f"({acc:.0f}%), средний net {net_txt}",
            ])
        else:
            lines.extend([
                "",
                "Точность прогнозов: данных пока мало (0 оценено)",
            ])
    except Exception as exc:  # noqa: BLE001 - отчёт не должен падать
        lines.append(f"Точность прогнозов: ошибка расчёта ({type(exc).__name__})")

    # --- Бумажный счёт ---
    try:
        summary = paper.account_summary()
        realized = summary["realized_total"]
        lines.extend([
            "",
            "📒 <b>Бумажный счёт</b> (Фаза 2, без реальных денег):",
            f"Депозит {summary['initial_balance']:.2f}$ → свободно "
            f"<b>{summary['balance']:.2f}$</b>, открыто позиций {summary['open_positions']}",
            f"Реализованный PnL: <b>{realized:+.2f}$</b>",
        ])
        history = summary.get("history") or []
        if history:
            last_equity = history[-1]["equity"]
            change = (last_equity - summary["initial_balance"]) / summary["initial_balance"] * 100
            lines.append(f"Эквити сейчас: {last_equity:.2f}$ ({change:+.1f}% от депозита)")
    except Exception as exc:  # noqa: BLE001
        lines.append(f"Бумажный счёт: ошибка ({type(exc).__name__})")

    # --- Здоровье сбора ---
    try:
        alive, detail = __import__("operations").check_liveness()
        lines.extend(["", ("✅ Сбор данных работает." if alive else
                           f"⚠️ {html.escape(detail)}")])
    except Exception as exc:  # noqa: BLE001
        lines.append(f"Проверка сбора: ошибка ({type(exc).__name__})")

    lines.append("")
    lines.append("Команды: <code>/paper</code> — бумажный счёт, "
                 "<code>/backtest</code> — точность прогнозов, "
                 "<code>/status</code> — сигналы за 24ч")
    return "\n".join(lines)


if __name__ == "__main__":
    print(daily_text())