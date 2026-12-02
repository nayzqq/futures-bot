import sqlite3
import json
import math
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path

import config


def utcnow() -> datetime:
    """Текущее время в UTC как timezone-aware объект (единая точка для всего модуля)."""
    return datetime.now(timezone.utc)

SCHEMA = """
CREATE TABLE IF NOT EXISTS signals (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    coin TEXT NOT NULL,
    source TEXT NOT NULL,
    category TEXT NOT NULL CHECK(category IN ('market', 'news', 'social', 'liq')),
    direction TEXT NOT NULL CHECK(direction IN ('up', 'down', 'neutral')),
    text TEXT,
    url TEXT,
    created_at TEXT NOT NULL,
    price_at_signal REAL,
    exchange TEXT
);

CREATE INDEX IF NOT EXISTS idx_signals_coin_time ON signals(coin, created_at);
CREATE INDEX IF NOT EXISTS idx_signals_category ON signals(coin, category, created_at);

-- защита от повторной вставки одной и той же новости/поста
-- (для рыночных сигналов url всегда уникален за счёт метки времени внутри него,
-- так что снапшоты метрик никогда не дедуплицируются между собой)
CREATE UNIQUE INDEX IF NOT EXISTS idx_signals_dedup ON signals(coin, source, url);

CREATE TABLE IF NOT EXISTS alert_state (
    coin TEXT PRIMARY KEY,
    last_alert_at TEXT NOT NULL
);

-- сырые срезы рыночных метрик (цена/funding/OI), чтобы считать изменение
-- за скользящее окно, а не только текущее значение
CREATE TABLE IF NOT EXISTS market_snapshots (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    coin TEXT NOT NULL,
    exchange TEXT NOT NULL,
    price REAL,
    funding_rate REAL,
    open_interest REAL,
    created_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_snapshots_coin_time ON market_snapshots(coin, exchange, created_at);

-- известные листинги USDT-perp на биржах. Используется трекером листингов:
-- если монета появилась на бирже, а в прошлых прогонах её не было - это
-- свежий листинг, по которому часто бывает первый резкий скачок цены.
CREATE TABLE IF NOT EXISTS listings (
    exchange TEXT NOT NULL,
    symbol TEXT NOT NULL,
    first_seen_at TEXT NOT NULL,
    PRIMARY KEY (exchange, symbol)
);

CREATE INDEX IF NOT EXISTS idx_listings_time ON listings(first_seen_at);

-- подписки пользователя на конкретные монеты: на них алерты шлются
-- даже если монета не входит в текущий топ-10 по капитализации.
-- chat_id - это telegram chat (или группа), а не пользователь.
CREATE TABLE IF NOT EXISTS subscriptions (
    chat_id INTEGER NOT NULL,
    coin TEXT NOT NULL,
    created_at TEXT NOT NULL,
    PRIMARY KEY (chat_id, coin)
);

-- журнал сделок пользователя, куда он жмёт "Открыл" / "Слил" под алертом.
-- direction_of_alert - направление алерта (up/down), чтобы /stats мог считать,
-- было ли движение в сторону сигнала и заработал ли ты на этом.
CREATE TABLE IF NOT EXISTS trades (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    chat_id INTEGER NOT NULL,
    coin TEXT NOT NULL,
    alert_direction TEXT NOT NULL CHECK(alert_direction IN ('up', 'down')),
    side TEXT NOT NULL CHECK(side IN ('entry', 'exit')),
    price REAL,
    created_at TEXT NOT NULL,
    alert_id INTEGER
);

CREATE INDEX IF NOT EXISTS idx_trades_chat_time ON trades(chat_id, created_at);

CREATE TABLE IF NOT EXISTS alert_log (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    coin TEXT NOT NULL,
    direction TEXT NOT NULL CHECK(direction IN ('up','down')),
    created_at TEXT NOT NULL,
    price_at_signal REAL,
    exchange TEXT,
    strength INTEGER NOT NULL,
    category_count INTEGER NOT NULL,
    categories_json TEXT NOT NULL,
    signal_ids_json TEXT NOT NULL,
    quality_json TEXT NOT NULL,
    status TEXT NOT NULL CHECK(status IN ('accepted','rejected')),
    message TEXT NOT NULL,
    delivery_status TEXT NOT NULL DEFAULT 'pending',
    delivered_count INTEGER NOT NULL DEFAULT 0,
    failed_count INTEGER NOT NULL DEFAULT 0,
    delivered_at TEXT
);
CREATE INDEX IF NOT EXISTS idx_alert_log_coin_time ON alert_log(coin, created_at);
CREATE INDEX IF NOT EXISTS idx_alert_log_time ON alert_log(created_at);

CREATE TABLE IF NOT EXISTS paper_account (
    id INTEGER PRIMARY KEY CHECK(id=1),
    initial_balance REAL NOT NULL,
    balance REAL NOT NULL,
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS paper_trades (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    alert_id INTEGER NOT NULL UNIQUE REFERENCES alert_log(id),
    coin TEXT NOT NULL,
    direction TEXT NOT NULL,
    exchange TEXT NOT NULL,
    entry_price REAL NOT NULL,
    exit_price REAL,
    margin REAL NOT NULL,
    notional REAL NOT NULL,
    leverage REAL NOT NULL,
    quantity REAL NOT NULL,
    stop_price REAL NOT NULL,
    take_price REAL NOT NULL,
    fee_rate REAL NOT NULL,
    entry_fee REAL NOT NULL,
    exit_fee REAL,
    pnl REAL,
    opened_at TEXT NOT NULL,
    expires_at TEXT NOT NULL,
    last_checked_at TEXT NOT NULL,
    closed_at TEXT,
    exit_reason TEXT,
    below_minimum INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS idx_paper_open ON paper_trades(closed_at, coin);
CREATE TABLE IF NOT EXISTS paper_decisions (
    alert_id INTEGER PRIMARY KEY REFERENCES alert_log(id),
    created_at TEXT NOT NULL,
    reason TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS paper_equity (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    created_at TEXT NOT NULL,
    balance REAL NOT NULL,
    equity REAL NOT NULL,
    event TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS position_calcs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    chat_id INTEGER NOT NULL,
    coin TEXT NOT NULL,
    side TEXT NOT NULL,
    budget_usd REAL NOT NULL,
    leverage REAL NOT NULL,
    notional_usd REAL NOT NULL,
    stop_pct REAL NOT NULL,
    take_pct REAL NOT NULL,
    risk_usd REAL NOT NULL,
    fees_usd REAL NOT NULL,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS operational_state (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);
"""


