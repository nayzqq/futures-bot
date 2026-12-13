import asyncio
import logging

from aiogram import Bot, Dispatcher
from aiogram.client.default import DefaultBotProperties
from aiogram.enums import ParseMode
from aiogram.filters import Command
from aiogram.client.session.aiohttp import AiohttpSession
from aiogram.types import (
    CallbackQuery,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    KeyboardButton,
    Message,
    ReplyKeyboardMarkup,
)

import config
import db
import markets
import backtest
import paper
import scanner
from collectors import market_collector

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger("futures-bot")

telegram_session = AiohttpSession(proxy=config.TELEGRAM_PROXY or None)
bot = Bot(
    token=config.TELEGRAM_BOT_TOKEN,
    session=telegram_session,
    default=DefaultBotProperties(parse_mode=ParseMode.HTML),
)
dp = Dispatcher()

# Telegram rejects messages longer than 4096 characters.  Keep a little
# headroom for entity parsing and split long reports at line boundaries.
TELEGRAM_MESSAGE_LIMIT = 3900


def _split_message(text: str, limit: int = TELEGRAM_MESSAGE_LIMIT) -> list[str]:
    """Split a report into Telegram-sized chunks without dropping any text."""
    if len(text) <= limit:
        return [text]

    chunks: list[str] = []
    current: list[str] = []
    current_len = 0
    for line in text.splitlines():
        # A single oversized line is rare, but split it safely as a fallback.
        while len(line) > limit:
            if current:
                chunks.append("\n".join(current))
                current = []
                current_len = 0
            chunks.append(line[:limit])
            line = line[limit:]

        extra = len(line) + (1 if current else 0)
        if current and current_len + extra > limit:
            chunks.append("\n".join(current))
            current = []
            current_len = 0
        current.append(line)
        current_len += len(line) + (1 if len(current) > 1 else 0)

    if current:
        chunks.append("\n".join(current))
    return chunks or [""]


def _help_text() -> str:
    return (
        "Я слежу за крипто-фьючерсами и присылаю алерт, когда по монете резко "
        "растёт число бычьих/медвежьих сигналов из рынка и новостей.\n\n"
        "Команды:\n"
        "• <b>GO!!</b> — показать лучший доступный кандидат и оценку импульса\n"
        "• <b>/go</b> — то же самое, запустить скан рынка командой\n"
        "• <b>/coins</b> — какие монеты сейчас под колпаком\n"
        "• <b>/sub BTC</b> — подписаться на алерты по конкретной монете\n"
        "• <b>/unsub BTC</b> — отписаться\n"
        "• <b>/top</b> — короткий рейтинг монет по силе сигнала за сутки\n"
        "• <b>/coin BTC</b> — сводка по монете: сигналы, funding, OI, цена\n"
        "• <b>/position BTC LONG 5 3</b> — размер позиции, стоп, плечо и комиссии\n"
        "• <b>/new</b> — свежие листинги фьючерсов за 7 дней\n"
        "• <b>/trades</b> — журнал твоих сделок, который ты ведёшь кнопками под алертом\n"
        "• <b>/stats</b> — точность: сколько сделок закрыто и сколько из них в плюс\n"
        "• <b>/backtest</b> — точность прогнозов на истории (Фаза 1)\n"
        "• <b>/paper</b> — бумажный счёт: баланс, открытые позиции, PnL\n"
        "• <b>/paper close ID</b> — закрыть бумажную позицию вручную\n"
        "• <b>/status</b> — статистика сигналов за 24ч\n"
        "• <b>/help</b> — это сообщение"
    )


def _parse_alert_meta(text: str):
    """Достаёт из текста алерта (coin, direction) для inline-кнопок журнала.
    Первая строка вида «🚀 <b>BTC: ... РОСТ</b>». Направление определяем по
    эмодзи: 🚀 = up, 🔻 = down."""
    line = text.splitlines()[0] if text else ""
    coin = None
    if "<b>" in line and ":" in line:
        coin = line.split("<b>", 1)[1].split(":", 1)[0].strip().upper()
    direction = "up" if "🚀" in text else ("down" if "🔻" in text else None)
    return coin, direction


