"""
Один цикл работы бота: собрать данные -> проверить алерты -> отправить -> выйти.
Используется в GitHub Actions (там нет постоянного процесса, запуск по расписанию).
Локально можно проверить так:  python run_once.py
"""
import html
import logging
import re

import config
import db
import logging_setup
import operations
import service
from collectors import http

logging_setup.setup_logging()
logger = logging.getLogger("futures-bot.run_once")


def send_telegram(text: str, chat_id: int | str | None = None) -> bool:
    """Транспорт: отправляет готовый текст алерта в Telegram."""
    recipient = chat_id if chat_id is not None else config.TELEGRAM_CHAT_ID
    if not (config.TELEGRAM_BOT_TOKEN and recipient):
        logger.warning("Не заданы Telegram-токен/получатель; сообщение не отправлено")
        return False
    url = f"https://api.telegram.org/bot{config.TELEGRAM_BOT_TOKEN}/sendMessage"
    try:
        resp = http.post(
            url,
            json={
                "chat_id": recipient,
                "text": text,
                "parse_mode": "HTML",
                "disable_web_page_preview": True,
            },
            timeout=15,
        )
    except Exception as e:  # noqa: BLE001
        # в лог пишем только тип ошибки: текст исключения может содержать URL с токеном
        logger.error("Не удалось отправить алерт в Telegram: %s", type(e).__name__)
        return False
    if resp.status_code != 200:
        logger.error("Telegram вернул HTTP %s", resp.status_code)
        return False
    try:
        return bool(resp.json().get("ok"))
    except (ValueError, AttributeError):
        return False


def notify(text: str) -> None:
    """Функция-нотификатор, которую сервисный слой получает извне."""
    alert = db.get_alert_by_message(text)
    match = re.search(r"<b>([A-Z0-9]+)</b>", text)
    coin = alert["coin"] if alert else (match.group(1) if match else None)
    recipients = {chat for chat, _ in db.get_all_subscribed_chats(coin)} if coin else set()
    if config.TELEGRAM_CHAT_ID:
        recipients.add(int(config.TELEGRAM_CHAT_ID))
    success = sum(send_telegram(text, chat) for chat in recipients)
    if alert:
        db.mark_alert_delivery(alert["id"], success > 0, success, len(recipients) - success)
    logger.info("Доставлено %d/%d: %s", success, len(recipients), text.splitlines()[0])


def send_heartbeat(text: str) -> bool:
    recipients = {chat for chat, _ in db.get_all_subscribed_chats()}
    if config.TELEGRAM_CHAT_ID:
        recipients.add(int(config.TELEGRAM_CHAT_ID))
    results = [send_telegram(text, chat) for chat in recipients]
    return any(results)


def daily_maintenance() -> None:
    try:
        operations.backup_database()
    except Exception as exc:  # noqa: BLE001
        logger.error("Ошибка бэкапа: %s", operations.safe_error(exc))
    try:
        if operations.daily_report_due():
            import reports
            if send_heartbeat(html.escape(reports.daily_text())):
                operations.mark_daily_report_sent()
    except Exception as exc:  # noqa: BLE001
        logger.error("Ошибка ежедневного отчёта: %s", operations.safe_error(exc))


def main():
    db.init_db()
    outcome = operations.run_collection_cycle(service.collect_signals)
    if outcome.result is not None:
        result = outcome.result
        logger.info("Собрано сигналов: %s; снапшотов=%d", result.counts, getattr(result, "market_snapshots", 0))
        for text in result.alerts:
            try:
                notify(text)
            except Exception as exc:  # noqa: BLE001
                logger.error("Ошибка доставки: %s", operations.safe_error(exc))
    if outcome.heartbeat and send_heartbeat(outcome.heartbeat):
        operations.mark_heartbeat_sent()
    daily_maintenance()
    db.prune_old()
    return 0 if outcome.successful else 1


if __name__ == "__main__":
    raise SystemExit(main())
