"""Тесты команд бумажного счёта: /paper и /paper close (Фаза 2)."""
import pytest

import config
import paper


def test_format_account_shows_balance(temp_db):
    text = paper.format_account()
    assert "Бумажный счёт" in text
    assert f"{config.PAPER_INITIAL_BALANCE_USD:.2f}$" in text
    assert "Свободно" in text


def test_format_account_empty_state(temp_db):
    """Без сделок отчёт показывает нулевой портфель и не падает."""
    text = paper.format_account()
    assert "Открыто позиций: 0" in text
    assert "+0.00$" in text  # PnL в <b>...</b> разрывает строку


def test_request_close_unknown_id_returns_none(temp_db):
    assert paper.request_close(999) is None