@dp.message(Command("start"))
async def cmd_start(message: Message):
    keyboard = ReplyKeyboardMarkup(
        keyboard=[[KeyboardButton(text="GO!!")]],
        resize_keyboard=True,
        is_persistent=True,
    )
    await message.answer(_help_text(), reply_markup=keyboard)


def _is_market_scan_request(text: str | None) -> bool:
    return text is not None and text.strip().casefold().rstrip("!") == "go"


@dp.message(Command("go"))
@dp.message(lambda message: _is_market_scan_request(message.text))
async def cmd_market_scan(message: Message):
    logger.info("Запрошен скан рынка, chat_id=%s", message.chat.id)
    status = await message.answer("⏳ Обновляю данные фьючерсного рынка и сравниваю монеты…")
    try:
        report = await asyncio.to_thread(scanner.scan_market)
        text = scanner.format_report(report)
    except Exception as exc:  # noqa: BLE001 - report the failed scan to the user
        logger.exception("Скан рынка не выполнен")
        text = f"Не удалось завершить скан рынка ({type(exc).__name__}). Попробуй позже."
        await status.edit_text(text)
        return

    candidates = report["candidates"]
    image_url = candidates[0].get("image_url") if candidates else None
    if image_url:
        try:
            await bot.send_photo(
                chat_id=message.chat.id,
                photo=image_url,
                caption=text,
                disable_notification=True,
            )
        except Exception as exc:  # noqa: BLE001 - retain text-only fallback
            logger.warning("Не удалось отправить логотип монеты: %s", type(exc).__name__)
            await status.edit_text(text)
        else:
            await status.delete()
    else:
        await status.edit_text(text)


@dp.message(Command("help"))
async def cmd_help(message: Message):
    await message.answer(_help_text())


@dp.message(Command("coins"))
async def cmd_coins(message: Message):
    aliases = markets.get_top10_aliases(fallback=config.COIN_ALIASES)
    subs = set(db.get_subscriptions(message.chat.id))
    # подписки вне топ-10 (ноунеймы) показываем отдельным блоком
    extra_subs = sorted(subs - set(aliases.keys()))

    lines = [
        "<b>Монеты под колпаком</b>",
        f"Топ-{len(aliases)} по капитализации:",
    ]
    for ticker in sorted(aliases):
        marker = "🔔" if ticker in subs else ""
        lines.append(f"• {ticker} {marker}")

    if extra_subs:
        lines.append("")
        lines.append("<b>Твои подписки вне топа:</b>")
        for ticker in extra_subs:
            lines.append(f"• {ticker} 🔔")

    lines.append("\nПодписаться: <code>/sub BTC</code>")
    for chunk in _split_message("\n".join(lines)):
        await message.answer(chunk)


@dp.message(Command("sub"))
async def cmd_sub(message: Message):
    args = message.text.split()
    if len(args) < 2:
        await message.answer(
            "Укажи монету, например <code>/sub BTC</code>.\n"
            "Список доступных: <code>/coins</code>."
        )
        return
    coin = args[1].upper()
    db.subscribe(message.chat.id, coin)
    await message.answer(f"🔔 Подписался на алерты по <b>{coin}</b>.")


@dp.message(Command("unsub"))
async def cmd_unsub(message: Message):
    args = message.text.split()
    if len(args) < 2:
        await message.answer(
            "Укажи монету, например <code>/unsub BTC</code>."
        )
        return
    coin = args[1].upper()
    ok = db.unsubscribe(message.chat.id, coin)
    if ok:
        await message.answer(f"Отписался от <b>{coin}</b>.")
    else:
        await message.answer(f"Ты и так не был подписан на <b>{coin}</b>.")


