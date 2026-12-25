"""Consistent SQLite snapshots for local import and one-way folder sync."""
from __future__ import annotations

from contextlib import closing
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import re
import shutil
import sqlite3
import tempfile
import uuid
import zipfile

FORMAT = "ootp-dominator-league"
MAX_BYTES = 4 * 1024**3
MAX_FILES = 10000
SENSITIVE = {"statsplus_cookie", "statsplus_token", "flask_secret_key",
             "sessionid", "csrftoken", "api_token", "password", "token", "cookie",
             "session_id", "csrf_token", "authorization", "secret", "access_token",
             "refresh_token", "auth_token"}


def validate_slug(slug: str) -> str:
    if not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", slug):
        raise ValueError("Invalid league folder name")
    return slug.lower()


def read_json(path: Path) -> dict:
    result = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(result, dict):
        raise ValueError(f"Invalid settings file: {path.name}")
    return result


def write_json(path: Path, value: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.{uuid.uuid4().hex}.tmp")
    try:
        tmp.write_text(json.dumps(value, indent=2) + "\n", encoding="utf-8")
        os.replace(tmp, path)
    finally:
        tmp.unlink(missing_ok=True)


def _redact(value):
    if isinstance(value, dict):
        return {k: _redact(v) for k, v in value.items() if k.lower() not in SENSITIVE}
    if isinstance(value, list):
        return [_redact(v) for v in value]
    return value


def _validate_league(folder: Path) -> None:
    if not (folder / "league.db").is_file():
        raise ValueError("Choose a league folder containing league.db and config.")
    read_json(folder / "config/league_settings.json")
    with closing(sqlite3.connect((folder / "league.db").as_uri() + "?mode=ro", uri=True)) as db:
        if db.execute("PRAGMA quick_check").fetchone()[0] != "ok":
            raise ValueError("The league database failed its integrity check")
        if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='players'").fetchone():
            raise ValueError("This is not a Dominator league database")


def _backup_db(source: Path, target: Path) -> None:
    with closing(sqlite3.connect(source.as_uri() + "?mode=ro", uri=True)) as src:
        with closing(sqlite3.connect(target)) as dst:
            src.backup(dst, pages=2048, sleep=.05)
            dst.execute("PRAGMA journal_mode=DELETE")


def _digest(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024**2), b""):
            h.update(chunk)
    return h.hexdigest()


def _stage(source: Path, stage: Path, *, redact: bool) -> None:
    _validate_league(source)
    _backup_db(source / "league.db", stage / "league.db")
    (stage / "config").mkdir()
    for file in sorted((source / "config").rglob("*.json")):
        if file.is_symlink() or any(p.is_symlink() for p in file.parents if p != source):
            raise ValueError("Linked configuration files cannot be imported")
        value = json.loads(file.read_text(encoding="utf-8"))
        target = stage / file.relative_to(source)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(json.dumps(_redact(value) if redact else value), encoding="utf-8")


def import_folder(source: Path, data_dir: Path) -> str:
    """Copy a source league without altering it or overwriting an existing one."""
    source = source.expanduser().resolve()
    slug = validate_slug(source.name)
    data_dir.mkdir(parents=True, exist_ok=True)
    destination = data_dir / slug
    if destination.exists():
        raise ValueError("This league already exists. Import into a clean installation.")
    with tempfile.TemporaryDirectory(prefix=".import-", dir=data_dir) as tmp:
        stage = Path(tmp) / "league"
        stage.mkdir()
        _stage(source, stage, redact=False)
        # Export paths belong to the computer they were selected on.
        (stage / "config/local_paths.json").unlink(missing_ok=True)
        os.replace(stage, destination)
    return slug


