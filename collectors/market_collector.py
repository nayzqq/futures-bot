"""
Собирает объективные рыночные метрики по фьючерсам напрямую с бирж:
цену, funding rate, open interest, long/short ratio. Публичные эндпоинты,
ключ не нужен.

Bybit - основной источник (обычно не блокирует облачные IP).
OKX - fallback, если Bybit недоступен.
Binance - третий fallback: локально с домашнего IP работает нормально,
но на IP облачных дата-центров отдаёт 451 "restricted location", поэтому
для хостинга на VPS он может быть недоступен. Это не мешает: Bybit+OKX
справляются сами.
"""
import time
import logging
import math
from datetime import datetime, timezone
from concurrent.futures import ThreadPoolExecutor, as_completed

import db
from collectors import http
import config

logger = logging.getLogger("futures-bot.collectors.market")

BYBIT_TICKERS_URL = "https://api.bybit.com/v5/market/tickers"
BYBIT_LSR_URL = "https://api.bybit.com/v5/market/account-ratio"
OKX_TICKER_URL = "https://www.okx.com/api/v5/market/ticker"
OKX_FUNDING_URL = "https://www.okx.com/api/v5/public/funding-rate"
OKX_OI_URL = "https://www.okx.com/api/v5/public/open-interest"
OKX_LSR_URL = "https://www.okx.com/api/v5/rubik/stat/contracts/long-short-account-ratio"
BINANCE_EXCHANGE_INFO = "https://fapi.binance.com/fapi/v1/exchangeInfo"
BINANCE_TICKER_URL = "https://fapi.binance.com/fapi/v1/ticker/24hr"
BINANCE_FUNDING_URL = "https://fapi.binance.com/fapi/v1/premiumIndex"
BINANCE_OI_URL = "https://fapi.binance.com/fapi/v1/openInterest"
BINANCE_BOOK_URL = "https://fapi.binance.com/fapi/v1/ticker/bookTicker"
BINANCE_LSR_URL = "https://fapi.binance.com/futures/data/globalLongShortAccountRatio"
MEXC_TICKER_URL = "https://contract.mexc.com/api/v1/contract/ticker"
MEXC_CONTRACTS_URL = "https://contract.mexc.com/api/v1/contract/detail"

REQUEST_TIMEOUT = 10

# объективный тренд long/short ratio: >1.5 лонги, <0.67 шорты
LSR_HIGH = 1.5
LSR_LOW = 0.67

# набор символов Binance USDT-perp, чтобы не слать запросы по несуществующим
_binance_symbols: dict | None = None

# кэш метрик MEXC (весь список тикеров одним запросом), заполняется в collect()
_mexc_cache: dict | None = None


def _number(value):
    """Unknown metrics stay NULL; reject NaN/Infinity from malformed payloads."""
    try:
        result = float(value)
        return result if math.isfinite(result) else None
    except (TypeError, ValueError):
        return None


def _timestamp(value):
    try:
        return datetime.fromtimestamp(float(value) / 1000, tz=timezone.utc)
    except (TypeError, ValueError, OverflowError, OSError):
        return None


def _metrics(price, funding, oi, volume=None, oi_usd=None, bid=None, ask=None, ts=None):
    price, funding, oi = _number(price), _number(funding), _number(oi)
    if price is None or price <= 0:
        return None
    bid, ask = _number(bid), _number(ask)
    spread = None
    if bid and ask and 0 < bid <= ask:
        spread = (ask - bid) / ((ask + bid) / 2) * 100
    return {
        "price": price,
        "funding_rate": funding * 100 if funding is not None else None,
        "open_interest": oi,
        "volume_24h_usd": _number(volume),
        "open_interest_usd": _number(oi_usd),
        "bid": bid, "ask": ask, "spread_pct": spread,
        "observed_at": _timestamp(ts),
    }


def _optional_json(url, params):
    """One unavailable auxiliary endpoint must not discard a usable price."""
    try:
        return http.get(url, params=params, timeout=REQUEST_TIMEOUT).json()
    except Exception:  # noqa: BLE001
        return {}