@dp.message(Command("top"))
async def cmd_top(message: Message):
    coins = markets.get_top10_aliases(fallback=config.COIN_ALIASES)
    lines = ["<b>Рейтинг силы сигнала за 24ч</b> (сигналы 🚀/🔻)"]
    scored = []
    for ticker in coins:
        summary = db.signal_summary(ticker, 24 * 60)
        if not summary:
            continue
        # сила = перекос в одну сторону, взвешенный объёмом голосов
        net = summary["up"] - summary["down"]
        strength = abs(net) + 0.01 * summary["total"]
        scored.append((ticker, strength, summary))
    scored.sort(key=lambda x: x[1], reverse=True)

    if not scored:
        lines.append("Пока нет данных — сборщик ещё копит историю.")
    else:
        for i, (ticker, strength, summary) in enumerate(scored[:10], 1):
            lines.append(
                f"{i}. <b>{ticker}</b> 🚀{summary['up']} / 🔻{summary['down']}"
            )
    for chunk in _split_message("\n".join(lines)):
        await message.answer(chunk)
    logger.info("Метрики для /top по API не тянуты — только текст сообщили.")


@dp.message(Command("coin"))
async def cmd_coin(message: Message):
    args = message.text.split()
    if len(args) < 2:
        await message.answer("Укажи монету, например <code>/coin BTC</code>.")
        return
    coin = args[1].upper()

    live = market_collector.get_metrics_sync(coin)
    summary = db.signal_summary(coin, 24 * 60)

    lines = [f"<b>{coin}</b>"]
    if live is not None:
        lines.append(
            f"Цена: <b>{live['price']:,.2f}$</b>\n"
            f"Funding rate: {live['funding_rate']:+.3f}%\n"
            f"Open Interest: {live['open_interest']:,.0f}$"
        )
    else:
        lines.append("Цена: н/д (биржа недоступна)")

    if summary:
        lines.append(
            f"Сигналы за 24ч: всего {summary['total']} "
            f"(🚀{summary['up']} / 🔻{summary['down']} / ⏸{summary['neutral']})"
        )
    else:
        lines.append("Сигналы за 24ч: пока нет")
    await message.answer("\n".join(lines))


@dp.message(Command("position"))
async def cmd_position(message: Message):
    """Расчёт размера позиции по риску: /position BTC [стоп% ] [бюджет$]
    Пример: /position BTC 3 500  ->  стоп-лосс 3% ниже входа на 500$.
    Показывает, на сколько денег рисковать и какой это объём позиции
    при заданном риске на сделку."""
    args = message.text.split()
    if len(args) < 2:
        await message.answer(
            "Формат: <code>/position BTC [стоп-лосс %] [бюджет $]</code>\n"
            "Например: <code>/position BTC 3 500</code> — вход в шорт/лонг "
            "с риском 3% цены на бюджет 500$."
        )
        return
    coin = args[1].upper()

    side = "LONG"
    leverage = 1.0
    # New form: /position BTC LONG 5 3. Keep the old /position BTC 3 500 form.
    if len(args) >= 3 and args[2].upper() in {"LONG", "SHORT"}:
        side = args[2].upper()
        try:
            budget = float(args[3]) if len(args) > 3 else 5.0
            leverage = float(args[4]) if len(args) > 4 else 3.0
        except ValueError:
            await message.answer("Бюджет и плечо должны быть числами.")
            return
        stop_pct = float(getattr(config, "POSITION_STOP_PCT", 1.5))
        take_pct = float(getattr(config, "POSITION_TAKE_PCT", 4.5))
    else:
        try:
            stop_pct = float(args[2]) if len(args) > 2 else config.POSITION_DEFAULT_RISK_PCT
        except ValueError:
            await message.answer("Стоп-лосс должен быть числом в %.")
            return
        try:
            budget = float(args[3]) if len(args) > 3 else config.POSITION_DEFAULT_AMOUNT_USD
        except ValueError:
            await message.answer("Бюджет должен быть числом в $.")
            return
        take_pct = stop_pct * 2
    if stop_pct <= 0 or budget <= 0 or leverage < 1 or leverage > 5:
        await message.answer("Стоп-лосс и бюджет должны быть больше нуля.")
        return
    notional = budget * leverage
    min_notional = float(getattr(config, "POSITION_MIN_NOTIONAL_USD", 5.0))
    if notional < min_notional:
        await message.answer(f"Нельзя войти: номинал {notional:.2f}$ ниже минималки {min_notional:.2f}$. Увеличь бюджет или плечо.")
        return
    risk_amount = notional * stop_pct / 100.0
    fees = notional * (config.PAPER_FEE_RATE / 100.0) * 2
    expected = None
    try:
        report = backtest.analyze(days=30, horizon="1h", source="alerts")
        expected = report.get("expected_net_return_pct")
    except Exception:
        pass
    with db.get_conn() as conn:
        conn.execute(
            "INSERT INTO position_calcs(chat_id,coin,side,budget_usd,leverage,notional_usd,stop_pct,take_pct,risk_usd,fees_usd,created_at) VALUES(?,?,?,?,?,?,?,?,?,?,?)",
            (message.chat.id, coin, side, budget, leverage, notional, stop_pct, take_pct, risk_amount, fees, db.utcnow().isoformat()),
        )

    await message.answer(
        f"<b>Расчёт позиции ({coin})</b>\n"
        f"Направление: {side}, маржа: {budget:.2f}$, плечо: ×{leverage:g}\n"
        f"Номинал: <b>{notional:.2f}$</b>\n"
        f"Стоп: −{stop_pct:.1f}% ({risk_amount:.3f}$), тейк: +{take_pct:.1f}%\n"
        f"Комиссия туда-обратно: {fees:.3f}$\n"
        f"Ожидание по backtest 1ч: {expected:+.2f}%\n" if expected is not None else
        f"Направление: {side}, маржа: {budget:.2f}$, плечо: ×{leverage:g}\n"
        f"Номинал: <b>{notional:.2f}$</b>\n"
        f"Стоп: −{stop_pct:.1f}% ({risk_amount:.3f}$), тейк: +{take_pct:.1f}%\n"
        f"Комиссия туда-обратно: {fees:.3f}$\n"
        f"Ожидание по backtest 1ч: данных нет\n"
        f"⚠️ Это оценка риска и размера позиции, а не торговая рекомендация."
    )


