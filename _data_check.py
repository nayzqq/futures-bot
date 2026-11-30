import db

with db.get_conn() as conn:
    print("signals total:", conn.execute("SELECT COUNT(*) FROM signals").fetchone()[0])
    print("signals min/max:", conn.execute("SELECT MIN(created_at), MAX(created_at) FROM signals").fetchone())
    print("snapshots total:", conn.execute("SELECT COUNT(*) FROM market_snapshots").fetchone()[0])
    print("snapshots min/max:", conn.execute("SELECT MIN(created_at), MAX(created_at) FROM market_snapshots").fetchone())
    print("alert_log total:", conn.execute("SELECT COUNT(*) FROM alert_log").fetchone()[0])
    print("signal price_at_signal set:", conn.execute("SELECT COUNT(*) FROM signals WHERE price_at_signal IS NOT NULL").fetchone()[0])
    print(
        "snapshots with volume:",
        conn.execute("SELECT COUNT(*) FROM market_snapshots WHERE volume_24h_usd IS NOT NULL").fetchone()[0],
    )
    print("snapshots by day:")
    for row in conn.execute(
        "SELECT substr(created_at,1,10) d, COUNT(*), SUM(volume_24h_usd IS NOT NULL) FROM market_snapshots GROUP BY d ORDER BY d"
    ):
        print(" ", row["d"], "snap:", row[1], "with_vol:", row[2])
    print("signals by day:")
    for row in conn.execute(
        "SELECT substr(created_at,1,10) d, COUNT(*) FROM signals GROUP BY d ORDER BY d"
    ):
        print(" ", row["d"], row[1])