def export_snapshot(source: Path, destination: Path) -> dict:
    """Publish an atomic, credential-free database/settings snapshot."""
    source = source.resolve()
    slug = validate_slug(source.name)
    destination.parent.mkdir(parents=True, exist_ok=True)
    temporary = destination.with_name(f".{destination.name}.{uuid.uuid4().hex}.tmp")
    try:
        with tempfile.TemporaryDirectory(prefix="dominator-export-") as tmp:
            stage = Path(tmp)
            _stage(source, stage, redact=True)
            (stage / "config/local_paths.json").unlink(missing_ok=True)
            manifest = {"format": FORMAT, "version": 1, "slug": slug,
                        "revision": uuid.uuid4().hex,
                        "exported_at": datetime.now(timezone.utc).isoformat(), "files": {}}
            with zipfile.ZipFile(temporary, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=1) as archive:
                for file in sorted(p for p in stage.rglob("*") if p.is_file()):
                    name = file.relative_to(stage).as_posix()
                    manifest["files"][name] = {"bytes": file.stat().st_size, "sha256": _digest(file)}
                    archive.write(file, name)
                archive.writestr("manifest.json", json.dumps(manifest))
        os.replace(temporary, destination)
        return manifest
    finally:
        temporary.unlink(missing_ok=True)


def read_snapshot_manifest(path: Path) -> dict:
    with zipfile.ZipFile(path) as archive:
        if archive.getinfo("manifest.json").file_size > 4 * 1024**2:
            raise ValueError("Snapshot manifest is too large")
        obj = json.loads(archive.read("manifest.json"))
    if not isinstance(obj, dict) or obj.get("format") != FORMAT or obj.get("version") != 1:
        raise ValueError("Unsupported Dominator snapshot")
    validate_slug(obj.get("slug", ""))
    if not re.fullmatch(r"[a-f0-9]{32}", obj.get("revision", "")):
        raise ValueError("Invalid snapshot revision")
    return obj


def import_snapshot(path: Path, data_dir: Path, *, replace: bool = False, expected_slug: str | None = None) -> dict:
    """Validate before installation; replacement is reserved for paired sync."""
    manifest = read_snapshot_manifest(path)
    slug = validate_slug(manifest["slug"])
    if expected_slug and slug != expected_slug:
        raise ValueError("This snapshot belongs to a different league")
    destination = data_dir / slug
    if destination.exists() and not replace:
        raise ValueError("This league already exists. Automatic sync can update a paired copy.")
    data_dir.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix=".receive-", dir=data_dir) as tmp:
        stage = Path(tmp)
        with zipfile.ZipFile(path) as archive:
            entries = archive.infolist()
            if len(entries) > MAX_FILES or sum(i.file_size for i in entries) > MAX_BYTES:
                raise ValueError("Snapshot exceeds the supported size")
            names = [i.filename for i in entries]
            if len(names) != len(set(names)) or set(names) != set(manifest["files"]) | {"manifest.json"}:
                raise ValueError("Snapshot file list is invalid")
            for name, expected in manifest["files"].items():
                relative = PurePosixPath(name)
                if (relative.is_absolute() or ".." in relative.parts or "\\" in name
                    or ":" in name or (name != "league.db" and
                    not (len(relative.parts) >= 2 and relative.parts[0] == "config" and name.endswith(".json")))):
                    raise ValueError("Snapshot contains an invalid path")
                target = stage.joinpath(*relative.parts)
                target.parent.mkdir(parents=True, exist_ok=True)
                with archive.open(name) as src, target.open("wb") as dst:
                    shutil.copyfileobj(src, dst, length=1024**2)
                if target.stat().st_size != expected["bytes"] or _digest(target) != expected["sha256"]:
                    raise ValueError("Snapshot is incomplete or damaged")
        _validate_league(stage)
        if destination.exists():
            # The receiver runs no ingest/refresh jobs. SQLite's backup API
            # updates its live DB transactionally, including WAL readers.
            _backup_db(stage / "league.db", destination / "league.db")
            for file in (stage / "config").rglob("*.json"):
                write_json(destination / file.relative_to(stage), json.loads(file.read_text(encoding="utf-8")))
        else:
            installed = data_dir / f".install-{uuid.uuid4().hex}"
            shutil.move(str(stage), installed)
            os.replace(installed, destination)
    return manifest


def league_fingerprint(folder: Path) -> tuple:
    """Detect database, WAL and configuration changes without hashing the DB."""
    files = [folder / name for name in ("league.db", "league.db-wal")]
    files.extend(sorted((folder / "config").rglob("*.json")))
    result = []
    for path in files:
        try:
            stat = path.stat()
            result.append((str(path.relative_to(folder)), stat.st_size, stat.st_mtime_ns))
        except FileNotFoundError:
            pass
    return tuple(result)
