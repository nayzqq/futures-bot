"""
Сбор данных о крупных ликвидациях позиций (категория "liq").

Используем публичный REST-эндпоинт OKX /api/v5/public/liquidation-orders -
без ключа. Ликвидация = принудительное закрытие позиции по стопу/марже;
всплеск ликвидаций в одну сторону ("ломает шорты" / "ломает лонги") - это
независимый сигнал, который подтверждает или опровергает news/market.

Направление: крупная ликвидация шортов (short) обычно толкает цену вверх,
лонгов - вниз. Считаем её направлением по типу ликвидированной позиции.
"""
import logging

from collectors import http
import config
import db

logger = logging.getLogger("futures-bot.collectors.liq")
_warned_unavailable = False

LIQ_URL = "https://www.okx.com/api/v5/public/liquidation-orders"
REQUEST_TIMEOUT = 10


def _liq_direction(inst_type: str) -> str | None:
    """'short' позиция ликвидируется - цена растёт (шортистов выносит вверх)."""
    t = (inst_type or "").lower()
    if t in ("short", "buy"):
        return "up"
    if t in ("long", "sell"):
        return "down"
    return None


def collect(tracked_tickers: set):
    """Тянет свежие ордера ликвидаций с OKX и сохраняет крупные (>= порога)
    как сигналы категории 'liq'. Возвращает число новых сигналов."""
    global _warned_unavailable
    if not config.ENABLE_LEGACY_OKX_LIQ:
        if not _warned_unavailable:
            logger.warning("OKX REST liquidation-orders endpoint is retired; liq collector disabled (REST-only policy)")
            _warned_unavailable = True
        return 0
    new_count = 0
    try:
        data = http.get(
            LIQ_URL,
            params={"instType": "SWAP", "uly": "BTC-USDT", "state": "filled"},
            timeout=REQUEST_TIMEOUT,
        ).json()
    except Exception as e:  # noqa: BLE001
        logger.warning("ошибка запроса OKX: %s", type(e).__name__)
        return 0

    for item in data.get("data", []):
        coin = item.get("instId", "").split("-")[0].upper()
        if coin not in tracked_tickers:
            continue

        try:
            size = float(item.get("sz", 0))
        except (ValueError, TypeError):
            continue

        # объём ликвидации в USDT (sz - контракты; для SWAP берём цену из данных)
        price = item.get("bkPx") or item.get("px") or 0
        try:
            notional = size * float(price)
        except (ValueError, TypeError):
            notional = 0.0

        if notional < config.LIQ_MIN_SIZE_USD:
            continue

        direction = _liq_direction(item.get("type")) or _liq_direction(item.get("side"))
        if direction is None:
            continue

        text = (
            f"Ликвидация {coin}: {notional:,.0f}$ "
            f"({item.get('type', '?')}) на {price}"
        )
        db.insert_signal(
            coin,
            "okx-liq",
            "liq",
            direction,
            text,
            f"liq://okx/{coin}/{item.get('instId')}/{item.get('ts', '')}",
        )
        new_count += 1

    return new_count
