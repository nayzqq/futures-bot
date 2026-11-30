import html
from datetime import datetime, timedelta, timezone

import config
import db
from collectors import feargreed_collector


def _category_direction(rows, category: str):
    """Смотрит сигналы одной категории и решает, есть ли уверенное
    направление (up/down), по своим порогам min_signals/ratio."""
    thresholds = config.CATEGORY_THRESHOLDS[category]
    cat_rows = [r for r in rows if r["category"] == category]
    total = len(cat_rows)
    if total < thresholds["min_signals"]:
        return None, cat_rows

    up = sum(1 for r in cat_rows if r["direction"] == "up")
    down = sum(1 for r in cat_rows if r["direction"] == "down")
    if up == 0 and down == 0:
        return None, cat_rows

    up_ratio = up / total
    down_ratio = down / total

    if up_ratio >= thresholds["ratio"]:
        return "up", cat_rows
    if down_ratio >= thresholds["ratio"]:
        return "down", cat_rows
    return None, cat_rows


def _signal_strength(matching_cats: list, category_result: dict) -> int:
    """Сила сигнала 0-100: сколько независимых источников сошлось в одну
    сторону (каждый даёт вес) плюс небольшой бонус за объём новостных
    сигналов в совпавших категориях."""
    cat_weight = config.SIGNAL_STRENGTH_CATEGORY_WEIGHT
    vol_weight = config.SIGNAL_STRENGTH_VOLUME_WEIGHT

    score = 0.0
    for cat in matching_cats:
        score += cat_weight
        _, cat_rows = category_result[cat]
        # объём: первые несколько сигналов в категории дают бонус
        score += vol_weight * min(len(cat_rows), 2) * 0.5

    return min(100, int(score))


def _counter_signals(direction: str, category_result: dict) -> list:
    """Категории, которые по этой монете показывают ПРОТИВОПОЛОЖНОе
    сигнальному направление (контр-сигнал - "будь осторожен")."""
    opposite = "down" if direction == "up" else "up"
    return [c for c, (d, _) in category_result.items() if d == opposite]


def assess_quality(coin: str, direction: str, strength: int, category_result: dict,
                   price_at_signal=None) -> dict:
    """Фильтры качества (Фаза 3). Возвращает словарь:
    quality = {"allowed": bool, "score": 0-100, "flags": ["низкая ликвидность", ...],
               "filters": {название: {passed, detail}}}

    allowed=False означает, что кандидат отклонён одним из жёстких фильтров
    (объём/OI ниже порога). Остальное - маркируется в алерте, но не режет.
    Каждый фильтр конфигурируется в config и может быть выключен порогом 0."""
    flags = []
    filters = {}
    score_parts = []
    allowed = True
    metrics = db.get_latest_metrics(coin) if config.QUALITY_ENABLED else None

    def add(name, passed, detail, weight=None):
        filters[name] = {"passed": bool(passed), "detail": detail}
        if weight is not None:
            score_parts.append(weight if passed else 0)

    # 1. Фильтр ликвидности: минимальный 24ч-объём и open interest
    volume = metrics["volume_24h_usd"] if metrics else None
    oi_usd = metrics["open_interest_usd"] if metrics else None
    min_volume = config.QUALITY_MIN_VOLUME_USD
    min_oi = config.QUALITY_MIN_OI_USD

    if min_volume > 0:
        # объём неизвестен: объём/спред не приходят с некоторых бирж
        # (например, Bybit без реализованного объёма) - тогда не режем,
        # но честно пишем "данных нет"
        if volume is None:
            add("volume", True, "объём н/д", weight=0.0)
        elif volume < min_volume:
            add("volume", False, f"объём ${volume:,.0f} < ${min_volume:,.0f}", weight=0.0)
            allowed = False
            flags.append("низкая ликвидность: объём $" + f"{volume:,.0f}")
        else:
            add("volume", True, f"${volume:,.0f}", weight=1.0)

    if min_oi > 0:
        if oi_usd is None:
            add("oi", True, "OI н/д", weight=0.0)
        elif oi_usd < min_oi:
            add("oi", False, f"OI ${oi_usd:,.0f} < ${min_oi:,.0f}", weight=0.0)
            allowed = False
            flags.append("низкий open interest: $" + f"{oi_usd:,.0f}")
        else:
            add("oi", True, f"${oi_usd:,.0f}", weight=1.0)

    # 2. Ликвидность ноунеймов: предупреждение о спреде и свежем листинге
    spread = metrics["spread_pct"] if metrics else None
    age_hours = db.get_listing_age_hours(coin)
    fresh = age_hours is not None and age_hours < config.QUALITY_FRESH_LISTING_HOURS
    max_spread = config.QUALITY_MAX_SPREAD_PCT

    if max_spread > 0 and spread is not None and spread > max_spread:
        add("spread", True, f"спред {spread:.2f}% > {max_spread}%", weight=0.0)
        flags.append("широкий спред: " + f"{spread:.2f}%")
    elif spread is not None:
        add("spread", True, f"спред {spread:.2f}%", weight=1.0)
    else:
        add("spread", True, "спред н/д", weight=0.0)

    if fresh:
        flags.append("свежий листинг (<48ч): спред может быть огромным")
        add("fresh_listing", True, f"{age_hours:.0f}ч с листинга", weight=0.3)
    else:
        add("fresh_listing", True, "не свежий", weight=1.0)

    # 3. Тренд-фильтр: цена против сигнала за последние 4ч
    trend_window = config.QUALITY_TREND_WINDOW_HOURS
    counter_max = config.QUALITY_TREND_MAX_COUNTER_PCT
    trend = None
    if trend_window > 0:
        trend = db.get_price_change_pct(coin, int(trend_window * 60), exchange=metrics["exchange"] if metrics else None) if metrics else None
        if trend is not None:
            against = (direction == "up" and trend < 0) or (direction == "down" and trend > 0)
            if against and abs(trend) > counter_max:
                add("trend", True, f"цена {trend:+.1f}% за {trend_window:.0f}ч (против)", weight=0.25)
                flags.append("против тренда: цена " + f"{trend:+.1f}% за {trend_window:.0f}ч")
            else:
                add("trend", True, f"цена {trend:+.1f}% за {trend_window:.0f}ч", weight=1.0)
        else:
            add("trend", True, "тренд н/д", weight=0.0)

    # 4. Скачок-защита: цена уже ушла от момента сигнала
    lag = None
    if price_at_signal is not None:
        current = metrics["price"] if metrics else None
        max_lag = config.QUALITY_MAX_LAG_PCT
        if current and max_lag > 0:
            lag = (current - price_at_signal) / price_at_signal * 100
            if abs(lag) > max_lag:
                add("lag", True, f"цена ушла на {lag:+.1f}%", weight=0.4)
                flags.append("опоздал: цена уже ушла на " + f"{lag:+.1f}%")
            else:
                add("lag", True, f"{lag:+.1f}%", weight=1.0)
    if "lag" not in filters:
        add("lag", True, "н/д", weight=0.0)

    # 5. Качество 0-100: средневзвешенное по компонентам
    if score_parts:
        score = int(round(sum(score_parts) / len(score_parts) * 100))
    else:
        score = 50
    # сила сигнала добавляет к качеству до 20 пунктов (чем больше категорий, тем надёжнее)
    score = min(100, score + int(strength / 100 * 20))

    return {
        "allowed": allowed,
        "score": score,
        "flags": flags,
        "filters": filters,
        "metrics": bool(metrics),
    }