@contextmanager
def get_conn():
    conn = sqlite3.connect(config.DB_PATH, timeout=30)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA busy_timeout=30000")
    try:
        yield conn
        conn.commit()
    except BaseException:
        conn.rollback()
        raise
    finally:
        conn.close()


def init_db():
    Path(config.DB_PATH).resolve().parent.mkdir(parents=True, exist_ok=True)
    with get_conn() as conn:
        version = conn.execute("PRAGMA user_version").fetchone()[0]
        old = conn.execute("SELECT sql FROM sqlite_master WHERE name='signals'").fetchone()
        if old and version < 2:
            backup_dir = Path(config.DB_PATH).resolve().parent / "backups"
            backup_dir.mkdir(exist_ok=True)
            backup = backup_dir / ("before-schema-v2-" + utcnow().strftime("%Y%m%dT%H%M%S%f") + ".db")
            with sqlite3.connect(backup) as target:
                conn.backup(target)
        conn.execute("PRAGMA journal_mode=WAL")
        conn.executescript(SCHEMA)
        conn.execute("BEGIN IMMEDIATE")
        # CREATE TABLE IF NOT EXISTS cannot update a legacy CHECK constraint.
        if old and "'liq'" not in old[0]:
            conn.execute("ALTER TABLE signals RENAME TO signals_before_v2")
            conn.execute("CREATE TABLE signals (id INTEGER PRIMARY KEY AUTOINCREMENT, "
                         "coin TEXT NOT NULL, source TEXT NOT NULL, category TEXT NOT NULL "
                         "CHECK(category IN ('market','news','social','liq')), direction TEXT NOT NULL "
                         "CHECK(direction IN ('up','down','neutral')), text TEXT, url TEXT, "
                         "created_at TEXT NOT NULL, price_at_signal REAL, exchange TEXT)")
            conn.execute("INSERT INTO signals(id,coin,source,category,direction,text,url,created_at) "
                         "SELECT id,coin,source,category,direction,text,url,created_at FROM signals_before_v2")
            conn.execute("DROP TABLE signals_before_v2")
        additions = {
            "signals": {"price_at_signal": "REAL", "exchange": "TEXT"},
            "market_snapshots": {"volume_24h_usd": "REAL", "open_interest_usd": "REAL",
                                 "bid": "REAL", "ask": "REAL", "spread_pct": "REAL"},
            "listings": {"is_new": "INTEGER NOT NULL DEFAULT 0", "price_at_listing": "REAL",
                         "volume_at_listing": "REAL"},
        }
        for table, columns in additions.items():
            existing = {r[1] for r in conn.execute(f"PRAGMA table_info({table})")}
            for name, definition in columns.items():
                if name not in existing:
                    conn.execute(f"ALTER TABLE {table} ADD COLUMN {name} {definition}")
        conn.execute("DROP INDEX IF EXISTS idx_signals_dedup")
        conn.execute("CREATE UNIQUE INDEX idx_signals_dedup ON signals(coin,source,url)")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_signals_coin_time ON signals(coin,created_at)")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_signals_category ON signals(coin,category,created_at)")
        conn.execute("PRAGMA user_version=2")


