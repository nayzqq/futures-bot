from types import SimpleNamespace

import config
import operations


def test_watchdog_survives_three_failed_cycles_and_recovers(temp_db):
    failed = lambda: SimpleNamespace(market_snapshots=0, errors=["exchange 500"])
    first = operations.run_collection_cycle(failed)
    second = operations.run_collection_cycle(failed)
    third = operations.run_collection_cycle(failed)

    assert not first.successful
    assert not second.successful
    assert third.heartbeat is not None

    recovered = operations.run_collection_cycle(
        lambda: SimpleNamespace(market_snapshots=1, errors=[]),
    )
    assert recovered.successful
    assert operations.load_state("collection")["consecutive_failures"] == 0


def test_backup_is_sqlite_and_retention_is_bounded(temp_db, tmp_path, monkeypatch):
    monkeypatch.setattr(config, "BACKUP_DIR", str(tmp_path / "backups"))
    monkeypatch.setattr(config, "BACKUP_RETENTION", 2)
    for day in range(4):
        operations.backup_database(
            now=operations._now() - operations.timedelta(days=day), force=True,
        )
    files = sorted((tmp_path / "backups").glob("futures_bot-*.db"))
    assert len(files) == 2
