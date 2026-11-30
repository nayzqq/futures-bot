"""
Сервисный слой: один цикл сбора сигналов и проверки алертов.

Модуль не знает, как именно доставляются уведомления: он принимает функцию
notifier, поэтому его можно использовать и в консольном запуске (run_once.py),
и в тестах с заглушкой вместо Telegram.
"""
import logging
from dataclasses import dataclass, field

import alert_engine
import config
import db
import markets
import paper
from collectors import (
    feargreed_collector,
    liq_collector,
    market_collector,
    reddit_collector,
    rss_collector,
)

logger = logging.getLogger("futures-bot.service")


@dataclass
class CycleResult:
    """Итог одного цикла: сколько сигналов собрано и какие алерты найдены."""

    counts: dict = field(default_factory=dict)
    alerts: list = field(default_factory=list)
    market_snapshots: int = 0


def probe_exchanges() -> dict:
    """Проверяет доступность бирж с текущего IP (для диагностики в логах)."""
    return market_collector.probe()


def collect_signals(aliases: dict | None = None,
                    tracked: set | None = None) -> CycleResult:
    """Собирает данные из всех источников и проверяет условия алертов."""
    if aliases is None:
        aliases = markets.get_top10_aliases(fallback=config.COIN_ALIASES)
    if tracked is None:
        tracked = set(aliases.keys())

    # Подписки на монеты вне топ-10: /sub должен реально добавлять монету
    # в сбор, иначе алерты по ноунеймам (то, ради чего мы это делаем)
    # никогда не сработают. Добавляем тикер в tracked и алиас в словарь.
    subscribed = db.get_all_subscribed_coins()
    if subscribed:
        # алиас для подписанной монеты: её тикер в нижнем регистре (ищем по нему в тексте)
        for coin in subscribed:
            if coin not in aliases:
                aliases[coin] = [coin.lower()]
            tracked.add(coin)

    # исключаем тикеры, у которых нет фьючерсного контракта (стейблкоины,
    # обёрнутые токены и мусорные из топ-10) - иначе каждый цикл долбимся
    # на биржи впустую и забиваем БД сигналами по "монетам" вроде USDT.
    valid = {t for t in tracked if not _excluded(t)}
    if valid != tracked:
        logger.info("Исключено из трекинга (нет фьючерса/не монета): %s",
                    sorted(tracked - valid))

    snapshots_before = db.snapshot_count()
    counts = {
        "market": market_collector.collect(valid),
        "rss": rss_collector.collect(aliases),
        "reddit": reddit_collector.collect(aliases),
        "liq": liq_collector.collect(valid),
    }
    feargreed_collector.fetch()

    alerts = alert_engine.check_alerts(sorted(valid))
    # Фаза 2: бумажный счёт живёт в том же цикле — открываем позиции по
    # свежим принятым алертам и закрываем по стопу/тейку/таймауту.
    if getattr(config, "PAPER_ENABLED", True):
        try:
            paper.open_for_new_alerts()
            paper.update_open_positions()
        except Exception as exc:  # noqa: BLE001 - счёт не должен ронять сбор
            logger.error("Бумажный счёт: %s", operations.safe_error(exc))
    return CycleResult(counts=counts, alerts=alerts,
                       market_snapshots=db.snapshot_count() - snapshots_before)


def _excluded(ticker: str) -> bool:
    return ticker.upper() in config.EXCLUDE_TICKERS


def run_cycle(notifier=None) -> CycleResult:
    """Полный цикл: собрать -> проверить -> отдать алерты в notifier."""
    result = collect_signals()
    if notifier is not None:
        for text in result.alerts:
            notifier(text)
    return result
