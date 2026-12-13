"""Market scan and conservative, non-executing trade setup estimates."""
import html

import config
import db
import markets
from collectors import market_collector


WINDOWS = (
    (5, "5м", 0.3, 0.25),
    (15, "15м", 0.8, 0.35),
    (60, "1ч", 1.5, 0.40),
)
MAX_SCAN_COINS = 30
MAX_RESULTS = 1


def _clamp(value: float, low: float = -1.0, high: float = 1.0) -> float:
    return max(low, min(high, value))


def analyze_candidate(coin: str, metrics, changes: dict, signals: list) -> dict | None:
    """Rank available market data even when it does not confirm a trade."""
    usable = []
    for minutes, label, threshold, weight in WINDOWS:
        change = changes.get(minutes)
        if change is not None:
            usable.append((minutes, label, _clamp(change / threshold), weight, change))

    positive = sum(1 for _, _, normalized, _, _ in usable if normalized >= 0.2)
    negative = sum(1 for _, _, normalized, _, _ in usable if normalized <= -0.2)
    total_weight = sum(item[3] for item in usable)
    momentum = (
        sum(item[2] * item[3] for item in usable) / total_weight
        if total_weight else 0.0
    )
    direction = "up" if momentum > 0 else ("down" if momentum < 0 else "neutral")
    score = int(round(abs(momentum) * 100))
    selected = [
        item for item in usable
        if direction != "neutral" and (item[2] > 0) == (direction == "up")
    ]
    strongest = max(selected, key=lambda item: abs(item[2])) if selected else None
    recent_up = sum(1 for row in signals if row["direction"] == "up")
    recent_down = sum(1 for row in signals if row["direction"] == "down")

    volume = metrics["volume_24h_usd"]
    oi_usd = metrics["open_interest_usd"]
    liquidity_ok = (
        (volume is None or volume >= config.QUALITY_MIN_VOLUME_USD)
        and (oi_usd is None or oi_usd >= config.QUALITY_MIN_OI_USD)
        and (metrics["spread_pct"] is None
             or metrics["spread_pct"] <= config.QUALITY_MAX_SPREAD_PCT)
    )
    confirmed = (
        len(usable) >= 2
        and score >= 25
        and (positive >= 2 if direction == "up" else negative >= 2)
        and liquidity_ok
    )

    return {
        "coin": coin,
        "direction": direction,
        "score": score,
        "confirmed": confirmed,
        "price": metrics["price"],
        "exchange": metrics["exchange"],
        "changes": {item[0]: item[4] for item in usable},
        "horizon": strongest[1] if strongest else None,
        "volume": volume,
        "oi_usd": oi_usd,
        "spread_pct": metrics["spread_pct"],
        "funding_rate": metrics["funding_rate"],
        "signal_up": recent_up,
        "signal_down": recent_down,
        "image_url": markets.get_coin_image_url(coin),
    }


def _tracked_coins() -> list[str]:
    aliases = markets.get_top10_aliases(fallback=config.COIN_ALIASES)
    ordered = list(aliases) + sorted(db.get_all_subscribed_coins())
    coins = []
    seen = set()
    for raw_coin in ordered:
        coin = str(raw_coin).upper()
        if (coin.isalnum() and coin not in config.EXCLUDE_TICKERS
                and coin not in seen):
            coins.append(coin)
            seen.add(coin)
        if len(coins) >= MAX_SCAN_COINS:
            break
    return coins


def scan_market() -> dict:
    """Refresh and rank the configured top coins and subscribed contracts."""
    coins = _tracked_coins()
    if not coins:
        return {"scanned": 0, "candidates": []}

    market_collector.collect(set(coins))
    candidates = []
    for coin in coins:
        metrics = db.get_latest_metrics(coin)
        if not metrics:
            continue
        changes = {
            minutes: db.get_price_change_pct(
                coin, minutes, exchange=metrics["exchange"]
            )
            for minutes, _, _, _ in WINDOWS
        }
        signals = db.get_recent_signals(coin, 60)
        candidate = analyze_candidate(coin, metrics, changes, signals)
        if candidate:
            candidates.append(candidate)

    candidates.sort(
        key=lambda item: (
            item["confirmed"], item["score"], item["volume"] or 0
        ),
        reverse=True,
    )
    return {"scanned": len(coins), "candidates": candidates[:MAX_RESULTS]}


