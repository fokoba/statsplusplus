"""Run the full dashboard in a native window with a loopback-only server."""
from __future__ import annotations

import argparse
import importlib.util
import json
import logging
import os
from pathlib import Path
import secrets
import sys
import threading
import time
from urllib.parse import urlsplit

from .storage import (export_snapshot, import_folder, import_snapshot, read_json,
                      read_snapshot_manifest, write_json)
from .sync import FolderSync


def default_data_dir() -> Path:
    if sys.platform == "darwin":
        return Path.home() / "Library/Application Support/OOTP Dominator/data"
    if sys.platform == "win32":
        return Path(os.environ.get("LOCALAPPDATA", Path.home() / "AppData/Local")) / "OOTP Dominator/data"
    return Path(os.environ.get("XDG_DATA_HOME", Path.home() / ".local/share")) / "ootp-dominator/data"


class InstanceLock:
    """OS-managed lock, automatically released after an abnormal exit."""
    def __init__(self, path):
        self.file = path.open("a+b")
        self.file.seek(0)
        try:
            if sys.platform == "win32":
                import msvcrt
                if path.stat().st_size == 0:
                    self.file.write(b"0"); self.file.flush(); self.file.seek(0)
                msvcrt.locking(self.file.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(self.file.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            self.file.close()
            raise RuntimeError("Dominator is already running with this data folder") from None

    def close(self):
        self.file.close()


def load_dashboard():
    from statsplusplus.runtime import resource_root
    root = resource_root()
    sys.path[:0] = [str(root / "web"), str(root / "scripts"), str(root / "src")]
    spec = importlib.util.spec_from_file_location("dominator_dashboard", root / "web/app.py")
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    module.app.debug = False
    return module


class DesktopSession:
    def __init__(self, data_dir: Path):
        self.data_dir = data_dir
        self.window = None
        self.sync = FolderSync(data_dir, self.activate)
        self.token = secrets.token_urlsafe(32)
        self.origin = ""
        self.module = load_dashboard()
        self.app = self.module.app
        self.app.config["SESSION_COOKIE_NAME"] = "dominator_desktop"
        self._install_routes()

    def activate(self, slug):
        from statsplusplus.config.league_context import APP_CONFIG_PATH
        cfg = read_json(APP_CONFIG_PATH) if APP_CONFIG_PATH.exists() else {}
        cfg["active_league"] = slug
        write_json(APP_CONFIG_PATH, cfg)
        self.module._pos_adj_slug = None

    def choose(self, kind, **kwargs):
        if self.window is None:
            raise ValueError("The desktop window is not ready")
        result = self.window.create_file_dialog(kind, **kwargs)
        return Path(result[0]) if result else None

    def _install_routes(self):
        from flask import abort, g, jsonify, redirect, request, session
        import webview

        def protect_local_session():
            # A random launch token establishes the window's session. Reject
            # cross-site writes and DNS rebinding before any dashboard route.
            if request.host != urlsplit(self.origin).netloc:
                logging.getLogger("statspp.desktop").warning("Rejected desktop request with unexpected host")
                abort(403)
            if request.path == "/desktop/unlock":
                supplied = request.args.get("key", "")
                if not secrets.compare_digest(supplied, self.token):
                    abort(403)
                session["desktop_access"] = self.token
                return redirect("/desktop")
            if not secrets.compare_digest(session.get("desktop_access", ""), self.token):
                logging.getLogger("statspp.desktop").warning("Rejected desktop request without its launch session: %s", request.path)
                abort(403)
            if request.method not in ("GET", "HEAD", "OPTIONS") and request.headers.get("Origin") != self.origin:
                abort(403)
            if request.path.startswith("/desktop"):
                return None
            if self.sync.mode == "receive" and request.method not in ("GET", "HEAD", "OPTIONS"):
                return jsonify(error="This computer receives updates from your Mac. Make changes on the Mac."), 409
            if self.sync.mode == "receive":
                self.sync.data_lock.acquire()
                g._desktop_sync_locked = True

        def release_snapshot_lock(error):
            if g.pop("_desktop_sync_locked", False):
                self.sync.data_lock.release()
        # Teardown runs in reverse order: close request DB connections first.
        self.app.teardown_request_funcs.setdefault(None, []).insert(0, release_snapshot_lock)

        original_context = self.app.before_request_funcs[None][0]
        def league_context():
            if not request.path.startswith("/desktop"):
                return original_context()
        self.app.before_request_funcs[None][0] = league_context
        self.app.before_request_funcs[None].insert(0, protect_local_session)

        @self.app.context_processor
        def desktop_context():
            return {"desktop_mode": True, "desktop_receiver": self.sync.mode == "receive"}

        @self.app.get("/desktop")
        def home():
            leagues = [d.name for d in sorted(self.data_dir.iterdir())
                       if (d / "config/league_settings.json").exists()]
            # Render without the normal league-dependent context processor.
            template = self.app.jinja_env.get_template("desktop.html")
            return template.render(leagues=leagues, settings=self.sync.settings, data_dir=str(self.data_dir))

        @self.app.get("/desktop/status")
        def status():
            return jsonify(**self.sync.status, mode=self.sync.mode)

        @self.app.post("/desktop/action/<action>")
        def action(action):
            body = request.get_json(silent=True) or {}
            try:
                if action == "import-folder":
                    path = self.choose(webview.FileDialog.FOLDER)
                    if path:
                        slug = import_folder(path, self.data_dir)
                        self.activate(slug)
                        return jsonify(message=f"Imported {slug.upper()}", reload=True)
                elif action == "import-backup":
                    path = self.choose(webview.FileDialog.OPEN, file_types=("Dominator backup (*.dominator)",))
                    if path:
                        manifest = import_snapshot(path, self.data_dir)
                        self.activate(manifest["slug"])
                        return jsonify(message="League imported", reload=True)
                elif action == "export":
                    slug = body.get("league", "")
                    from .storage import validate_slug
                    slug = validate_slug(slug)
                    path = self.choose(webview.FileDialog.SAVE, save_filename=f"dominator-{slug}.dominator",
                                       file_types=("Dominator backup (*.dominator)",))
                    if path:
                        export_snapshot(self.data_dir / slug, path)
                        return jsonify(message=f"Saved backup to {path}")
                elif action == "sync":
                    mode = body.get("mode", "off")
                    folder = self.choose(webview.FileDialog.FOLDER) if mode != "off" else None
                    if mode != "off" and folder is None:
                        return jsonify(message="Cancelled")
                    slug = body.get("league", "")
                    if mode == "receive":
                        snapshots = list(folder.glob("dominator-*.dominator"))
                        if len(snapshots) != 1:
                            raise ValueError("Choose a shared folder containing exactly one published league snapshot")
                        slug = read_snapshot_manifest(snapshots[0])["slug"]
                    changed_receiver = (mode == "receive") != (self.sync.mode == "receive")
                    self.sync.configure(mode, folder, slug, restart_required=changed_receiver)
                    if changed_receiver:
                        return jsonify(message="Saved. Close and reopen Dominator to apply this sync mode.", restart=True)
                    threading.Thread(target=self.sync.tick, daemon=True).start()
                    return jsonify(message="Sync configured", reload=True)
                elif action == "exports-folder":
                    if self.sync.mode == "receive":
                        raise ValueError("Choose OOTP export folders on the Mac")
                    from .storage import validate_slug
                    slug = validate_slug(body.get("league", ""))
                    if not (self.data_dir / slug / "config/league_settings.json").exists():
                        raise ValueError("Import or set up the league first")
                    folder = self.choose(webview.FileDialog.FOLDER)
                    if folder:
                        write_json(self.data_dir / slug / "config/local_paths.json", {"export_folder": str(folder)})
                        return jsonify(message="OOTP export folder saved")
                else:
                    if action not in ("import-folder", "import-backup", "export", "sync", "exports-folder"):
                        abort(404)
                return jsonify(message="Cancelled")
            except Exception as exc:
                logging.getLogger(__name__).exception("Desktop action failed")
                return jsonify(error=str(exc)), 400


def main():
    parser = argparse.ArgumentParser(description="OOTP Dominator desktop")
    parser.add_argument("--data-dir", type=Path, default=None)
    parser.add_argument("--smoke-test", action="store_true", help="Check the bundled dashboard without opening a window")
    parser.add_argument("--gui-smoke-test", action="store_true", help="Open and verify the native desktop window in CI")
    args = parser.parse_args()
    data_dir = (args.data_dir or default_data_dir()).expanduser().resolve()
    data_dir.mkdir(parents=True, exist_ok=True)
    os.environ["STATSPP_DATA_DIR"] = str(data_dir)
    os.environ["DOMINATOR_DESKTOP"] = "1"
    os.environ.pop("STATSPP_LEAGUE", None)
    desktop_settings = data_dir / "desktop.json"
    receiver = desktop_settings.exists() and read_json(desktop_settings).get("mode") == "receive"
    os.environ["DOMINATOR_RECEIVER"] = "1" if receiver else "0"
    if args.smoke_test or args.gui_smoke_test:
        os.environ["DOMINATOR_RECEIVER"] = "1"  # smoke tests do not start data workers
    from statsplusplus.utils.logging import setup_logging
    setup_logging(data_dir / "logs")
    logging.basicConfig(filename=data_dir / "logs/desktop.log", level=logging.INFO,
                        format="%(asctime)s %(levelname)s %(message)s")
    import webview
    lock = None
    server = None
    desktop = None
    server_thread = None
    stopping = threading.Event()
    try:
        lock = InstanceLock(data_dir / "desktop.lock")
        desktop = DesktopSession(data_dir)
        from waitress import create_server
        server = create_server(desktop.app, host="127.0.0.1", port=0, threads=8)
        desktop.origin = f"http://127.0.0.1:{server.effective_port}"
        def serve():
            try:
                server.run()
            except (OSError, ValueError, KeyError):
                if not stopping.is_set():
                    logging.getLogger(__name__).exception("Local server stopped unexpectedly")
        server_thread = threading.Thread(target=serve, daemon=True, name="dashboard")
        server_thread.start()
        if args.smoke_test:
            from urllib.request import build_opener, HTTPCookieProcessor
            opener = build_opener(HTTPCookieProcessor())
            with opener.open(f"{desktop.origin}/desktop/unlock?key={desktop.token}") as response:
                assert response.status == 200 and b"OOTP Dominator" in response.read()
            with opener.open(f"{desktop.origin}/onboard") as response:
                assert response.status == 200 and b"Connect" in response.read()
            print("Desktop smoke test passed")
            return
        desktop.window = webview.create_window("OOTP Dominator", f"{desktop.origin}/desktop/unlock?key={desktop.token}",
                                               width=1440, height=940, min_size=(1000, 680))
        webview.settings["ALLOW_DOWNLOADS"] = True
        webview.settings["OPEN_EXTERNAL_LINKS_IN_BROWSER"] = True
        gui_errors = []
        def verify_native_window():
            try:
                if not desktop.window.events.loaded.wait(45):
                    raise RuntimeError("Native window did not load")
                title = desktop.window.evaluate_js("document.title")
                if title != "OOTP Dominator — Desktop":
                    raise RuntimeError(f"Unexpected desktop page: {title!r}")
                # Test the actual event handler and CSS in the packaged native
                # renderer, using a safe local destination rather than league data.
                result = desktop.window.evaluate_js("""(() => {
                    const bar = document.getElementById('dashboard-loading');
                    if (!bar || !bar.hidden) return false;
                    let link = document.getElementById('open-dashboard');
                    if (!link) {
                        link = document.createElement('a');
                        link.id = 'open-dashboard';
                        document.querySelector('.intro').append(link);
                    }
                    link.href = '/desktop?smoke-navigation=1';
                    link.click();
                    return !bar.hidden && getComputedStyle(bar).display !== 'none'
                        && link.getAttribute('aria-disabled') === 'true'
                        && !!bar.querySelector('[role=progressbar]');
                })()""")
                if not result:
                    raise RuntimeError("Dashboard loading bar did not appear on click")
                deadline = time.monotonic() + 15
                while time.monotonic() < deadline:
                    if "smoke-navigation=1" in (desktop.window.get_current_url() or ""):
                        break
                    time.sleep(0.1)
                else:
                    raise RuntimeError("Dashboard loading bar prevented navigation")
                (data_dir / "gui-smoke-passed").write_text("Native dashboard and loading navigation verified", encoding="utf-8")
            except Exception as exc:
                gui_errors.append(exc)
            finally:
                desktop.window.destroy()
        if not args.gui_smoke_test:
            desktop.sync.start()
        webview.start(verify_native_window if args.gui_smoke_test else None,
                      gui="edgechromium" if sys.platform == "win32" else "cocoa",
                      private_mode=False, storage_path=str(data_dir / "window"), debug=False)
        if args.gui_smoke_test and (gui_errors or not (data_dir / "gui-smoke-passed").is_file()):
            raise RuntimeError(f"Native desktop smoke test failed: {gui_errors}")
    except Exception as exc:
        logging.getLogger(__name__).exception("Desktop startup failed")
        if args.smoke_test or args.gui_smoke_test:
            raise
        # A missing WebView2 runtime must still produce a visible error.
        if sys.platform == "win32":
            import ctypes
            ctypes.windll.user32.MessageBoxW(None, str(exc) + "\n\nSee the app data folder's logs. If WebView2 is unavailable, install Microsoft's WebView2 Runtime.", "Dominator could not start", 0x10)
        else:
            import html
            webview.create_window("Dominator could not start", html=f"<h2>Dominator could not start</h2><p>{html.escape(str(exc))}</p><p>Details are in the app data folder's logs.</p>", width=600, height=300)
            webview.start()
    finally:
        if desktop:
            desktop.sync.close()
        from statsplusplus.runtime import stop_jobs
        stop_jobs()
        if server:
            stopping.set()
            server.task_dispatcher.shutdown()
            from waitress import wasyncore
            wasyncore.close_all(server._map)
            if server_thread:
                server_thread.join(timeout=2)
        if lock:
            lock.close()
