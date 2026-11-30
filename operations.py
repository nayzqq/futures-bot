"""Persistent watchdog state, daily reports and consistent SQLite backups.

Collection health is independent of signal count: a quiet market with fresh
snapshots is healthy. A finished failed cycle still proves the worker is alive.
"""
import html
import json
import logging
import re
import sqlite3
import tempfile
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable

import config
import db
from logging_setup import redact_secrets

logger = logging.getLogger("futures-bot.operations")
MOSCOW = timezone(timedelta(hours=3), "Europe/Moscow")
STATE_SCHEMA = """
CREATE TABLE IF NOT EXISTS operational_state (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
)
"""


@dataclass
class CycleOutcome:
    result: Any = None
    successful: bool = False
    heartbeat: str | None = None


def _now(now: datetime | None = None) -> datetime:
    value = now or db.utcnow()
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)


def load_state(key: str) -> dict:
    with db.get_conn() as conn:
        conn.execute(STATE_SCHEMA)
        row = conn.execute("SELECT value FROM operational_state WHERE key = ?", (key,)).fetchone()
    return json.loads(row["value"]) if row else {}


def save_state(key: str, state: dict) -> None:
    with db.get_conn() as conn:
        conn.execute(STATE_SCHEMA)
        conn.execute(
            "INSERT INTO operational_state (key, value) VALUES (?, ?) "
            "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
            (key, json.dumps(state, ensure_ascii=False)),
        )


def safe_error(error: Exception) -> str:
    return redact_secrets(f"{type(error).__name__}: {error}")[:500]


def run_collection_cycle(collector: Callable, *, now: datetime | None = None) -> CycleOutcome:
    """Run once; preserve failure streak across restarts and GHA invocations.

    The caller delivers heartbeat text and acknowledges successful delivery.
    Failed delivery is retried next cycle; a delivered notice is sent once per
    outage. Cancellation/SystemExit deliberately propagate.
    """
    started = _now(now)
    state = load_state("collection")
    state["last_started_at"] = started.isoformat()
    save_state("collection", state)
    result = None
    try:
        result = collector()
        successful = int(getattr(result, "market_snapshots", 0)) > 0
        errors = getattr(result, "errors", []) or []
        error = "; ".join(str(item) for item in errors) or "Нет свежих данных ни от одной биржи"
        error = redact_secrets(error)[:500]
    except Exception as exc:  # noqa: BLE001 - collection must not kill the daemon
        successful = False
        error = safe_error(exc)
        logger.error("Цикл сбора не завершён: %s", error)
    completed = _now(now)
    state["last_completed_at"] = completed.isoformat()
    if successful:
        state.update(
            last_success_at=completed.isoformat(), consecutive_failures=0,
            failure_started_at=None, last_error=None, heartbeat_sent=False,
        )
    else:
        state["consecutive_failures"] = int(state.get("consecutive_failures", 0)) + 1
        state["failure_started_at"] = state.get("failure_started_at") or started.isoformat()
        state["last_error"] = error
        logger.warning("Сбор без биржевых данных, подряд: %s", state["consecutive_failures"])
    save_state("collection", state)
    heartbeat = None
    threshold = max(1, int(getattr(config, "HEARTBEAT_FAILURE_CYCLES", 3)))
    if not successful and state["consecutive_failures"] >= threshold and not state.get("heartbeat_sent"):
        since = datetime.fromisoformat(state.get("last_success_at") or state["failure_started_at"])
        minutes = max(0, int((completed - since).total_seconds() // 60))
        heartbeat = (
            f"🔴 Бот не собирает данные {minutes} минут. "
            f"Неудачных циклов подряд: {state['consecutive_failures']}.\n"
            f"Последняя ошибка: {html.escape(error)}"
        )
    return CycleOutcome(result=result, successful=successful, heartbeat=heartbeat)


def mark_heartbeat_sent() -> None:
    state = load_state("collection")
    if state.get("consecutive_failures", 0):
        state["heartbeat_sent"] = True
        save_state("collection", state)


def daily_report_due(*, now: datetime | None = None) -> bool:
    local = _now(now).astimezone(MOSCOW)
    hour = int(getattr(config, "DAILY_REPORT_HOUR", 9))
    return local.hour >= hour and load_state("daily_report").get("date") != local.date().isoformat()


def mark_daily_report_sent(*, now: datetime | None = None) -> None:
    save_state("daily_report", {"date": _now(now).astimezone(MOSCOW).date().isoformat()})


def backup_database(*, now: datetime | None = None, force: bool = False) -> Path | None:
    """Use SQLite's online backup API; retain only this job's dated copies."""
    stamp = _now(now).astimezone(MOSCOW).strftime("%Y%m%d")
    if not force and load_state("backup").get("date") == stamp:
        return None
    source_path = Path(config.DB_PATH).resolve()
    configured = getattr(config, "BACKUP_DIR", "")
    directory = Path(configured) if configured else source_path.parent / "backups"
    directory = directory.resolve()
    directory.mkdir(parents=True, exist_ok=True)
    destination = directory / f"futures_bot-{stamp}.db"
    temporary_path = None
    try:
        with tempfile.NamedTemporaryFile(dir=directory, prefix=".futures-bot-backup-", suffix=".partial", delete=False) as temporary:
            temporary_path = Path(temporary.name)
        source = sqlite3.connect(source_path.as_uri() + "?mode=ro", uri=True, timeout=30)
        target = sqlite3.connect(temporary_path)
        try:
            source.backup(target, pages=256)
            check = target.execute("PRAGMA quick_check").fetchone()[0]
            if check != "ok":
                raise sqlite3.DatabaseError(f"Backup integrity check: {check}")
        finally:
            target.close()
            source.close()
        temporary_path.replace(destination)
    finally:
        if temporary_path is not None and temporary_path.exists():
            temporary_path.unlink()
    retention = max(1, int(getattr(config, "BACKUP_RETENTION", 14)))
    owned = sorted(
        path for path in directory.iterdir()
        if path.is_file() and not path.is_symlink()
        and re.fullmatch(r"futures_bot-\d{8}\.db", path.name)
    )
    for old in owned[:-retention]:
        old.unlink()
    save_state("backup", {"date": stamp, "path": str(destination)})
    logger.info("Создан бэкап БД: %s", destination.name)
    return destination


def check_liveness(*, now: datetime | None = None, max_age_seconds: int | None = None) -> tuple[bool, str]:
    """Read-only probe of completed worker cycles, not merely SQLite access."""
    limit = max_age_seconds or int(getattr(
        config, "HEALTHCHECK_MAX_AGE_SECONDS", max(900, config.COLLECT_INTERVAL_SECONDS * 3),
    ))
    try:
        uri = Path(config.DB_PATH).resolve().as_uri() + "?mode=ro"
        conn = sqlite3.connect(uri, uri=True, timeout=2)
        try:
            row = conn.execute("SELECT value FROM operational_state WHERE key = 'collection'").fetchone()
        finally:
            conn.close()
        stamp = json.loads(row[0]).get("last_completed_at") if row else None
        if not stamp:
            return False, "No collection cycle has completed"
        age = (_now(now) - datetime.fromisoformat(stamp)).total_seconds()
        if age < -60 or age > limit:
            return False, f"Last completed cycle is stale ({int(age)}s)"
        return True, f"Worker alive: completed cycle {max(0, int(age))}s ago"
    except (OSError, sqlite3.Error, ValueError, TypeError, KeyError) as exc:
        return False, f"Health state unavailable: {type(exc).__name__}"