@dp.message(Command("trades"))
async def cmd_trades(message: Message):
    rows = db.get_recent_trades(message.chat.id, config.TRADE_WINDOW_HOURS)
    if not rows:
        await message.answer(
            "Журнал сделок пуст. Жми «Открыл»/«Слил» под алертами, и здесь "
            "будет твоя история."
        )
        return

    lines = [f"<b>Журнал сделок ({len(rows)} за последние "
             f"{config.TRADE_WINDOW_HOURS // 24} дн.)</b>"]
    for r in rows[:20]:
        side = "🚀 Открыл" if r["side"] == "entry" else "🔻 Слил"
        price = f" @ {r['price']:,.0f}$" if r["price"] else ""
        when = r["created_at"][:16].replace("T", " ")
        lines.append(f"{side} <b>{r['coin']}</b>{price}  · {when}")
    if len(rows) > 20:
        lines.append(f"\n…ещё {len(rows) - 20}. Детально - руками через кнопки.")
    await message.answer("\n".join(lines))


@dp.message(Command("stats"))
async def cmd_stats(message: Message):
    summary = db.get_trades_summary(message.chat.id, config.TRADE_WINDOW_HOURS)
    trades = summary["trades"]
    if not trades:
        await message.answer(
            "Пока нет сделок. Нажимай «Открыл»/«Слил» под алертами — и здесь \
            появится точность твоих решений."
        )
        return

    # пары entry->exit по каждой монете: для каждой закрытой пары проверяем,
    # в пользу сигнала ли направление (простая оценка, без цен)
    # Здесь мы не имеем точных цен входа/выхода, поэтому считаем "в плюс"
    # условно: если было "Открыл" и затем "Слил" - сделка закрыта; точный PnL
    # считаем, когда у пары есть цены.
    closed_pairs = summary["closed_pairs"]

    lines = [
        f"<b>Статистика за {config.TRADE_WINDOW_HOURS // 24} дн.</b>",
        f"Сделок в журнале: {summary['total']}",
        f"Открыто: {summary['entries']}   Закрыто: {summary['exits']}",
        f"Закрытых пар (вход+выход): {closed_pairs}",
        "",
        "Точная прибыль считается, когда у сделки есть цена входа и выхода. "
        "Сейчас мы пишем цену на момент нажатия кнопки.",
    ]

    # Простейший расчёт PnL по закрытым парам одной монеты с ценами
    won = lost = 0
    by_coin = {}
    for r in trades:
        by_coin.setdefault(r["coin"], []).append(r)
    for coin, rows in by_coin.items():
        entries = [r for r in rows if r["side"] == "entry" and r["price"]]
        exits = [r for r in rows if r["side"] == "exit" and r["price"]]
        for e, x in zip(entries, exits):
            # цена выросла -> движение вверх; если алерт был up, это в плюс
            move_up = x["price"] >= e["price"]
            alert_up = e["alert_direction"] == "up"
            if move_up == alert_up:
                won += 1
            else:
                lost += 1

    if won or lost:
        acc = won / (won + lost) * 100
        lines += [
            "",
            f"Совпало с алертом: <b>{won} / {won + lost}</b> ({acc:.0f}%)",
            "Это сколько раз движение пошло в сторону сигнала после «Открыл».",
        ]
    await message.answer("\n".join(lines))


