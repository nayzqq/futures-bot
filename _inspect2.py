import db

db.init_db()
print("init_db OK")

import sqlite3

conn = sqlite3.connect(db.config.DB_PATH)
conn.row_factory = sqlite3.Row
print("user_version:", conn.execute("PRAGMA user_version").fetchone()[0])
print("signals cols:", [r[1] for r in conn.execute("PRAGMA table_info(signals)")])
print("listings cols:", [r[1] for r in conn.execute("PRAGMA table_info(listings)")])
print("snapshots cols:", [r[1] for r in conn.execute("PRAGMA table_info(market_snapshots)")])
for t in ["alert_log", "paper_trades", "paper_account", "paper_decisions",
          "paper_equity", "operational_state"]:
    try:
        print(t, conn.execute("SELECT COUNT(*) FROM " + t).fetchone()[0])
    except Exception as e:
        print(t, "ERR", e)
print("signals date:", conn.execute(
    "SELECT MIN(created_at), MAX(created_at) FROM signals").fetchone())
print("signals with price:", conn.execute(
    "SELECT COUNT(*) FROM signals WHERE price_at_signal IS NOT NULL").fetchone()[0])
print("snapshots date:", conn.execute(
    "SELECT MIN(created_at), MAX(created_at) FROM market_snapshots").fetchone())
print("snapshots vol:", conn.execute(
    "SELECT COUNT(*) FROM market_snapshots WHERE volume_24h_usd IS NOT NULL").fetchone()[0])
conn.close()