"""Hermetic tests for start_ratings_export's 'ratings are being updated' handling
and 5xx independence (#63), plus the refresh error mapping in web/api_routes.py."""

from __future__ import annotations

import io
import sys
import urllib.error
from email.message import Message
from pathlib import Path

import pytest

ROOT = Path(__file__).parent.parent
sys.path.insert(0, str(ROOT / "src"))

from statsplusplus.client import statsplus as client

_UPDATING = "Ratings are being updated, please try again shortly."
_POLL = "https://statsplus.net/emlb/api/ratings/abc123"


class _FakeResp:
    def __init__(self, body: str, content_type: str = "text/plain") -> None:
        self._raw = body.encode("utf-8")
        self.headers = {"Content-Type": content_type}

    def read(self) -> bytes:
        return self._raw

    def __enter__(self) -> "_FakeResp":
        return self

    def __exit__(self, *args: object) -> bool:
        return False


def _http_error(code: int) -> urllib.error.HTTPError:
    hdrs = Message()
    hdrs["Content-Type"] = "text/plain"
    return urllib.error.HTTPError(
        "https://statsplus.net/emlb/api/ratings/", code, "Error", hdrs, io.BytesIO(b""))


def _install(monkeypatch, outcomes):
    calls: list[str] = []
    sleeps: list[float] = []
    queue = list(outcomes)

    def fake_urlopen(req, *a, **k):
        calls.append(req.full_url)
        out = queue.pop(0)
        if isinstance(out, BaseException):
            raise out
        return out

    monkeypatch.setattr(client, "_resolve_creds", lambda: ("emlb", "", "tok"))
    monkeypatch.setattr(client.urllib.request, "urlopen", fake_urlopen)
    monkeypatch.setattr(client.time, "sleep", lambda s: sleeps.append(s))
    return calls, sleeps


def test_updating_then_url_returns_poll_url(monkeypatch):
    calls, sleeps = _install(monkeypatch, [_FakeResp(_UPDATING), _FakeResp(_POLL)])
    assert client.start_ratings_export() == _POLL
    assert len(calls) == 2
    assert sleeps and sum(sleeps) < 90


def test_persistent_updating_raises_typed_error_with_bounded_sleep(monkeypatch):
    calls, sleeps = _install(monkeypatch, [_FakeResp(_UPDATING) for _ in range(5)])
    with pytest.raises(client.RatingsUpdatingError) as ei:
        client.start_ratings_export()
    assert not isinstance(ei.value, client.RateLimitedError)
    assert len(calls) == 3
    assert sum(sleeps) < 90
    msg = str(ei.value).lower()
    assert "updat" in msg and "once per 5 minutes" not in msg


def test_5xx_then_url_returns_poll_url(monkeypatch):
    """_fetch is called with _retries=0; the 5xx retry must still apply."""
    calls, sleeps = _install(monkeypatch, [_http_error(503), _FakeResp(_POLL)])
    assert client.start_ratings_export() == _POLL
    assert len(calls) == 2


def test_5xx_then_updating_then_url(monkeypatch):
    calls, sleeps = _install(
        monkeypatch, [_http_error(502), _FakeResp(_UPDATING), _FakeResp(_POLL)])
    assert client.start_ratings_export() == _POLL
    assert len(calls) == 3


def test_long_cooldown_still_raises_rate_limited(monkeypatch):
    calls, sleeps = _install(monkeypatch, [
        _FakeResp("Request too soon, wait 240 seconds before requesting again")])
    with pytest.raises(client.RateLimitedError) as ei:
        client.start_ratings_export()
    assert ei.value.seconds == 240
    assert len(calls) == 1
    assert sleeps == []


def test_unexpected_body_still_raises_value_error(monkeypatch):
    _install(monkeypatch, [_FakeResp("garbage")])
    with pytest.raises(ValueError):
        client.start_ratings_export()


# -- api_routes refresh error mapping ---------------------------------------


def _routes():
    sys.path.insert(0, str(ROOT / "web"))
    import api_routes
    return api_routes


def test_refresh_error_message_maps_ratings_updating():
    err = ("Traceback (most recent call last):\n  ...\n"
           "statsplusplus.client.statsplus.RatingsUpdatingError: "
           + str(client.RatingsUpdatingError()))
    msg = _routes()._refresh_error_message(err)
    assert "updat" in msg.lower()
    assert "once per 5 minutes" not in msg
    assert "RatingsUpdatingError" not in msg


def test_refresh_error_message_keeps_existing_branches():
    from statsplusplus.client import RatingsUpdatingError as ReExported
    assert ReExported is client.RatingsUpdatingError
    r = _routes()
    assert "token" in r._refresh_error_message("TokenExpiredError: x").lower()
    assert "once per 5 minutes" in r._refresh_error_message(
        "RateLimitedError: Try again in about 90 seconds.")
    assert r._refresh_error_message("a\nValueError: boom") == "ValueError: boom"
    assert r._refresh_error_message("") == "Unknown error"