def check_alerts(tracked_tickers: list):
    """Для каждой монеты смотрит сигналы по категориям (market/news/social/liq)
    за окно и алертит, только если минимум 2 РАЗНЫЕ категории сошлись
    в одном направлении. Дополнительно считает силу сигнала, предупреждает
    о категориях, ушедших в противоположную сторону, и применяет фильтры
    качества (Фаза 3): кандидат, не прошедший жёсткие фильтры ликвидности,
    не алертится, но попадает в журнал alert_log с пометкой rejected —
    по этой истории backtest потом считает эффект фильтров."""
    alerts = []
    categories = list(config.CATEGORY_THRESHOLDS.keys())

    for coin in tracked_tickers:
        rows = db.get_recent_signals(coin, config.ALERT_WINDOW_MINUTES)
        if not rows:
            continue

        category_result = {}
        for cat in categories:
            direction, cat_rows = _category_direction(rows, cat)
            if direction:
                category_result[cat] = (direction, cat_rows)

        for direction in ("up", "down"):
            matching_cats = [c for c, (d, _) in category_result.items() if d == direction]
            if len(matching_cats) < 2:
                continue

            last_alert = db.get_last_alert_time(coin)
            cooldown = timedelta(minutes=config.ALERT_COOLDOWN_MINUTES)
            if last_alert and datetime.now(timezone.utc) - last_alert < cooldown:
                continue  # кулдаун - не спамим повторно

            strength = _signal_strength(matching_cats, category_result)
            counter = _counter_signals(direction, category_result)

            # цена на момент сигнала: берём из самого свежего сигнала совпавших категорий
            price_at_signal = None
            for mcat in matching_cats:
                for r in category_result[mcat][1]:
                    if r["price_at_signal"]:
                        price_at_signal = r["price_at_signal"]
                        break
                if price_at_signal:
                    break

            quality = assess_quality(coin, direction, strength, category_result, price_at_signal)
            signal_rows = [r for mcat in matching_cats for r in category_result[mcat][1]]

            lines = [
                f"{arrow(direction)} <b>{coin}: подтверждённый сигнал на {word(direction)}</b>",
                f"Совпали категории: {', '.join(matching_cats)}  |  Сила: <b>{strength}/100</b>",
                f"Качество: <b>{quality['score']}/100</b>",
                f"Fear & Greed Index: {feargreed_collector.get_cached_text()}",
                "",
            ]

            if quality["flags"]:
                lines.append("⚠️ " + " · ".join(quality["flags"]))
                lines.append("")
            if counter:
                lines.append(
                    f"⚠️ <b>Контр-сигнал</b>: {', '.join(counter)} показывают "
                    f"противоположное направление — будь осторожен."
                )
                lines.append("")

            for cat in matching_cats:
                _, cat_rows = category_result[cat]
                examples = [r["text"] for r in cat_rows[:2] if r["text"]]
                lines.append(f"<b>{cat}:</b>")
                lines.extend(f"• {html.escape(e)}" for e in examples)

            lines.append("")
            lines.append(
                "💡 Размер позиции с риском: /position " + coin +
                " <i>[стоп %] [бюджет $]</i>"
            )

            message = "\n".join(lines)
            # журнал алертов: каждый кандидат (принятый и отклонённый) пишется
            # в alert_log, чтобы backtest мог искать, какие комбинации работают
            db.record_alert(
                coin=coin, direction=direction, strength=strength,
                categories=matching_cats, signal_rows=signal_rows,
                quality=quality, message=message,
            )

            # наткнулись на кандидата в кулдауне - журнал записан, но алерт не шлём
            if not quality["allowed"]:
                continue

            db.set_last_alert_time(coin)
            alerts.append(message)
            break  # по этой монете за цикл - максимум один алерт

    return alerts


def arrow(direction: str) -> str:
    return "🚀" if direction == "up" else "🔻"


def word(direction: str) -> str:
    return "РОСТ" if direction == "up" else "ПАДЕНИЕ"