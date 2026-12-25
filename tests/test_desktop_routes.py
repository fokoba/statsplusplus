"""The local desktop session gates routes before the dashboard middleware."""
from pathlib import Path
import sys
from types import SimpleNamespace

from flask import Flask, g
import pytest

from statsplusplus.desktop import app as desktop_app


@pytest.fixture
def desktop(monkeypatch, tmp_path):
    app = Flask(__name__)
    app.secret_key = "test-session-secret"
    @app.before_request
    def original_context():
        g.dashboard_context = True
    @app.get("/sample")
    def sample():
        return {"context": g.dashboard_context, "locked": d.sync.data_lock.locked()}
    monkeypatch.setattr(desktop_app, "load_dashboard", lambda: SimpleNamespace(app=app))
    monkeypatch.setitem(sys.modules, "webview", SimpleNamespace(FileDialog=SimpleNamespace(OPEN=1, SAVE=2, FOLDER=3)))
    d = desktop_app.DesktopSession(tmp_path)
    d.origin = "http://127.0.0.1:54321"
    return d


def unlock(d, client):
    response = client.get('/desktop/unlock', query_string={'key': d.token}, base_url=d.origin)
    assert response.status_code == 302


def test_local_server_requires_its_launch_session(desktop):
    c = desktop.app.test_client()
    assert c.get('/sample', base_url=desktop.origin).status_code == 403
    assert c.get('/desktop/unlock?key=wrong', base_url=desktop.origin).status_code == 403
    unlock(desktop, c)
    assert c.get('/sample', base_url=desktop.origin).status_code == 200
    assert c.get('/sample', base_url='http://attacker.example:54321').status_code == 403


def test_cross_site_posts_do_not_open_file_picker(desktop):
    c = desktop.app.test_client(); unlock(desktop, c)
    called = []
    desktop.choose = lambda *args, **kwargs: called.append(True)
    assert c.post('/desktop/action/import-backup', base_url=desktop.origin).status_code == 403
    assert c.post('/desktop/action/import-backup', base_url=desktop.origin,
                  headers={'Origin': 'https://attacker.example'}).status_code == 403
    assert not called
    assert c.post('/desktop/action/import-backup', base_url=desktop.origin,
                  headers={'Origin': desktop.origin}).status_code == 200
    assert called


def test_receiver_blocks_writes_and_serializes_snapshot_reads(desktop):
    c = desktop.app.test_client(); unlock(desktop, c)
    desktop.sync.settings['mode'] = 'receive'
    response = c.get('/sample', base_url=desktop.origin)
    assert response.json == {'context': True, 'locked': True}
    assert not desktop.sync.data_lock.locked()
    assert c.post('/sample', base_url=desktop.origin, headers={'Origin': desktop.origin}).status_code == 409
    assert c.get('/desktop/status', base_url=desktop.origin).status_code == 200
    assert not desktop.sync.data_lock.locked()


def test_desktop_open_dashboard_has_accessible_loading_bar(desktop):
    from jinja2 import FileSystemLoader
    desktop.app.jinja_loader = FileSystemLoader(str(Path(__file__).resolve().parents[1] / "web/templates"))
    config = desktop.data_dir / "testleague/config"
    config.mkdir(parents=True)
    (config / "league_settings.json").write_text("{}")
    client = desktop.app.test_client()
    unlock(desktop, client)
    html = client.get("/desktop", base_url=desktop.origin).get_data(as_text=True)
    assert 'id="open-dashboard" href="/"' in html
    assert 'id="dashboard-loading" class="dashboard-loading" hidden' in html
    assert 'role="progressbar" aria-label="Loading dashboard"' in html