def _binance_symbol_map() -> dict:
    """{TICKER: SYMBOL} доступных USDT-перпетуалов Binance. Кэшируем на сессию."""
    global _binance_symbols
    if _binance_symbols is not None:
        return _binance_symbols
    syms = {}
    try:
        data = http.get(BINANCE_EXCHANGE_INFO, timeout=REQUEST_TIMEOUT).json()
        for s in data.get("symbols", []):
            if s.get("quoteAsset") == "USDT" and s.get("contractType") == "PERPETUAL":
                base = s.get("baseAsset", "")
                syms[base.upper()] = s["symbol"]
    except Exception as e:  # noqa: BLE001
        logger.warning("Binance exchangeInfo недоступен: %s", type(e).__name__)
    # A temporary outage must not cache an empty exchange forever.
    if syms:
        _binance_symbols = syms
    return syms


def _fetch_bybit(coin: str):
    symbol = f"{coin}USDT"
    try:
        resp = http.get(BYBIT_TICKERS_URL, params={"category": "linear", "symbol": symbol})
        data = resp.json()
        items = data.get("result", {}).get("list", [])
        if not items:
            return None
        item = items[0]
        return _metrics(
            item.get("lastPrice"), item.get("fundingRate"), item.get("openInterest"),
            item.get("turnover24h"), item.get("openInterestValue"),
            item.get("bid1Price"), item.get("ask1Price"), data.get("time"),
        )
    except (Exception, ValueError, KeyError, TypeError):  # noqa: BLE001
        return None


def _fetch_okx(coin: str):
    inst_id = f"{coin}-USDT-SWAP"
    try:
        price_resp = http.get(OKX_TICKER_URL, params={"instId": inst_id})
        price_data = price_resp.json().get("data", [])
        if not price_data:
            return None
        ticker = price_data[0]
        price = float(ticker["last"])
        funding_data = _optional_json(OKX_FUNDING_URL, {"instId": inst_id}).get("data", [])
        oi_data = _optional_json(OKX_OI_URL, {"instId": inst_id}).get("data", [])
        funding = funding_data[0].get("fundingRate") if funding_data else None
        oi = oi_data[0] if oi_data else {}
        # For SWAP, volCcy24h is BASE currency, whereas oiUsd is already USD.
        base_volume = _number(ticker.get("volCcy24h"))
        return _metrics(
            price, funding, oi.get("oi"),
            base_volume * price if base_volume is not None else None, oi.get("oiUsd"),
            ticker.get("bidPx"), ticker.get("askPx"), ticker.get("ts"),
        )
    except (Exception, ValueError, KeyError, TypeError, IndexError):  # noqa: BLE001
        return None


def _fetch_binance(coin: str):
    """Возвращает метрики с Binance USDT-perp, если контракт существует."""
    sym_map = _binance_symbol_map()
    symbol = sym_map.get(coin.upper())
    if symbol is None:
        return None
    try:
        data = http.get(BINANCE_TICKER_URL, params={"symbol": symbol}).json()
        # ticker/24hr has neither funding nor openInterest: these are separate APIs.
        funding = _optional_json(BINANCE_FUNDING_URL, {"symbol": symbol})
        oi = _optional_json(BINANCE_OI_URL, {"symbol": symbol})
        book = _optional_json(BINANCE_BOOK_URL, {"symbol": symbol})
        price = _number(data.get("lastPrice"))
        amount = _number(oi.get("openInterest"))
        return _metrics(
            price, funding.get("lastFundingRate"), amount, data.get("quoteVolume"),
            amount * price if amount is not None and price is not None else None,
            book.get("bidPrice"), book.get("askPrice"), data.get("closeTime"),
        )
    except (Exception, ValueError, KeyError, TypeError):  # noqa: BLE001
        return None