@dp.message(Command("paper"))
async def cmd_paper(message: Message):
    """Бумажный счёт (Фаза 2): /paper — сводка, /paper close ID — закрыть.
    Счёт открывается автоматически по каждому принятому алерту и проверяет
    стратегию на виртуальные деньги — до реальной торговли."""
    args = message.text.split()
    if len(args) >= 3 and args[1].lower() == "close":
        try:
            trade_id = int(args[2])
        except ValueError:
            await message.answer("ID позиции должен быть числом, например <code>/paper close 3</code>.")
            return
        trade = paper.request_close(trade_id)
        if not trade:
            await message.answer(f"Позиции #{trade_id} нет или она уже закрыта.")
            return
        if trade["closed_at"]:
            reason = paper.REASON_LABELS.get(trade["exit_reason"], trade["exit_reason"] or "")
            pnl = trade["pnl"] or 0.0
            await message.answer(
                f"Закрыл бумажную позицию #{trade_id}: <b>{trade['coin']}</b> "
                f"({reason}), PnL <b>{pnl:+.2f}$</b>."
            )
        return

    if len(args) == 2 and args[1].lower() == "close":
        await message.answer("Укажи ID позиции, например <code>/paper close 3</code>.")
        return

    if not getattr(config, "PAPER_ENABLED", True):
        await message.answer("Бумажный счёт выключен (PAPER_ENABLED=false в .env).")
        return
    await message.answer(paper.format_account())


@dp.message(Command("status"))
async def cmd_status(message: Message):
    coins = db.get_tracked_coins()
    if not coins:
        await message.answer("Пока нет собранных сигналов — сборщик ещё не отработал.")
        return

    lines = []
    for coin in sorted(coins):
        rows = db.get_recent_signals(coin, 24 * 60)
        up = sum(1 for r in rows if r["direction"] == "up")
        down = sum(1 for r in rows if r["direction"] == "down")
        lines.append(f"<b>{coin}</b>: {len(rows)} сигналов (🚀{up} / 🔻{down}) за 24ч")

    for chunk in _split_message("\n".join(lines)):
        await message.answer(chunk)


@dp.message(Command("new"))
async def cmd_new(message: Message):
    """Свежие фьючерсные листинги с публичных Gate/Bitget/MEXC данных."""
    args = message.text.split()
    try:
        days = max(1, min(30, int(args[1]))) if len(args) > 1 else 7
    except ValueError:
        days = 7
    rows = db.get_recent_listings(days)
    if not rows:
        await message.answer(f"За последние {days} дн. новых листингов в базе нет.")
        return
    grouped = {}
    for row in rows:
        grouped.setdefault(row["symbol"], []).append(row)
    lines = [f"<b>Свежие листинги за {days} дн.</b>"]
    for coin, items in list(grouped.items())[:30]:
        exchanges = "+".join(sorted({r["exchange"] for r in items}))
        row = items[0]
        price = f" · ${float(row['price_at_listing']):.6g}" if row["price_at_listing"] else ""
        volume = f" · объём ${float(row['volume_at_listing']):,.0f}" if row["volume_at_listing"] else ""
        lines.append(f"• <b>{coin}</b> · {exchanges}{price}{volume} · {row['first_seen_at'][:16].replace('T', ' ')} UTC")
    await message.answer("\n".join(lines))


