"""
Настройка логирования в файл + консоль.

Все сообщения пишутся и в консоль, и (опционально) в файл LOG_FILE из
config. Папку для файла создаём при первом запуске. Точка входа вызывает
setup_logging() один раз в начале main / run_once.
"""
import logging
import logging.handlers
import os
import re

import config


def redact_secrets(text: str) -> str:
    """Never persist Telegram credentials from requests/aiogram exceptions."""
    token = config.TELEGRAM_BOT_TOKEN
    if token:
        text = text.replace(token, "[REDACTED]")
    return re.sub(r"\b\d{5,}:[A-Za-z0-9_-]{20,}", "[REDACTED]", text)


class SecretFilter(logging.Filter):
    def filter(self, record: logging.LogRecord) -> bool:
        record.msg = redact_secrets(record.getMessage())
        record.args = ()
        if record.exc_info:
            record.exc_text = redact_secrets(logging.Formatter().formatException(record.exc_info))
            record.exc_info = None
        if record.exc_text:
            record.exc_text = redact_secrets(record.exc_text)
        if record.stack_info:
            record.stack_info = redact_secrets(record.stack_info)
        return True


def setup_logging(level: int = logging.INFO) -> None:
    root = logging.getLogger()
    if root.handlers:  # уже настроено кем-то - не дублируем
        for handler in root.handlers:
            if not any(isinstance(item, SecretFilter) for item in handler.filters):
                handler.addFilter(SecretFilter())
        return

    root.setLevel(level)
    fmt = logging.Formatter(
        "%(asctime)s %(levelname)-7s %(name)s: %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
    )

    console = logging.StreamHandler()
    console.setFormatter(fmt)
    console.addFilter(SecretFilter())
    root.addHandler(console)

    if config.LOG_FILE:
        try:
            os.makedirs(os.path.dirname(config.LOG_FILE) or ".", exist_ok=True)
            file = logging.handlers.RotatingFileHandler(
                config.LOG_FILE,
                maxBytes=2_000_000,
                backupCount=3,
                encoding="utf-8",
            )
            file.setFormatter(fmt)
            file.addFilter(SecretFilter())
            root.addHandler(file)
        except OSError as e:
            print(f"[logging] не удалось создать файл лога {config.LOG_FILE}: {e}")