def _refresh_mexc_cache():
    """Тянет весь список USDT-perp тикеров MEXC одним запросом и кладёт в кэш.
    Ключ - тикер без суффикса (BTC_USDT -> BTC). Возвращает dict или пустой.
    MEXC хорошо покрывает ноунеймы (листит новинки раньше Binance), поэтому
    это отличный 4-й источник для монет, которых нет на Bybit/OKX/Binance."""
    global _mexc_cache
    try:
        data = http.get(MEXC_TICKER_URL, timeout=REQUEST_TIMEOUT).json()
        details = _optional_json(MEXC_CONTRACTS_URL, {}).get("data", [])
        if isinstance(details, dict):
            details = [details]
        sizes = {row.get("symbol"): _number(row.get("contractSize")) for row in details}
        parsed = {}
        items = data.get("data", [])
        if isinstance(items, dict):
            items = [items]
        for item in items:
            symbol = item.get("symbol", "")
            if not symbol.endswith("_USDT"):
                continue
            base = symbol[:-5]  # убираем "_USDT"
            try:
                price = _number(item.get("lastPrice"))
                oi = _number(item.get("holdVol"))
                size = sizes.get(symbol)
                # holdVol is CONTRACTS. Multiplying just by price overstates OI
                # (e.g. BTC contractSize=0.0001). Missing size stays unknown.
                oi_usd = oi * size * price if oi is not None and size and price else None
                metrics = _metrics(
                    price, item.get("fundingRate"), oi, item.get("amount24"), oi_usd,
                    item.get("bid1"), item.get("ask1"), item.get("timestamp"),
                )
                if metrics is not None:
                    parsed[base] = metrics
            except (ValueError, KeyError, TypeError):
                continue
        _mexc_cache = parsed
        logger.info("MEXC: получено %d USDT-perp тикеров", len(parsed))
    except Exception as e:  # noqa: BLE001
        logger.warning("MEXC недоступен: %s", type(e).__name__)
        _mexc_cache = {}


def _fetch_mexc(coin: str):
    """Возвращает метрики из кэша MEXC (кэш заполняется в collect())."""
    if _mexc_cache is None:
        return None
    return _mexc_cache.get(coin.upper())


def _track_new_listings(exchange: str, symbols: set) -> list:
    """Фиксирует свежие листинги: сравнивает текущий набор символов биржи
    с уже известными в БД и возвращает список новоприбывших. Новые символы
    сразу сохраняются (в следующем прогоне они считаются старыми) и пишутся
    как market-сигнал 'свежий листинг' - по новой монете часто бывает первый
    резкий скачок цены. Возвращает список новых тикеров (пуст, если ничего).

    ВАЖНО: при первом прогоне (таблица ещё пустая) сигналы НЕ создаются -
    мы просто сохраняем базовую линию всех символов. Иначе каждая монета,
    которая вообще когда-либо была на бирже, показалась бы «свежим листингом»."""
    known = db.get_known_listings(exchange)
    new_symbols = sorted(symbols - known)
    if not new_symbols:
        return []

    # первый раз видим биржу целиком - записываем базовую линию без сигналов
    if not known:
        db.record_listings(exchange, symbols)
        logger.info(
            "%s: базовая линия списка симвоls установлена (%d тикеров)",
            exchange, len(symbols),
        )
        return []

    db.record_listings(exchange, symbols)
    logger.info("Новые листинги на %s: %s", exchange, ", ".join(new_symbols))
    for symbol in new_symbols:
        # направление неизвестно, но факт листинга - bullish-событие
        # (новая монета, рынок её только открывает)
        db.insert_signal(
            symbol, exchange, "market", "up",
            f"Свежий листинг на {exchange}: {symbol} (USDT-perp только появился)",
            _make_url(exchange, symbol, "listing"),
            price_at_signal=(_fetch_mexc(symbol) or {}).get("price") if exchange == "mexc" else None,
            exchange=exchange,
        )
    return new_symbols


