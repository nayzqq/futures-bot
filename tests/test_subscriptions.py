from datetime import datetime, timedelta, timezone


def test_subscribe_unsubscribe_roundtrip(temp_db):
    assert temp_db.get_subscriptions(100) == []

    temp_db.subscribe(100, "BTC")
    temp_db.subscribe(100, "eth")

    assert temp_db.get_subscriptions(100) == ["BTC", "ETH"]

    ok = temp_db.unsubscribe(100, "BTC")
    assert ok is True
    assert temp_db.get_subscriptions(100) == ["ETH"]

    ok_again = temp_db.unsubscribe(100, "BTC")
    assert ok_again is False


def test_subscribe_is_idempotent(temp_db):
    temp_db.subscribe(100, "BTC")
    temp_db.subscribe(100, "btc")

    assert temp_db.get_subscriptions(100) == ["BTC"]


def test_get_all_subscribed_chats(temp_db):
    temp_db.subscribe(100, "BTC")
    temp_db.subscribe(200, "BTC")
    temp_db.subscribe(200, "ETH")

    for_btc = temp_db.get_all_subscribed_chats("BTC")
    assert sorted(for_btc) == [(100, "BTC"), (200, "BTC")]

    all_subs = temp_db.get_all_subscribed_chats()
    assert len(all_subs) == 3


def test_signal_summary_counts(temp_db):
    from tests.test_db import add_signal

    add_signal(temp_db, coin="BTC", direction="up", url="https://e.com/1")
    add_signal(temp_db, coin="BTC", direction="up", url="https://e.com/2")
    add_signal(temp_db, coin="BTC", direction="down", url="https://e.com/3")
    add_signal(temp_db, coin="ETH", direction="up", url="https://e.com/4")

    summary = temp_db.signal_summary("BTC")
    assert summary["total"] == 3
    assert summary["up"] == 2
    assert summary["down"] == 1
    assert summary["neutral"] == 0

    assert temp_db.signal_summary("XRP") is None


def test_prune_uses_current_utc(temp_db):
    """БД теперь хранит timezone-aware время; старые записи всё равно чистятся."""
    from tests.test_db import add_signal

    add_signal(temp_db)
    old = (datetime.now(timezone.utc) - timedelta(hours=100)).isoformat()
    with temp_db.get_conn() as conn:
        conn.execute("UPDATE signals SET created_at = ?", (old,))

    temp_db.prune_old(signal_hours=48)

    with temp_db.get_conn() as conn:
        count = conn.execute("SELECT COUNT(*) AS n FROM signals").fetchone()["n"]
    assert count == 0