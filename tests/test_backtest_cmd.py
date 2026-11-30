"""Тесты команды /backtest: отчёт о точности прогнозов (Фаза 1)."""
import backtest
import bot


def test_format_backtest_report_renders_horizons():
    """Из словаря backtest.analyze() получается читаемый текст по горизонтам."""
    report = {
        "source": "alerts", "total": 10, "horizon": "all",
        "horizons": {
            "1h": {"total": 10, "evaluated": 8, "successful": 5,
                   "accuracy_pct": 62.5, "expected_net_return_pct": 1.2,
                   "profit_factor": 1.42},
            "4h": {"total": 10, "evaluated": 0, "successful": 0,
                   "accuracy_pct": None, "expected_net_return_pct": None,
                   "profit_factor": None},
        },
    }
    text = bot.format_backtest_report(report)
    assert "1h" in text
    assert "сработало 5/8" in text
    assert "62%" in text
    assert "PF: 1.42" in text
    # пустой горизонт не рендерится
    assert "4h" not in text


def test_format_backtest_report_empty():
    assert "проверено 0" in bot.format_backtest_report({"horizons": {}})


def test_alert_log_summary_empty_db(temp_db):
    """Пустой журнал алертов даёт честную сводку, а не падение."""
    text = bot._alert_log_summary()
    assert "принято 0" in text