def insert_signal(coin: str, source: str, category: str, direction: str, text: str, url: str,
                  *, price_at_signal=None, exchange=None, observed_at=None):
    """Store one observation per coin/source/URL; never invent a missing entry price."""
    now = as_utc(observed_at or utcnow())
    if price_at_signal is None:
        snapshot = get_snapshot_at(coin, now, max_age_minutes=10, exchange=exchange)
        if snapshot:
            price_at_signal, exchange = snapshot["price"], snapshot["exchange"]
    if price_at_signal is not None and (not math.isfinite(price_at_signal) or price_at_signal <= 0):
        price_at_signal = None
    with get_conn() as conn:
        cur = conn.execute(
            "INSERT INTO signals (coin,source,category,direction,text,url,created_at,price_at_signal,exchange) "
            "VALUES (?,?,?,?,?,?,?,?,?) ON CONFLICT(coin,source,url) DO NOTHING",
            (coin.upper(), source, category, direction, text, url, now.isoformat(), price_at_signal, exchange),
        )
        return bool(cur.rowcount)


def get_recent_signals(coin: str, window_minutes: int):
    since = (utcnow() - timedelta(minutes=window_minutes)).isoformat()
    with get_conn() as conn:
        rows = conn.execute(
            "SELECT * FROM signals WHERE coin = ? AND created_at >= ? "
            "ORDER BY created_at DESC",
            (coin, since),
        ).fetchall()
    return rows


def get_tracked_coins():
    with get_conn() as conn:
        rows = conn.execute("SELECT DISTINCT coin FROM signals").fetchall()
    return [r["coin"] for r in rows]


def get_last_alert_time(coin: str):
    with get_conn() as conn:
        row = conn.execute(
            "SELECT last_alert_at FROM alert_state WHERE coin = ?", (coin,)
        ).fetchone()
    return datetime.fromisoformat(row["last_alert_at"]) if row else None


def set_last_alert_time(coin: str):
    now = utcnow().isoformat()
    with get_conn() as conn:
        conn.execute(
            "INSERT INTO alert_state (coin, last_alert_at) VALUES (?, ?) "
            "ON CONFLICT(coin) DO UPDATE SET last_alert_at = excluded.last_alert_at",
            (coin, now),
        )