@dp.message(Command("backtest"))
async def cmd_backtest(message: Message):
    """Точность прогнозов на истории: /backtest [дней] [горизонт]
    Проверяет, какие сигналы реально сработали: для каждого принятого алерта
    смотрит, ушла ли цена в сторону сигнала на горизонтах 15m/1h/4h/24h.
    Это Фаза 1: считаем результат бота, а не обещаем заработок."""
    args = message.text.split()
    try:
        days = float(args[1]) if len(args) > 1 else 7
        horizon = args[2] if len(args) > 2 else "1h"
    except ValueError:
        await message.answer("Формат: <code>/backtest [дней] [горизонт]</code>, "
                             "например <code>/backtest 7 1h</code>.")
        return
    if horizon not in (*backtest.HORIZONS, "all"):
        await message.answer(
            f"Горизонт должен быть одним из: {', '.join(backtest.HORIZONS)} или all."
        )
        return
    await message.answer("⏳ Считаю точность прогнозов, это на пару секунд…")
    try:
        report = backtest.analyze(days=days, horizon=horizon, source="alerts")
    except ValueError as exc:
        await message.answer(f"Ошибка: {exc}")
        return
    if report.get("total") == 0:
        await message.answer(
            "За этот период в журнале нет принятых алертов — данных не хватает.\n"
            "Бот копит историю в alert_log: алерты появятся при совпадении "
            "≥2 категорий, и тогда /backtest покажет честную точность.\n"
            "Сейчас в журнале: " + _alert_log_summary()
        )
        return
    await message.answer(
        f"<b>Точность прогнозов ({days:.0f} дн., горизонт {horizon})</b>\n\n"
        + format_backtest_report(report),
        disable_web_page_preview=True,
    )


def _alert_log_summary() -> str:
    """Короткая сводка журнала алертов для пустого отчёта."""
    stats = db.get_alert_stats()
    return (f"принято {stats['accepted']}, отклонено фильтрами {stats['rejected']}, "
            f"средняя сила {stats['avg_strength']:.0f}" if stats["accepted"]
            else f"принято 0, отклонено {stats['rejected']}")


def format_backtest_report(report: dict) -> str:
    """Компактный читаемый отчёт для Telegram из словаря backtest.analyze()."""
    horizons = report.get("horizons", {})
    lines = []
    for h, data in horizons.items():
        if not data:
            continue
        evaluated = data.get("evaluated", 0)
        if evaluated == 0:
            continue  # горизонт не оценён — данных по нему нет
        hit = data.get("successful", 0)
        total = evaluated or data.get("total", 0)
        acc = hit / total * 100 if total else 0
        acc_txt = f"{acc:.0f}%" if data.get("accuracy_pct") is not None else "данных нет"
        pf = data.get("profit_factor")
        pf_txt = f"{pf:.2f}" if pf is not None else "н/д"
        lines.append(
            f"<b>{h}</b>: сработало {hit}/{total} ({acc_txt})\n"
            f"    Средний net: {data.get('expected_net_return_pct', 0) if data.get('expected_net_return_pct') is not None else 'н/д'}% "
            f"| PF: {pf_txt}"
        )
    if not lines:
        return "Данных по оценке сигналов пока нет — проверено 0."
    return "\n".join(lines)


