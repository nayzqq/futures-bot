from datetime import datetime, timedelta, timezone


def test_log_and_read_trades(temp_db):
    temp_db.log_trade(100, "btc", "up", "entry", price=50000.0)
    temp_db.log_trade(100, "BTC", "up", "exit", price=52000.0)
    temp_db.log_trade(200, "eth", "down", "entry", price=3000.0)

    rows = temp_db.get_recent_trades(100)
    assert len(rows) == 2
    assert all(r["coin"] == "BTC" for r in rows)
    assert rows[0]["side"] == "exit"  # новее первой (порядок DESC)


def test_trades_summary_counts(temp_db):
    temp_db.log_trade(100, "BTC", "up", "entry")
    temp_db.log_trade(100, "BTC", "up", "exit")
    temp_db.log_trade(100, "BTC", "up", "entry")

    summary = temp_db.get_trades_summary(100)
    assert summary["total"] == 3
    assert summary["entries"] == 2
    assert summary["exits"] == 1
    assert summary["closed_pairs"] == 1


def test_trades_stay_within_window(temp_db):
    temp_db.log_trade(100, "BTC", "up", "entry")
    old = (datetime.now(timezone.utc) - timedelta(days=30)).isoformat()
    with temp_db.get_conn() as conn:
        conn.execute("UPDATE trades SET created_at = ?", (old,))

    assert temp_db.get_recent_trades(100, hours=168) == []