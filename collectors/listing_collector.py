"""Public futures listing discovery for Gate.io and Bitget.

Both endpoints are unauthenticated. A failed venue is isolated and never
turns a listing into a trading signal by itself; listings are evidence to be
measured and watched for 48 hours.
"""
import logging

from collectors import http
import db

logger = logging.getLogger("futures-bot.collectors.listings")
GATE_URL = "https://api.gateio.ws/api/v4/futures/usdt/contracts"
BITGET_URL = "https://api.bitget.com/api/v2/mix/market/contracts"


def _base(value):
    text = str(value or "").upper()
    for suffix in ("_USDT", "USDT", "-USDT-SWAP"):
        if text.endswith(suffix):
            return text[:-len(suffix)]
    return text.split("_")[0].split("-")[0]


def _fetch_gate():
    data = http.get(GATE_URL, timeout=10).json()
    result = {}
    for item in data if isinstance(data, list) else []:
        coin = _base(item.get("name"))
        if coin:
            result[coin] = {"price": item.get("mark_price"), "volume": item.get("volume_24h_quote")}
    return result


def _fetch_bitget():
    payload = http.get(BITGET_URL, params={"productType": "USDT-FUTURES"}, timeout=10).json()
    result = {}
    for item in payload.get("data", []) if isinstance(payload, dict) else []:
        coin = _base(item.get("symbol"))
        if coin:
            result[coin] = {"price": item.get("lastPr"), "volume": item.get("usdtVolume")}
    return result


def collect() -> dict:
    counts = {}
    for exchange, fetch in (("gate", _fetch_gate), ("bitget", _fetch_bitget)):
        try:
            values = fetch()
            known = db.get_known_listings(exchange)
            new = set(values) - known
            db.record_listings(exchange, set(values), is_new=bool(known), metadata=values)
            counts[exchange] = len(new)
            if new:
                logger.info("Новые листинги %s: %s", exchange, ", ".join(sorted(new)))
        except Exception as exc:  # noqa: BLE001
            counts[exchange] = 0
            logger.warning("Листинги %s недоступны: %s", exchange, type(exc).__name__)
    return counts