def insert_market_snapshot(coin: str, exchange: str, price: float, funding_rate: float, open_interest: float,
                           *, volume_24h_usd=None, open_interest_usd=None, bid=None, ask=None,
                           spread_pct=None, observed_at=None):
    if not price or not math.isfinite(price) or price <= 0:
        raise ValueError("Snapshot price must be finite and positive")
    with get_conn() as conn:
        cur = conn.execute(
            "INSERT INTO market_snapshots (coin,exchange,price,funding_rate,open_interest,created_at,"
            "volume_24h_usd,open_interest_usd,bid,ask,spread_pct) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
            (coin.upper(), exchange, price, funding_rate, open_interest,
             as_utc(observed_at or utcnow()).isoformat(), volume_24h_usd, open_interest_usd, bid, ask, spread_pct),
        )
        return cur.lastrowid


def get_snapshot_near(coin: str, exchange: str, minutes_ago: int):
    """Берёт снапшот, ближайший к моменту 'minutes_ago назад' (с запасом ±50%
    окна, чтобы не промахнуться мимо интервала сбора)."""
    target = utcnow() - timedelta(minutes=minutes_ago)
    tolerance = timedelta(minutes=max(minutes_ago * 0.5, 5))
    low = (target - tolerance).isoformat()
    high = (target + tolerance).isoformat()
    with get_conn() as conn:
        row = conn.execute(
            "SELECT * FROM market_snapshots WHERE coin = ? AND exchange = ? "
            "AND created_at BETWEEN ? AND ? "
            "ORDER BY ABS(julianday(created_at) - julianday(?)) ASC LIMIT 1",
            (coin, exchange, low, high, target.isoformat()),
        ).fetchone()
    return row


def prune_old(signal_hours: int | None = None, snapshot_hours: int | None = None):
    """Удаляет старые записи, чтобы файл базы не разрастался
    (особенно важно, когда база хранится в git-ветке между запусками)."""
    signal_hours = signal_hours if signal_hours is not None else config.HISTORY_RETENTION_DAYS * 24
    snapshot_hours = snapshot_hours if snapshot_hours is not None else config.HISTORY_RETENTION_DAYS * 24
    signals_cut = (utcnow() - timedelta(hours=signal_hours)).isoformat()
    snapshots_cut = (utcnow() - timedelta(hours=snapshot_hours)).isoformat()
    with get_conn() as conn:
        conn.execute("DELETE FROM signals WHERE created_at < ?", (signals_cut,))
        conn.execute("DELETE FROM market_snapshots WHERE created_at < ?", (snapshots_cut,))


# --- Подписки на монеты ---

def subscribe(chat_id: int, coin: str):
    with get_conn() as conn:
        conn.execute(
            "INSERT OR IGNORE INTO subscriptions (chat_id, coin, created_at) VALUES (?, ?, ?)",
            (chat_id, coin.upper(), utcnow().isoformat()),
        )


def unsubscribe(chat_id: int, coin: str) -> bool:
    with get_conn() as conn:
        cur = conn.execute(
            "DELETE FROM subscriptions WHERE chat_id = ? AND coin = ?",
            (chat_id, coin.upper()),
        )
        return cur.rowcount > 0


def get_subscriptions(chat_id: int):
    with get_conn() as conn:
        rows = conn.execute(
            "SELECT coin FROM subscriptions WHERE chat_id = ? ORDER BY coin", (chat_id,)
        ).fetchall()
    return [r["coin"] for r in rows]


def get_all_subscribed_chats(coin: str | None = None):
    """Все подписки либо подписки на конкретную монету. Нужно, чтобы слать
    алерты только тем, кто на это подписался."""
    with get_conn() as conn:
        if coin is None:
            rows = conn.execute("SELECT chat_id, coin FROM subscriptions ORDER BY chat_id")
        else:
            rows = conn.execute(
                "SELECT chat_id, coin FROM subscriptions WHERE coin = ?", (coin.upper(),)
            )
        return [(r["chat_id"], r["coin"]) for r in rows]


def get_all_subscribed_coins() -> set:
    """Все монеты, на которые кто-то подписался (без дублей).
    Используется при сборе: /sub на монету вне топ-10 должен реально
    добавить её в отслеживание и присылать алерты."""
    with get_conn() as conn:
        rows = conn.execute("SELECT DISTINCT coin FROM subscriptions").fetchall()
    return {r["coin"] for r in rows}


