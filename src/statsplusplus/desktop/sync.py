"""One-way snapshot exchange over a user-selected shared folder."""
from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path
import shutil
import tempfile
import threading

from .storage import (export_snapshot, import_snapshot, league_fingerprint,
                      read_json, read_snapshot_manifest, validate_slug, write_json)


class FolderSync:
    def __init__(self, data_dir: Path, on_update=lambda slug: None):
        self.data_dir = data_dir
        self.settings_path = data_dir / "desktop.json"
        self.settings = read_json(self.settings_path) if self.settings_path.exists() else {}
        self.status = {"state": "idle", "message": "", "updated_at": "", "revision": ""}
        self.on_update = on_update
        self.lock = threading.Lock()
        self.data_lock = threading.Lock()
        self.stop_event = threading.Event()
        self._fingerprint = None
        self._revision = self.settings.get("received_revision", "")
        self.status["revision"] = self._revision
        self.paused_until_restart = False

    @property
    def mode(self):
        return self.settings.get("mode", "off")

    def configure(self, mode: str, folder: Path | None = None, slug: str = "", *, restart_required=False):
        if mode not in ("off", "publish", "receive"):
            raise ValueError("Choose a valid sync mode")
        if mode != "off":
            slug = validate_slug(slug)
            if folder is None or not folder.is_dir():
                raise ValueError("Choose an accessible shared folder")
            if mode == "publish" and not (self.data_dir / slug / "league.db").exists():
                raise ValueError("Import or set up the league on this computer first")
            if mode == "receive" and self.mode != "receive" and (self.data_dir / slug).exists():
                raise ValueError("Use a clean PC league copy before enabling receive mode")
        with self.lock:
            self.paused_until_restart = restart_required
            self.settings = {"mode": mode, "folder": str(folder or ""), "league": slug}
            write_json(self.settings_path, self.settings)
            self._fingerprint = None
            self._revision = ""
            self.status = {"state": "idle", "message": "Sync settings saved", "updated_at": "", "revision": ""}

    def tick(self):
        if not self.lock.acquire(blocking=False):
            return
        try:
            if self.mode == "off" or self.paused_until_restart:
                return
            folder = Path(self.settings["folder"])
            if not folder.is_dir():
                raise ValueError("Shared folder unavailable; keeping the last local copy")
            slug = self.settings["league"]
            snapshot = folder / f"dominator-{slug}.dominator"
            self.status["state"] = "checking"
            if self.mode == "publish":
                source = self.data_dir / slug
                before = league_fingerprint(source)
                if before == self._fingerprint and snapshot.exists():
                    self.status["state"] = "current"
                    return
                manifest = export_snapshot(source, snapshot)
                # Save the pre-export fingerprint. Changes during the export
                # trigger another pass rather than being silently skipped.
                self._fingerprint = before
                message = "Published the latest league snapshot"
            else:
                if not snapshot.exists():
                    raise ValueError("Waiting for the Mac to publish its first snapshot")
                manifest = read_snapshot_manifest(snapshot)
                if manifest["revision"] == self._revision:
                    self.status["state"] = "current"
                    return
                # Network access can stall while a sleeping Mac reconnects.
                # Download first, leaving dashboard reads unblocked; only
                # hold the data lock for the local installation.
                self.data_dir.mkdir(parents=True, exist_ok=True)
                with tempfile.TemporaryDirectory(prefix=".transfer-", dir=self.data_dir) as tmp:
                    local_snapshot = Path(tmp) / "league.dominator"
                    shutil.copyfile(snapshot, local_snapshot)
                    with self.data_lock:
                        manifest = import_snapshot(local_snapshot, self.data_dir, replace=True, expected_slug=slug)
                        self.on_update(slug)
                self._revision = manifest["revision"]
                self.settings["received_revision"] = self._revision
                write_json(self.settings_path, self.settings)
                message = "Loaded the latest Mac snapshot"
            self.status.update(state="current", message=message, revision=manifest["revision"],
                               updated_at=datetime.now(timezone.utc).isoformat())
        except Exception as exc:
            self.status.update(state="waiting", message=str(exc))
        finally:
            self.lock.release()

    def start(self):
        def loop():
            while not self.stop_event.is_set():
                self.tick()
                self.stop_event.wait(60)
        threading.Thread(target=loop, daemon=True, name="folder-sync").start()

    def close(self):
        self.stop_event.set()
        # Allow an in-progress SQLite backup to finish before process exit.
        with self.lock:
            pass
