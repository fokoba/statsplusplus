"""Data portability must survive live SQLite writes and interrupted transfers."""
import json
from pathlib import Path
import sqlite3
import zipfile

import pytest

from statsplusplus.desktop.storage import (
    export_snapshot, import_folder, import_snapshot, read_snapshot_manifest,
)
from statsplusplus.desktop.sync import FolderSync


@pytest.fixture
def league(tmp_path):
    root = tmp_path / "mac/data/testleague"
    (root / "config").mkdir(parents=True)
    (root / "config/league_settings.json").write_text(json.dumps({"league": "Test", "statsplus_slug": "testleague"}))
    (root / "config/state.json").write_text(json.dumps({"year": 1956, "statsplus_token": "private-token",
        "statsplus_cookie": "private-cookie", "my_team_id": 1}))
    (root / "config/local_paths.json").write_text(json.dumps({"export_folder": "/mac-only/path"}))
    with sqlite3.connect(root / "league.db") as db:
        db.execute("CREATE TABLE players (player_id INTEGER PRIMARY KEY, name TEXT)")
        db.execute("INSERT INTO players VALUES (1, 'A Player')")
    return root


def test_portable_snapshot_round_trip_redacts_credentials(league, tmp_path):
    path = tmp_path / "handoff.dominator"
    original = (league / "config/state.json").read_bytes()
    manifest = export_snapshot(league, path)
    assert manifest["slug"] == "testleague"
    assert read_snapshot_manifest(path)["revision"] == manifest["revision"]
    with zipfile.ZipFile(path) as archive:
        state = json.loads(archive.read("config/state.json"))
        assert state == {"year": 1956, "my_team_id": 1}
        assert "config/local_paths.json" not in archive.namelist()
    pc = tmp_path / "pc/data"
    import_snapshot(path, pc)
    with sqlite3.connect(pc / "testleague/league.db") as db:
        assert db.execute("SELECT name FROM players").fetchone()[0] == "A Player"
    assert (league / "config/state.json").read_bytes() == original
    with pytest.raises(ValueError, match="already exists"):
        import_snapshot(path, pc)


def test_live_wal_snapshot_captures_committed_changes(league, tmp_path):
    with sqlite3.connect(league / "league.db") as writer:
        writer.execute("PRAGMA journal_mode=WAL")
        writer.execute("INSERT INTO players VALUES (2, 'WAL Player')")
        writer.commit()
        path = tmp_path / "live.dominator"
        export_snapshot(league, path)
        pc = tmp_path / "pc"
        import_snapshot(path, pc)
        with sqlite3.connect(pc / "testleague/league.db") as reader:
            assert reader.execute("SELECT COUNT(*) FROM players").fetchone()[0] == 2


def test_damaged_snapshot_does_not_replace_existing_data(league, tmp_path):
    path = tmp_path / "good.dominator"
    export_snapshot(league, path)
    pc = tmp_path / "pc"
    import_snapshot(path, pc)
    damaged = tmp_path / "damaged.dominator"
    with zipfile.ZipFile(path) as src, zipfile.ZipFile(damaged, "w") as dst:
        for name in src.namelist():
            content = src.read(name)
            dst.writestr(name, b"invalid" if name == "league.db" else content)
    with pytest.raises(ValueError, match="damaged"):
        import_snapshot(damaged, pc, replace=True)
    with sqlite3.connect(pc / "testleague/league.db") as db:
        assert db.execute("SELECT COUNT(*) FROM players").fetchone()[0] == 1


def test_archive_paths_cannot_escape_data_directory(league, tmp_path):
    path = tmp_path / "good.dominator"
    export_snapshot(league, path)
    bad = tmp_path / "bad.dominator"
    with zipfile.ZipFile(path) as src, zipfile.ZipFile(bad, "w") as dst:
        manifest = json.loads(src.read("manifest.json"))
        manifest["files"]["../escaped.json"] = {"bytes": 2, "sha256": "x"}
        for name in src.namelist():
            if name != "manifest.json":
                dst.writestr(name, src.read(name))
        dst.writestr("../escaped.json", "{}")
        dst.writestr("manifest.json", json.dumps(manifest))
    with pytest.raises(ValueError, match="invalid path"):
        import_snapshot(bad, tmp_path / "pc")
    assert not (tmp_path / "escaped.json").exists()