# --- Краткая статистика по монете (для /top) ---

def signal_summary(coin: str, window_minutes: int = 1440):
    """Число up/down/neutral сигналов по монете за окно минус из signals.
    Возвращает словарь или None, если данных нет."""
    since = (utcnow() - timedelta(minutes=window_minutes)).isoformat()
    with get_conn() as conn:
        rows = conn.execute(
            "SELECT direction, COUNT(*) AS n FROM signals "
            "WHERE coin = ? AND created_at >= ? GROUP BY direction",
            (coin, since),
        ).fetchall()
    if not rows:
        return None
    counts = {r["direction"]: r["n"] for r in rows}
    total = sum(counts.values())
    return {
        "total": total,
        "up": counts.get("up", 0),
        "down": counts.get("down", 0),
        "neutral": counts.get("neutral", 0),
        "window_minutes": window_minutes,
    }


# --- Журнал сделок ---

def log_trade(chat_id: int, coin: str, alert_direction: str, side: str,
              price: float | None = None, alert_id: int | None = None):
    """Добавляет запись в журнал: side='entry' (Открыл) или 'exit' (Слил)."""
    with get_conn() as conn:
        conn.execute(
            "INSERT INTO trades (chat_id, coin, alert_direction, side, price, created_at, alert_id) "
            "VALUES (?, ?, ?, ?, ?, ?, ?)",
            (chat_id, coin.upper(), alert_direction, side, price, utcnow().isoformat(), alert_id),
        )


def get_recent_trades(chat_id: int, hours: int = 168):
    since = (utcnow() - timedelta(hours=hours)).isoformat()
    with get_conn() as conn:
        rows = conn.execute(
            "SELECT * FROM trades WHERE chat_id = ? AND created_at >= ? ORDER BY created_at DESC",
            (chat_id, since),
        ).fetchall()
    return rows


def get_trades_summary(chat_id: int, hours: int = 168):
    """Точность за период: сколько сделок закрыто (entry+exit), сколько пар
    'открыл-слил' и сколько из них прошло в сторону алерта.
    Возвращает словарь с численнями, удобными для текста /stats."""
    trades = get_recent_trades(chat_id, hours)

    entries = [t for t in trades if t["side"] == "entry"]
    exits = [t for t in trades if t["side"] == "exit"]
    return {
        "total": len(trades),
        "entries": len(entries),
        "exits": len(exits),
        "closed_pairs": min(len(entries), len(exits)),
        "open_pairs": abs(len(entries) - len(exits)),
        "trades": trades,
    }


# --- Трекер листингов ---

def get_known_listings(exchange: str) -> set:
    """Все символы, уже известные трекеру по этой бирже."""
    with get_conn() as conn:
        rows = conn.execute(
            "SELECT symbol FROM listings WHERE exchange = ?", (exchange,)
        ).fetchall()
    return {r["symbol"] for r in rows}


def record_listings(exchange: str, symbols: set, *, is_new=None, metadata=None):
    """Добавляет новые символы как листинги (уже известные игнорируются).
    Возвращает число впервые увиденных."""
    known = get_known_listings(exchange)
    new = symbols - known
    if not new:
        return 0
    with get_conn() as conn:
        conn.executemany(
            "INSERT OR IGNORE INTO listings (exchange, symbol, first_seen_at, is_new, price_at_listing, volume_at_listing) "
            "VALUES (?, ?, ?, ?, ?, ?)",
            [(exchange, s, utcnow().isoformat(), int(bool(known) if is_new is None else is_new),
              (metadata or {}).get(s, {}).get("price"), (metadata or {}).get(s, {}).get("volume")) for s in new],
        )
    return len(new)


def as_utc(value):
    if isinstance(value, str):
        value = datetime.fromisoformat(value.replace("Z", "+00:00"))
    return value.replace(tzinfo=timezone.utc) if value.tzinfo is None else value.astimezone(timezone.utc)


