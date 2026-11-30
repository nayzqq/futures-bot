import config


def risk_calc(budget_usd: float, stop_pct: float) -> float:
    """Команда /position не тестируется напрямую (бот-модуль), но эта же
    арифметика вынесена сюда для проверки: сколько денег под риском."""
    return budget_usd * stop_pct / 100.0


def test_risk_amount_low_stop():
    assert risk_calc(500, 1.0) == 5.0


def test_risk_amount_big_stop():
    assert risk_calc(500, 5.0) == 25.0


def test_risk_amount_zero_budget():
    assert risk_calc(0, 3.0) == 0.0


def test_posconfig_defaults_are_positive():
    assert config.POSITION_DEFAULT_AMOUNT_USD > 0
    assert config.POSITION_DEFAULT_RISK_PCT > 0