def test_folder_import_preserves_credentials_without_changing_source(league, tmp_path):
    destination = tmp_path / "desktop"
    assert import_folder(league, destination) == "testleague"
    assert json.loads((destination / "testleague/config/state.json").read_text())["statsplus_token"] == "private-token"
    assert not (destination / "testleague/config/local_paths.json").exists()
    with pytest.raises(ValueError, match="already exists"):
        import_folder(league, destination)


def test_one_way_sync_skips_unchanged_data_and_handles_disconnect(league, tmp_path):
    shared = tmp_path / "share"
    shared.mkdir()
    mac = FolderSync(league.parent)
    mac.configure("publish", shared, "testleague")
    mac.tick()
    first = mac.status["revision"]
    assert mac.status["state"] == "current"
    mac.tick()
    assert mac.status["revision"] == first
    received = []
    pc = FolderSync(tmp_path / "pc/data", on_update=received.append)
    pc.configure("receive", shared, "testleague")
    pc.tick()
    assert received == ["testleague"]
    with sqlite3.connect(league / "league.db") as writer:
        writer.execute("INSERT INTO players VALUES (2, 'New Player')")
    mac.tick()
    assert mac.status["revision"] != first
    # An existing connection remains functional across the update.
    with sqlite3.connect(pc.data_dir / "testleague/league.db") as reader:
        pc.tick()
        assert reader.execute("SELECT COUNT(*) FROM players").fetchone()[0] == 2
        shared.rename(tmp_path / "disconnected")
        pc.tick()
        assert pc.status["state"] == "waiting"
        assert reader.execute("SELECT COUNT(*) FROM players").fetchone()[0] == 2


def test_receiver_will_not_overwrite_an_unpaired_league(league, tmp_path):
    shared = tmp_path / "share"; shared.mkdir()
    pc = FolderSync(league.parent)
    with pytest.raises(ValueError, match="clean PC"):
        pc.configure("receive", shared, "testleague")


def test_mode_change_waits_for_restart(league, tmp_path):
    share = tmp_path / "share"; share.mkdir()
    mac = FolderSync(league.parent)
    mac.configure("publish", share, "testleague", restart_required=True)
    mac.tick()
    assert not list(share.iterdir())


def test_slow_network_transfer_leaves_local_reads_available(league, tmp_path, monkeypatch):
    import threading
    import statsplusplus.desktop.sync as sync_module
    share = tmp_path / "share"; share.mkdir()
    mac = FolderSync(league.parent)
    mac.configure("publish", share, "testleague"); mac.tick()
    pc = FolderSync(tmp_path / "pc")
    pc.configure("receive", share, "testleague"); pc.tick()
    with sqlite3.connect(league / "league.db") as db:
        db.execute("INSERT INTO players VALUES (2, 'Next Player')")
    mac.tick()
    transfer_started = threading.Event()
    finish_transfer = threading.Event()
    original_copy = sync_module.shutil.copyfile
    def delayed_copy(source, destination, **kwargs):
        if Path(source).parent == share:
            transfer_started.set()
            assert finish_transfer.wait(5)
        return original_copy(source, destination, **kwargs)
    monkeypatch.setattr(sync_module.shutil, "copyfile", delayed_copy)
    worker = threading.Thread(target=pc.tick)
    worker.start()
    try:
        assert transfer_started.wait(3)
        assert pc.data_lock.acquire(blocking=False)
        try:
            with sqlite3.connect(pc.data_dir / "testleague/league.db") as db:
                assert db.execute("SELECT COUNT(*) FROM players").fetchone()[0] == 1
        finally:
            pc.data_lock.release()
    finally:
        finish_transfer.set(); worker.join(5)
    assert not worker.is_alive()
    assert pc.status["state"] == "current"
