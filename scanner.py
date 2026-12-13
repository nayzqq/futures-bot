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
MAX_RESULTS = 3


def _clamp(value: float, low: float = -1.0, high: float = 1.0) -> float:
    return max(low, min(high, value))


def analyze_candidate(coin: str, metrics, changes: dict, signals: list) -> dict | None:
    """Score measured momentum; this is a ranking heuristic, not a probability."""
    usable = []
    for minutes, label, threshold, weight in WINDOWS:
        change = changes.get(minutes)
        if change is not None:
            usable.append((minutes, label, _clamp(change / threshold), weight, change))
    if len(usable) < 2:
        return None

    positive = sum(1 for _, _, normalized, _, _ in usable if normalized >= 0.2)
    negative = sum(1 for _, _, normalized, _, _ in usable if normalized <= -0.2)
    if positive >= 2 and positive > negative:
        direction = "up"
    elif negative >= 2 and negative > positive:
        direction = "down"
    else:
        return None

    selected = [item for item in usable if (item[2] > 0) == (direction == "up")]
    total_weight = sum(item[3] for item in usable)
    momentum = sum(item[2] * item[3] for item in usable) / total_weight
    score = int(round(abs(momentum) * 100))
    if score < 25:
        return None

    strongest = max(selected, key=lambda item: abs(item[2]))
    recent_up = sum(1 for row in signals if row["direction"] == "up")
    recent_down = sum(1 for row in signals if row["direction"] == "down")

    volume = metrics["volume_24h_usd"]
    oi_usd = metrics["open_interest_usd"]
    if volume is not None and volume < config.QUALITY_MIN_VOLUME_USD:
        return None
    if oi_usd is not None and oi_usd < config.QUALITY_MIN_OI_USD:
        return None

    return {
        "coin": coin,
        "direction": direction,
        "score": score,
        "price": metrics["price"],
        "exchange": metrics["exchange"],
        "changes": {item[0]: item[4] for item in usable},
        "horizon": strongest[1],
        "volume": volume,
        "oi_usd": oi_usd,
        "spread_pct": metrics["spread_pct"],
        "funding_rate": metrics["funding_rate"],
        "signal_up": recent_up,
        "signal_down": recent_down,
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

    candidates.sort(key=lambda item: (item["score"], item["volume"] or 0), reverse=True)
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
            "Подтверждённого импульса на нескольких интервалах нет; "
            "свежих данных пока недостаточно или ликвидность слишком низкая. "
            "Не входи только ради сигнала."
        )

    lines = [
        f"<b>Скан рынка: {report['scanned']} монет</b>",
        "Рейтинг по фактическому импульсу; горизонт — где движение сейчас "
        "сильнее, а не прогноз времени до роста/падения.",
        "",
    ]
    for index, candidate in enumerate(candidates, 1):
        direction = candidate["direction"]
        side = "LONG 🚀" if direction == "up" else "SHORT 🔻"
        stop, take = _price_levels(candidate)
        budget, risk, notional = _position_estimate()
        margin = notional  # conservative 1x; leverage does not improve the signal
        lines.extend([
            f"<b>{index}. {html.escape(candidate['coin'])} — {side}</b> · "
            f"балл импульса {candidate['score']}/100 (не вероятность)",
            "Изменение: " + " · ".join(
                f"{label} {candidate['changes'][minutes]:+.2f}%"
                for minutes, label, _, _ in WINDOWS
                if minutes in candidate["changes"]
            ),
            f"Текущая цена: <code>${candidate['price']:,.8g}</code> "
            f"({html.escape(candidate['exchange'])}); сильнейший интервал: {candidate['horizon']}",
            f"Условный стоп: <code>${stop:,.8g}</code> · тейк: <code>${take:,.8g}</code>",
            f"Риск-бюджет: ${risk:.2f} ({config.POSITION_DEFAULT_RISK_PCT:g}% от "
            f"${budget:.2f}); номинал около ${notional:.2f}, плечо 1× "
            f"(маржа около ${margin:.2f})",
        ])

        warnings = []
        if candidate["spread_pct"] is not None and candidate["spread_pct"] > config.QUALITY_MAX_SPREAD_PCT:
            warnings.append(f"широкий спред {candidate['spread_pct']:.2f}%")
        if candidate["funding_rate"] is not None and abs(candidate["funding_rate"]) >= config.MARKET_FUNDING_EXTREME_PCT:
            warnings.append(f"экстремальный funding {candidate['funding_rate']:+.3f}%")
        if candidate["signal_up"] + candidate["signal_down"]:
            signal_side = "up" if candidate["signal_up"] > candidate["signal_down"] else "down"
            if candidate["signal_up"] != candidate["signal_down"] and signal_side != direction:
                warnings.append("сигналы за последний час против импульса")
        if warnings:
            lines.append("⚠️ " + "; ".join(warnings))
        lines.append("")

    lines.append(
        "Только аналитическая оценка: бот не выставляет ордера, прибыль не "
        "гарантирована. Сначала проверь идею на бумажном счёте (/paper) и "
        "учитывай комиссии, проскальзывание и риск ликвидации."
    )
    return "\n".join(lines)