def _fetch_lsr_okx(coin: str) -> float | None:
    """Long/short ratio (account ratio) с OKX. >1.5 = перекос в лонги."""
    try:
        data = http.get(OKX_LSR_URL, params={"ccy": coin.upper(), "period": "5m"}).json()
        rows = data.get("data", [])
        if not rows:
            return None
        # This endpoint returns [timestamp, ratio] arrays, not objects.
        return float(rows[0][1]) or None
    except (Exception, ValueError, KeyError, TypeError, IndexError):  # noqa: BLE001
        return None


def _fetch_lsr_bybit(coin: str) -> float | None:
    symbol = f"{coin}USDT"
    try:
        data = http.get(
            BYBIT_LSR_URL,
            params={"category": "linear", "symbol": symbol, "period": "5min", "limit": "1"},
        ).json()
        rows = data.get("result", {}).get("list", [])
        if not rows:
            return None
        # Bybit отдаёт {buyRatio, sellRatio}; ratio = buy/sell
        buy = float(rows[0].get("buyRatio", 0))
        sell = float(rows[0].get("sellRatio", 0))
        if sell == 0:
            return None
        return buy / sell
    except (Exception, ValueError, KeyError, TypeError, IndexError, ZeroDivisionError):  # noqa: BLE001
        return None


def _get_metrics(coin: str):
    """Пробует Bybit -> OKX -> Binance -> MEXC-кэш.
    Возвращает (exchange, metrics) или (None, None)."""
    metrics = _fetch_bybit(coin)
    if metrics is not None:
        return "bybit", metrics
    metrics = _fetch_okx(coin)
    if metrics is not None:
        return "okx", metrics
    metrics = _fetch_binance(coin)
    if metrics is not None:
        return "binance", metrics
    metrics = _fetch_mexc(coin)
    if metrics is not None:
        return "mexc", metrics
    return None, None


def _make_url(exchange: str, coin: str, metric: str) -> str:
    # уникальный "url" на каждый снимок, чтобы не попасть под dedup-индекс
    return f"market://{exchange}/{coin}/{metric}/{time.time_ns()}"