def get_latest_snapshot(coin, at=None, exchange=None):
    now = as_utc(at or utcnow()).isoformat()
    sql = "SELECT * FROM market_snapshots WHERE coin=? AND julianday(created_at)<=julianday(?)"
    params = [coin.upper(), now]
    if exchange:
        sql += " AND exchange=?"
        params.append(exchange)
    with get_conn() as conn:
        return conn.execute(sql + " ORDER BY julianday(created_at) DESC,id DESC LIMIT 1", params).fetchone()


def get_snapshot_at(coin, at, max_age_minutes=10, exchange=None):
    row = get_latest_snapshot(coin, at, exchange)
    if row and (as_utc(at) - as_utc(row["created_at"])).total_seconds() <= max_age_minutes * 60:
        return row
    return None


def get_price_history(coin, since, until=None, exchange=None):
    sql = ("SELECT * FROM market_snapshots WHERE coin=? AND julianday(created_at)>=julianday(?) "
           "AND julianday(created_at)<=julianday(?)")
    params = [coin.upper(), as_utc(since).isoformat(), as_utc(until or utcnow()).isoformat()]
    if exchange:
        sql += " AND exchange=?"
        params.append(exchange)
    with get_conn() as conn:
        return conn.execute(sql + " ORDER BY julianday(created_at),id", params).fetchall()


def get_listing_info(coin, at=None):
    with get_conn() as conn:
        return conn.execute("SELECT * FROM listings WHERE symbol=? AND julianday(first_seen_at)<=julianday(?)",
                            (coin.upper(), as_utc(at or utcnow()).isoformat())).fetchall()


def get_latest_metrics(coin, at=None, max_age_minutes=10, exchange=None):
    """Свежий снапшот метрик по монете (цена, объём, OI, спред) для фильтров
    качества и текста алерта. Возвращает Row или None."""
    return get_snapshot_at(coin, at or utcnow(), max_age_minutes=max_age_minutes, exchange=exchange)


def get_price_change_pct(coin, minutes_ago, exchange=None, at=None):
    """Процент изменения цены монеты за последние minutes_ago минут
    (по ближайшим снапшотам). Возвращает float или None, если данных нет."""
    now = as_utc(at or utcnow())
    target = now - timedelta(minutes=minutes_ago)
    tolerance = timedelta(minutes=max(minutes_ago * 0.5, 5))
    with get_conn() as conn:
        sql = ("SELECT price FROM market_snapshots WHERE coin=? AND "
               "julianday(created_at) BETWEEN julianday(?) AND julianday(?)")
        params = [coin.upper(), (target - tolerance).isoformat(),
                  (target + tolerance).isoformat()]
        if exchange:
            sql += " AND exchange=?"
            params.append(exchange)
        sql += (" ORDER BY ABS(julianday(created_at)-julianday(?)) ASC LIMIT 1")
        params.append(target.isoformat())
        row = conn.execute(sql, params).fetchone()
    if not row or not row["price"]:
        return None
    last = get_latest_metrics(coin, at=now, max_age_minutes=60, exchange=exchange)
    if not last or not last["price"]:
        return None
    return (last["price"] - row["price"]) / row["price"] * 100


def get_listing_age_hours(coin, at=None):
    """Сколько часов прошло с первого листинга монеты на любой из бирж.
    Возвращает float (часы) или None, если монета не зафиксирована в трекере."""
    rows = get_listing_info(coin, at)
    if not rows:
        return None
    first = min(as_utc(r["first_seen_at"]) for r in rows)
    return max(0.0, (as_utc(at or utcnow()) - first).total_seconds() / 3600)


def get_known_exchanges(coin, at=None):
    """Биржи, на которых монета была зафиксирована в трекере листингов."""
    with get_conn() as conn:
        rows = conn.execute(
            "SELECT DISTINCT exchange FROM listings WHERE symbol=? AND julianday(first_seen_at)<=julianday(?)",
            (coin.upper(), as_utc(at or utcnow()).isoformat()),
        ).fetchall()
    return [r["exchange"] for r in rows]


