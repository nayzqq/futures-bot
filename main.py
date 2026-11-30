import asyncio
import logging
from datetime import datetime, timezone

from apscheduler.schedulers.asyncio import AsyncIOScheduler

import config
import db
import logging_setup
import operations
import service
import bot as telegram
from bot import bot, dp, send_alert

logging_setup.setup_logging()
logger = logging.getLogger("futures-bot.main")

# Сколько раз и с какой паузой пробуем подключиться к Telegram poll.
# api.telegram.org с некоторых домашних/облачных IP таймаутит (превышен
# таймаут семафора) первое время - бот должен пережить такие всплески, а не
# падать сразу после старта.
POLL_START_BACKOFF_SECONDS = 15
_daily_lock = asyncio.Lock()


async def collect_and_check():
    """Protect the scheduler and keep blocking HTTP/SQLite off the event loop."""
    try:
        outcome = await asyncio.to_thread(operations.run_collection_cycle, service.collect_signals)
        if outcome.result is not None:
            result = outcome.result
            logger.info(
                "Собрано сигналов: market=%d rss=%d reddit=%d liq=%d; снапшотов=%d",
                result.counts.get("market", 0), result.counts.get("rss", 0),
                result.counts.get("reddit", 0), result.counts.get("liq", 0),
                getattr(result, "market_snapshots", 0),
            )
            for text in result.alerts:
                try:
                    await send_alert(text)
                except Exception as exc:  # noqa: BLE001
                    logger.error("Не удалось доставить алерт: %s", operations.safe_error(exc))
        if outcome.heartbeat:
            try:
                if await telegram.send_heartbeat(outcome.heartbeat):
                    await asyncio.to_thread(operations.mark_heartbeat_sent)
            except Exception as exc:  # noqa: BLE001
                logger.error("Не удалось доставить heartbeat: %s", operations.safe_error(exc))
    except Exception as exc:  # noqa: BLE001 - includes storage failures
        logger.error("Watchdog: %s", operations.safe_error(exc))
    await daily_maintenance()


async def daily_maintenance():
    try:
        await asyncio.to_thread(operations.backup_database)
    except Exception as exc:  # noqa: BLE001
        logger.error("Ошибка бэкапа: %s", operations.safe_error(exc))
    await send_daily_report()


async def send_daily_report():
    async with _daily_lock:
        try:
            if await asyncio.to_thread(operations.daily_report_due):
                if await telegram.daily_report():
                    await asyncio.to_thread(operations.mark_daily_report_sent)
        except Exception as exc:  # noqa: BLE001
            logger.error("Ошибка ежедневного отчёта: %s", operations.safe_error(exc))


async def _start_polling_with_retries():
    """Telegram outages must not stop market collection; retry until cancelled."""
    attempt = 0
    while True:
        try:
            await dp.start_polling(bot, close_bot_session=False)
            return
        except Exception as exc:  # noqa: BLE001
            attempt += 1
            logger.error(
                "Попытка %d подключиться к Telegram не удалась: %s",
                attempt, operations.safe_error(exc),
            )
            await asyncio.sleep(min(60, POLL_START_BACKOFF_SECONDS * attempt))


def create_scheduler() -> AsyncIOScheduler:
    scheduler = AsyncIOScheduler(timezone="Europe/Moscow")
    scheduler.add_job(
        collect_and_check, "interval", seconds=config.COLLECT_INTERVAL_SECONDS,
        next_run_time=datetime.now(timezone.utc), id="collect",
        max_instances=1, coalesce=True, misfire_grace_time=config.COLLECT_INTERVAL_SECONDS,
    )
    scheduler.add_job(
        send_daily_report, "cron", hour=getattr(config, "DAILY_REPORT_HOUR", 9), minute=0,
        timezone="Europe/Moscow", id="daily", max_instances=1, coalesce=True,
        misfire_grace_time=3600,
    )
    return scheduler


async def main():
    db.init_db()
    scheduler = create_scheduler()
    scheduler.start()
    try:
        await _start_polling_with_retries()
    finally:
        scheduler.shutdown(wait=False)
        await bot.session.close()


if __name__ == "__main__":
    asyncio.run(main())
