import sqlite3

conn = sqlite3.connect("futures_bot.db")
conn.row_factory = sqlite3.Row
for t in ["signals", "market_snapshots", "alert_state", "listings",
          "subscriptions", "trades", "alert_log", "paper_trades",
          "paper_account", "operational_state"]:
    try:
        n = conn.execute("SELECT COUNT(*) FROM " + t).fetchone()[0]
        print(t + ": " + str(n))
    except Exception as e:
        print(t + ": ERR " + str(e))

print("--- signals date range ---")
print(conn.execute("SELECT MIN(created_at), MAX(created_at) FROM signals").fetchone())
print("--- signals with price_at_signal ---")
print(conn.execute("SELECT COUNT(*) FROM signals WHERE price_at_signal IS NOT NULL").fetchone()[0])
print("--- snapshots date range ---")
print(conn.execute("SELECT MIN(created_at), MAX(created_at) FROM market_snapshots").fetchone())
print("--- snapshots with volume ---")
print(conn.execute("SELECT COUNT(*) FROM market_snapshots WHERE volume_24h_usd IS NOT NULL").fetchone()[0])
print("--- listings columns ---")
print([r[1] for r in conn.execute("PRAGMA table_info(listings)")])
print("--- listings sample ---")
for r in conn.execute("SELECT * FROM listings LIMIT 3"):
    print(dict(r))
print("--- signals by category ---")
for r in conn.execute("SELECT category, COUNT(*) n FROM signals GROUP BY category ORDER BY n DESC"):
    print(dict(r))
conn.close()