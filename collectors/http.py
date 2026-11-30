"""
Общий HTTP-хелпер с ретраями и backoff для коллекторов.

Внешние биржи и источники периодически отдают 429/5xx/таймаут. Вместо того
чтобы каждый коллектор писал свой цикл повторов, пользуемся одним здесь -
и единообразно логируем разовые сбои как предупреждение, а не панику.
"""
import logging
import time

import requests

import config

logger = logging.getLogger("futures-bot.http")

DEFAULT_TIMEOUT = 10


def get(url: str, params=None, timeout: int = DEFAULT_TIMEOUT,
        retries: int | None = None, retry_backoff: int | None = None, **kwargs) -> requests.Response:
    """GET с повторными попытками. Бросает последнюю ошибку после retries попыток."""
    retries = config.HTTP_RETRIES if retries is None else retries
    retry_backoff = config.HTTP_RETRY_BACKOFF_SECONDS if retry_backoff is None else retry_backoff

    last_exc = None
    for attempt in range(1, retries + 1):
        try:
            resp = requests.get(url, params=params, timeout=timeout, **kwargs)
            resp.raise_for_status()
            return resp
        except requests.RequestException as e:
            last_exc = e
            if attempt < retries:
                # ретраим на таймаут/сетевые ошибки и на 429/5xx, не на 4xx-по-сути
                status = getattr(e.response, "status_code", None)
                transient = status is None or status in (429,) or status >= 500
                if not transient:
                    raise
                logger.warning(
                    "GET %s попытка %d/%d не удалась: %s; пауза %dc",
                    url, attempt, retries, type(e).__name__, retry_backoff,
                )
                time.sleep(retry_backoff)
    raise last_exc


def post(url: str, json=None, timeout: int = DEFAULT_TIMEOUT,
         retries: int | None = None, retry_backoff: int | None = None, **kwargs) -> requests.Response:
    """POST с повторными попытками (нужен для run_once отправки в Telegram)."""
    retries = config.HTTP_RETRIES if retries is None else retries
    retry_backoff = config.HTTP_RETRY_BACKOFF_SECONDS if retry_backoff is None else retry_backoff

    last_exc = None
    for attempt in range(1, retries + 1):
        try:
            resp = requests.post(url, json=json, timeout=timeout, **kwargs)
            resp.raise_for_status()
            return resp
        except requests.RequestException as e:
            last_exc = e
            if attempt < retries:
                status = getattr(e.response, "status_code", None)
                transient = status is None or status in (429,) or status >= 500
                if not transient:
                    raise
                time.sleep(retry_backoff)
    raise last_exc