def _process_coin(coin: str) -> int:
    """Один снапшот по одной монете. Возвращает число новых market-сигналов."""
    # тикеры с не-буквенно-цифровыми символами (например "FIGR_HELOC") - мусор
    if not coin.isalnum():
        return 0

    exchange, metrics = _get_metrics(coin)
    if metrics is None:
        logger.warning("%s: не удалось получить метрики ни с одной биржи", coin)
        return 0

    db.insert_market_snapshot(
        coin, exchange, metrics["price"], metrics["funding_rate"], metrics["open_interest"],
        **{key: metrics.get(key) for key in (
            "volume_24h_usd", "open_interest_usd", "bid", "ask", "spread_pct", "observed_at"
        )},
    )

    prev = db.get_snapshot_near(coin, exchange, config.ALERT_WINDOW_MINUTES)
    if prev is None:
        return 0  # пока не с чем сравнивать

    new_count = 0
    price_change_pct = None
    if prev["price"]:
        price_change_pct = (metrics["price"] - prev["price"]) / prev["price"] * 100

    oi_change_pct = None
    if prev["open_interest"] and metrics["open_interest"] is not None:
        oi_change_pct = (
            (metrics["open_interest"] - prev["open_interest"]) / prev["open_interest"] * 100
        )

    funding_now = metrics.get("funding_rate")
    funding_prev = prev["funding_rate"]

    def emit(direction, text, metric):
        return int(db.insert_signal(
            coin, exchange, "market", direction, text, _make_url(exchange, coin, metric),
            price_at_signal=metrics["price"], exchange=exchange,
        ))

    # 1) резкое движение цены
    if price_change_pct is not None and abs(price_change_pct) >= config.MARKET_PRICE_SPIKE_PCT:
        direction = "up" if price_change_pct > 0 else "down"
        text = f"Цена {coin} изменилась на {price_change_pct:+.2f}% за {config.ALERT_WINDOW_MINUTES} мин ({exchange})"
        new_count += emit(direction, text, "price")

    # 2) резкий рост/падение open interest - направление по цене
    if (
        oi_change_pct is not None
        and abs(oi_change_pct) >= config.MARKET_OI_SPIKE_PCT
        and price_change_pct is not None
        and price_change_pct != 0
    ):
        direction = "up" if price_change_pct > 0 else "down"
        text = (
            f"Open Interest {coin} изменился на {oi_change_pct:+.2f}% за "
            f"{config.ALERT_WINDOW_MINUTES} мин, цена {price_change_pct:+.2f}% ({exchange})"
        )
        new_count += emit(direction, text, "oi")

    # 3) экстремальный funding rate (абсолютный перекос)
    if funding_now is not None and abs(funding_now) >= config.MARKET_FUNDING_EXTREME_PCT:
        direction = "up" if funding_now > 0 else "down"
        text = f"Funding rate {coin} экстремальный: {funding_now:+.3f}% ({exchange})"
        new_count += emit(direction, text, "funding")

    # 4) резкий скачок funding rate за окно (не только абсолют, но и дельта)
    if (
        funding_now is not None
        and funding_prev is not None
        and funding_prev != 0
        and abs(funding_now - funding_prev) >= config.MARKET_FUNDING_EXTREME_PCT
    ):
        direction = "up" if (funding_now - funding_prev) > 0 else "down"
        text = (
            f"Funding rate {coin} скакнул с {funding_prev:+.3f}% до {funding_now:+.3f}% "
            f"({exchange})"
        )
        new_count += emit(direction, text, "funding_delta")

    # 5) перекос long/short ratio (объективный тренд толпы)
    lsr = _fetch_lsr_bybit(coin) or _fetch_lsr_okx(coin)
    if lsr is not None:
        if lsr >= LSR_HIGH:
            new_count += emit(
                "up",
                f"Long/short ratio {coin}={lsr:.2f} - перекос в лонги",  # noqa: E501
                "lsr",
            )
        elif lsr <= LSR_LOW:
            new_count += emit(
                "down",
                f"Long/short ratio {coin}={lsr:.2f} - перекос в шорты",
                "lsr",
            )

    return new_count


def collect(tracked_tickers: set, max_workers: int = 8):
    """Параллельно собирает данные по всем монетам с ретраями.
    Сначала обновляем кэш MEXC (весь список тикеров одним запросом), чтобы
    монеты, которых нет на Bybit/OKX/Binance (ноунеймы), тоже получали метрики.
    Также фиксируем свежие листинги MEXC (новые символы на бирже)."""
    _refresh_mexc_cache()
    _track_new_listings("mexc", set(_mexc_cache.keys()))
    new_count = 0
    with ThreadPoolExecutor(max_workers=max_workers) as pool:
        futures = {pool.submit(_process_coin, coin): coin for coin in tracked_tickers}
        for fut in as_completed(futures):
            try:
                new_count += fut.result()
            except Exception as e:  # noqa: BLE001 - не роняем весь цикл из-за одной монеты
                logger.error("ошибка в потоке для %s: %s", futures[fut], type(e).__name__)
    return new_count


def probe() -> dict:
    """Одна пробная проверка доступности бирж с текущего IP (для логов)."""
    result = {}
    checks = {
        "bybit": (BYBIT_TICKERS_URL, {"category": "linear", "symbol": "BTCUSDT"}),
        "okx": (OKX_TICKER_URL, {"instId": "BTC-USDT-SWAP"}),
        "binance": (BINANCE_TICKER_URL, {"symbol": "BTCUSDT"}),
        "mexc": (MEXC_TICKER_URL, None),
    }
    for name, (url, params) in checks.items():
        try:
            resp = http.get(url, params=params, retries=1)
            result[name] = f"HTTP {resp.status_code}"
        except Exception as e:  # noqa: BLE001
            result[name] = type(e).__name__
    return result


def get_metrics_sync(coin: str) -> dict | None:
    """Однократный запрос текущих метрик по одной монете (для команды /coin)."""
    _, metrics = _get_metrics(coin)
    return metrics