def get_recent_listing_symbols(hours=48, at=None):
    since = (as_utc(at or utcnow()) - timedelta(hours=hours)).isoformat()
    with get_conn() as conn:
        rows = conn.execute(
            "SELECT DISTINCT symbol FROM listings WHERE first_seen_at >= ? AND is_new=1",
            (since,),
        ).fetchall()
    return {row["symbol"] for row in rows}


def get_recent_listings(days=7, at=None):
    since = (as_utc(at or utcnow()) - timedelta(days=days)).isoformat()
    with get_conn() as conn:
        return conn.execute(
            "SELECT symbol, exchange, first_seen_at, price_at_listing, volume_at_listing "
            "FROM listings WHERE first_seen_at >= ? ORDER BY first_seen_at DESC",
            (since,),
        ).fetchall()


def get_alert_log(hours=168, include_rejected=False):
    """Записи журнала алертов за окно (по умолчанию 7 дней).
    Отклонённые кандидаты исключаются, если не запрошены явно."""
    since = (utcnow() - timedelta(hours=hours)).isoformat()
    sql = "SELECT * FROM alert_log WHERE created_at >= ?"
    if not include_rejected:
        sql += " AND status='accepted'"
    with get_conn() as conn:
        return conn.execute(sql + " ORDER BY id DESC", (since,)).fetchall()


def get_alert_stats(hours=168):
    """Число принятых/отклонённых кандидатов и средняя сила за окно."""
    since = (utcnow() - timedelta(hours=hours)).isoformat()
    with get_conn() as conn:
        rows = conn.execute(
            "SELECT status, COUNT(*) AS n, AVG(strength) AS avg_strength FROM alert_log "
            "WHERE created_at >= ? GROUP BY status", (since,),
        ).fetchall()
    result = {"accepted": 0, "rejected": 0, "avg_strength": None}
    for row in rows:
        key = "accepted" if row["status"] == "accepted" else "rejected"
        result[key] = row["n"]
        if row["status"] == "accepted":
            result["avg_strength"] = row["avg_strength"]
    return result


def snapshot_count():
    with get_conn() as conn:
        return conn.execute("SELECT COUNT(*) FROM market_snapshots").fetchone()[0]


def record_alert(coin, direction, strength, categories, signal_rows, quality, message, at=None):
    now = as_utc(at or utcnow())
    snapshot = get_snapshot_at(coin, now, max_age_minutes=10)
    with get_conn() as conn:
        cur = conn.execute(
            "INSERT INTO alert_log(coin,direction,created_at,price_at_signal,exchange,strength,category_count,"
            "categories_json,signal_ids_json,quality_json,status,message,delivery_status) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (coin, direction, now.isoformat(), snapshot["price"] if snapshot else None,
             snapshot["exchange"] if snapshot else None, strength, len(categories), json.dumps(categories),
             json.dumps([r["id"] for r in signal_rows]), json.dumps(quality, ensure_ascii=False),
             "accepted" if quality["allowed"] else "rejected", message,
             "pending" if quality["allowed"] else "not_applicable"),
        )
        return cur.lastrowid


def get_last_candidate_time(coin):
    with get_conn() as conn:
        row = conn.execute("SELECT created_at FROM alert_log WHERE coin=? ORDER BY id DESC LIMIT 1", (coin,)).fetchone()
    return as_utc(row[0]) if row else None


def get_alert(alert_id):
    with get_conn() as conn:
        return conn.execute("SELECT * FROM alert_log WHERE id=?", (alert_id,)).fetchone()


def get_alert_by_message(text):
    with get_conn() as conn:
        return conn.execute("SELECT * FROM alert_log WHERE message=? ORDER BY id DESC LIMIT 1", (str(text),)).fetchone()


def mark_alert_delivery(alert_id, ok, delivered_count=0, failed_count=0):
    with get_conn() as conn:
        conn.execute("UPDATE alert_log SET delivery_status=?,delivered_at=?,delivered_count=?,failed_count=? WHERE id=?",
                     ("partial" if ok and failed_count else "sent" if ok else "failed",
                      utcnow().isoformat() if ok else None, delivered_count, failed_count, alert_id))