def _price_levels(candidate: dict) -> tuple[float, float]:
    direction = 1 if candidate["direction"] == "up" else -1
    stop_pct = config.POSITION_STOP_PCT / 100
    take_pct = config.POSITION_TAKE_PCT / 100
    price = candidate["price"]
    return price * (1 - direction * stop_pct), price * (1 + direction * take_pct)


def _position_estimate() -> tuple[float, float, float]:
    budget = config.POSITION_DEFAULT_AMOUNT_USD
    risk = budget * config.POSITION_DEFAULT_RISK_PCT / 100
    stop_pct = config.POSITION_STOP_PCT
    if stop_pct <= 0:
        raise ValueError("POSITION_STOP_PCT must be positive")
    notional = min(risk / (stop_pct / 100), budget)
    return budget, risk, notional


def format_report(report: dict) -> str:
    candidates = report["candidates"]
    if not candidates:
        return (
            f"Сканировано монет: {report['scanned']}. "
            "Свежие цены получить не удалось, поэтому выбрать монету по данным "
            "рынка нельзя. Проверь подключение бирж и повтори скан."
        )

    candidate = candidates[0]
    direction = candidate["direction"]
    if direction == "up":
        side = "LONG-перекос 🚀"
    elif direction == "down":
        side = "SHORT-перекос 🔻"
    else:
        side = "направление не определено"
    heading = (
        "Лучший кандидат" if candidate["confirmed"]
        else "Слабый кандидат для наблюдения"
    )
    horizon = candidate["horizon"] or "данных мало"
    lines = [
        f"<b>{heading}: {html.escape(candidate['coin'])}</b>",
        f"Текущий перекос: <b>{side}</b> · балл импульса "
        f"{candidate['score']}/100 (не вероятность)",
        f"Сильнейший интервал наблюдения: {horizon}",
        "Изменение: " + (" · ".join(
            f"{label} {candidate['changes'][minutes]:+.2f}%"
            for minutes, label, _, _ in WINDOWS
            if minutes in candidate["changes"]
        ) or "истории пока нет"),
        f"Цена: <code>${candidate['price']:,.8g}</code> "
        f"({html.escape(candidate['exchange'])})",
    ]
    if candidate.get("image_url"):
        lines.append("Фото ниже — логотип, не торговый сигнал.")
    if direction != "neutral":
        stop, take = _price_levels(candidate)
        budget, risk, notional = _position_estimate()
        lines.extend([
            f"Условный стоп: <code>${stop:,.8g}</code> · тейк: <code>${take:,.8g}</code>",
            f"Учебный расчёт: риск-бюджет ${risk:.2f} "
            f"({config.POSITION_DEFAULT_RISK_PCT:g}% от ${budget:.2f}); "
            f"номинал около ${notional:.2f}, плечо 1× "
            f"(маржа около ${notional:.2f}).",
        ])
    warnings = []
    if not candidate["confirmed"]:
        warnings.append("импульс слабый или интервалы не подтверждают друг друга")
    if candidate["volume"] is None:
        warnings.append("24ч-объём н/д")
    elif candidate["volume"] < config.QUALITY_MIN_VOLUME_USD:
        warnings.append("объём ниже порога ликвидности")
    if candidate["oi_usd"] is None:
        warnings.append("open interest н/д")
    elif candidate["oi_usd"] < config.QUALITY_MIN_OI_USD:
        warnings.append("open interest ниже порога")
    if (candidate["spread_pct"] is not None
            and candidate["spread_pct"] > config.QUALITY_MAX_SPREAD_PCT):
        warnings.append(f"широкий спред {candidate['spread_pct']:.2f}%")
    if (candidate["funding_rate"] is not None
            and abs(candidate["funding_rate"]) >= config.MARKET_FUNDING_EXTREME_PCT):
        warnings.append(f"экстремальный funding {candidate['funding_rate']:+.3f}%")
    if candidate["signal_up"] + candidate["signal_down"]:
        signal_side = "up" if candidate["signal_up"] > candidate["signal_down"] else "down"
        if candidate["signal_up"] != candidate["signal_down"] and signal_side != direction:
            warnings.append("сигналы за последний час против импульса")
    if warnings:
        lines.append("⚠️ " + "; ".join(warnings))
    lines.append(
        "Это лучший доступный кандидат, а не гарантия роста/падения. "
        "Бот не выставляет ордера; проверь идею на бумажном счёте (/paper)."
    )
    return "\n".join(lines)
