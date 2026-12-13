"""
Получаем актуальный топ-10 монет по капитализации через публичный
CoinGecko API (ключ не нужен). Результат кэшируем на диск на 24 часа,
чтобы не дёргать API на каждый цикл сборщика.
"""
import json
import os
import time
from urllib.parse import urlparse
import requests

import config

CACHE_FILE = os.path.join(config.DATA_DIR, "top10_cache.json")
CACHE_TTL_SECONDS = 24 * 60 * 60
_coin_images: dict[str, str] = {}

COINGECKO_URL = (
    "https://api.coingecko.com/api/v3/coins/markets"
    "?vs_currency=usd&order=market_cap_desc&per_page={count}&page=1"
)


def _safe_image_url(value) -> bool:
    if not isinstance(value, str):
        return False
    parsed = urlparse(value)
    host = parsed.hostname
    return bool(
        parsed.scheme == "https"
        and host
        and (host == "coingecko.com" or host.endswith(".coingecko.com"))
    )


def _fetch_from_api() -> tuple[dict, dict]:
    resp = requests.get(
        COINGECKO_URL.format(count=config.TOP_COINS_COUNT), timeout=15
    )
    resp.raise_for_status()
    data = resp.json()
    aliases = {}
    images = {}
    for coin in data:
        symbol = coin["symbol"].upper()
        name = coin["name"].lower()
        aliases[symbol] = list({symbol.lower(), name})
        image = coin.get("image")
        if _safe_image_url(image):
            images.setdefault(symbol, image)
    return aliases, images


def get_top10_aliases(fallback: dict) -> dict:
    """Возвращает {TICKER: [варианты упоминания в тексте]}.
    При ошибке сети / API — используем fallback-список из config.py."""
    global _coin_images
    cached_aliases = None
    if os.path.exists(CACHE_FILE):
        try:
            with open(CACHE_FILE, "r", encoding="utf-8") as f:
                cached = json.load(f)
            raw_images = cached.get("images", {})
            _coin_images = {
                symbol.upper(): image for symbol, image in raw_images.items()
                if _safe_image_url(image)
            } if isinstance(raw_images, dict) else {}
            if time.time() - cached.get("ts", 0) < CACHE_TTL_SECONDS:
                cached_aliases = cached["aliases"]
                if "images" in cached:
                    return cached_aliases
        except (json.JSONDecodeError, KeyError, OSError):
            pass

    try:
        aliases, images = _fetch_from_api()
    except (requests.RequestException, ValueError, KeyError):
        return cached_aliases if cached_aliases is not None else fallback

    _coin_images = images
    try:
        with open(CACHE_FILE, "w", encoding="utf-8") as f:
            json.dump({"ts": time.time(), "aliases": aliases, "images": images}, f)
    except OSError:
        pass

    return aliases


def get_coin_image_url(symbol: str) -> str | None:
    """Return a cached HTTPS CoinGecko image URL for a tracked ticker."""
    return _coin_images.get(symbol.upper())
