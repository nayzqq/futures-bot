import sqlite3

conn = sqlite3.connect("futures_bot.db")
rows = conn.execute("SELECT MIN(created_at), MAX(created_at) FROM signals").fetchone()
print("signals:", rows[0], "->", rows[1])
rows = conn.execute("SELECT MIN(created_at), MAX(created_at) FROM market_snapshots").fetchone()
print("snapshots:", rows[0], "->", rows[1])
rows = conn.execute("SELECT MIN(first_seen_at), MAX(first_seen_at) FROM listings").fetchone()
print("listings:", rows[0], "->", rows[1])
conn.close()