async def send_alert(text: str):
    """Шлёт алерт всем, кто подписался на эту монету, плюс в дефолтный
    chat (TELEGRAM_CHAT_ID), если он задан и не дублируется. Под алертом
    - кнопки «Открыл» / «Слил», чтобы вести журнал сделок."""
    coin, _ = _parse_alert_meta(text)
    alert = db.get_alert_by_message(text)
    targets = {chat for chat, _ in db.get_all_subscribed_chats(coin)} if coin else set()
    if config.TELEGRAM_CHAT_ID:
        default = int(config.TELEGRAM_CHAT_ID)
        targets.add(default)

    kb = None
    if coin:
        # callback_data содержит side и монету, чтобы /stats мог сопоставить
        kb = InlineKeyboardMarkup(inline_keyboard=[
            [
                InlineKeyboardButton(text="🚀 Открыл", callback_data=f"entry:{coin}"),
                InlineKeyboardButton(text="🔻 Слил", callback_data=f"exit:{coin}"),
            ],
        ])

    delivered = 0
    failed = 0
    for chat_id in targets:
        sent = False
        for attempt in range(1, 4):
            try:
                await bot.send_message(
                    chat_id=chat_id, text=text, reply_markup=kb,
                    disable_web_page_preview=True,
                )
                sent = True
                break
            except Exception as e:  # noqa: BLE001
                if attempt == 3:
                    logger.error(
                        "Не удалось отправить алерт в %s после попыток: %s",
                        chat_id, type(e).__name__,
                    )
                else:
                    await asyncio.sleep(2 * attempt)
        if sent:
            delivered += 1
        else:
            failed += 1
    if alert:
        db.mark_alert_delivery(alert["id"], delivered > 0, delivered, failed)


@dp.callback_query()
async def on_trade_callback(callback: CallbackQuery):
    """Нажал кнопку «Открыл»/«Слил» под алертом -> пишем в журнал сделок."""
    data = callback.data or ""
    if not data.startswith(("entry:", "exit:")):
        await callback.answer()
        return
    side, coin = data.split(":", 1)
    chat_id = callback.message.chat.id if callback.message else callback.from_user.id

    # направление алерта берём из текста того сообщения, под которым кнопка
    text = callback.message.text if callback.message else ""
    direction = _parse_alert_meta(text)[1] or "up"

    price = None
    try:
        metrics = market_collector.get_metrics_sync(coin)
        if metrics:
            price = metrics["price"]
    except Exception:  # noqa: BLE001 - цена не обязательна
        pass

    db.log_trade(
        chat_id=chat_id, coin=coin, alert_direction=direction,
        side="entry" if side == "entry" else "exit", price=price,
        alert_id=None,
    )

    label = "Открыл" if side == "entry" else "Слил"
    await callback.answer(f"{label} по {coin} записано в журнал", show_alert=False)
    # обновляем текст, чтобы не нажимали дважды
    if callback.message:
        try:
            await callback.message.edit_reply_markup(reply_markup=None)
        except Exception:  # noqa: BLE001
            pass


async def start_polling():
    await dp.start_polling(bot)


async def send_heartbeat(text: str) -> bool:
    """Доставляет служебное сообщение (heartbeat/ежедневный отчёт) всем
    подписчикам + в дефолтный chat. Возвращает True, если хоть куда-то
    ушло (используется для отметки «отправлено» в operational_state)."""
    recipients = {chat for chat, _ in db.get_all_subscribed_chats()}
    if config.TELEGRAM_CHAT_ID:
        recipients.add(int(config.TELEGRAM_CHAT_ID))
    if not recipients:
        logger.warning("Нет получателей для служебного сообщения")
        return False
    ok = False
    for chat_id in recipients:
        for attempt in range(1, 4):
            try:
                await bot.send_message(
                    chat_id=chat_id, text=text,
                    disable_web_page_preview=True,
                )
                ok = True
                break
            except Exception as e:  # noqa: BLE001
                if attempt == 3:
                    logger.error(
                        "Не удалось доставить служебное сообщение в %s: %s",
                        chat_id, type(e).__name__,
                    )
                else:
                    await asyncio.sleep(2 * attempt)
    return ok


async def daily_report() -> bool:
    """Ежедневный отчёт по работе бота (Фаза 7): сигналы, алерты,
    точность прогнозов, бумажный счёт."""
    import reports
    return await send_heartbeat(reports.daily_text())


if __name__ == "__main__":
    asyncio.run(start_polling())
