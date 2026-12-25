"""Hermetic tests for the StatsPlus client's HTTP 5xx retry (#63).

_fetch retries 500/502/503/504 on its own budget (_HTTP5XX_WAITS), independent
of the `_retries` argument. 401 handling and the 429 path are untouched, and
other 4xx responses are never retried.
"""

from __future__ import annotations

import io
import sys
import urllib.error
from email.message import Message
from pathlib import Path
from typing import Optional

import pytest

sys.path.insert(0, str(Path(__file__).parent.parent / "src"))

from statsplusplus.client import statsplus as client

_URL = "https://statsplus.net/emlb/api/players/"
_RENDER_URL = "https://statsplus.net/emlb/api/teambatstats/?year=2030"


def _http_error(code: int, body: str = "", retry_after: Optional[str] = None,
                url: str = _URL) -> urllib.error.HTTPError:
    hdrs = Message()
    hdrs["Content-Type"] = "text/plain"
    if retry_after is not None:
        hdrs["Retry-After"] = retry_after
    return urllib.error.HTTPError(url, code, "Error", hdrs, io.BytesIO(body.encode()))


class _FakeResp:
    def __init__(self, body: str, content_type: str = "application/json") -> None:
        self._raw = body.encode("utf-8")
        self.headers = {"Content-Type": content_type}

    def read(self) -> bytes:
        return self._raw

    def __enter__(self) -> "_FakeResp":
        return self

    def __exit__(self, *args: object) -> bool:
        return False


def _install(monkeypatch, outcomes):
    """Patch urlopen to replay `outcomes` (exceptions raised, others returned).
    Returns (calls, sleeps)."""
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


def test_503_then_200_returns_body_and_sleeps_first_wait(monkeypatch):
    calls, sleeps = _install(monkeypatch, [_http_error(503), _FakeResp("data")])
    assert client._fetch(_URL) == "data"
    assert len(calls) == 2
    assert sleeps == [5]


def test_persistent_503_raises_after_budget_exhausted(monkeypatch):
    n = len(client._HTTP5XX_WAITS)
    assert client._HTTP5XX_WAITS == (5, 15, 30)
    calls, sleeps = _install(monkeypatch, [_http_error(503) for _ in range(n + 1)])
    with pytest.raises(urllib.error.HTTPError) as ei:
        client._fetch(_URL)
    assert ei.value.code == 503
    assert len(calls) == n + 1
    assert sleeps == [5, 15, 30]


@pytest.mark.parametrize("code", [500, 502, 504])
def test_other_retryable_5xx_codes_are_retried(monkeypatch, code):
    calls, sleeps = _install(monkeypatch, [_http_error(code), _FakeResp("ok")])
    assert client._fetch(_URL) == "ok"
    assert len(calls) == 2


@pytest.mark.parametrize("code", [400, 403, 404])
def test_other_4xx_are_not_retried(monkeypatch, code):
    calls, sleeps = _install(monkeypatch, [_http_error(code), _FakeResp("ok")])
    with pytest.raises(urllib.error.HTTPError) as ei:
        client._fetch(_URL)
    assert ei.value.code == code
    assert len(calls) == 1
    assert sleeps == []


def test_501_is_not_retried(monkeypatch):
    calls, sleeps = _install(monkeypatch, [_http_error(501), _FakeResp("ok")])
    with pytest.raises(urllib.error.HTTPError):
        client._fetch(_URL)
    assert len(calls) == 1


def test_5xx_retry_works_with_retries_zero(monkeypatch):
    """The 5xx budget is independent of `_retries` (start_ratings_export passes 0)."""
    calls, sleeps = _install(monkeypatch, [_http_error(502), _FakeResp("ok")])
    assert client._fetch(_URL, _retries=0) == "ok"
    assert len(calls) == 2


def test_numeric_retry_after_is_honored_and_capped(monkeypatch):
    calls, sleeps = _install(monkeypatch, [
        _http_error(503, retry_after="12"),
        _http_error(503, retry_after="999"),
        _http_error(503, retry_after="soon"),
        _FakeResp("ok"),
    ])
    assert client._fetch(_URL) == "ok"
    assert sleeps == [12, 60, 30]  # numeric, capped at 60, non-numeric -> schedule


def test_401_auth_body_raises_token_expired_without_retry(monkeypatch):
    calls, sleeps = _install(monkeypatch, [
        _http_error(401, "API token has expired. Log in to refresh."),
        _FakeResp("ok"),
    ])
    with pytest.raises(client.TokenExpiredError):
        client._fetch(_URL)
    assert len(calls) == 1
    assert sleeps == []


def test_429_path_unchanged(monkeypatch):
    calls, sleeps = _install(monkeypatch, [
        _http_error(429, retry_after="7"), _FakeResp("ok")])
    assert client._fetch(_URL) == "ok"
    assert sleeps == [9]  # Retry-After + 2s, as before


class _Clock:
    """Minimal stand-in for the `time` module as seen by the client."""

    def __init__(self, t: float = 1000.0) -> None:
        self.t = t
        self.sleeps: list[float] = []

    def monotonic(self) -> float:
        return self.t

    def sleep(self, s: float) -> None:
        self.sleeps.append(s)
        self.t += s


def test_5xx_on_render_path_waits_out_render_window(monkeypatch):
    clock = _Clock()
    monkeypatch.setattr(client, "_last_render_ts", 0.0)
    calls, _ = _install(monkeypatch, [_http_error(503, url=_RENDER_URL), _FakeResp("ok")])
    monkeypatch.setattr(client, "time", clock)  # shim replaces the module after _install
    assert client._fetch(_RENDER_URL) == "ok"
    assert len(calls) == 2
    # The retry waited about a full render window, not the 5s schedule value.
    assert clock.sleeps == [pytest.approx(client._RENDER_MIN_INTERVAL)]
    assert client._last_render_ts == clock.t
    # A following render request is still paced for a full window.
    clock2 = _Clock(clock.t)
    _install(monkeypatch, [_FakeResp("ok")])
    monkeypatch.setattr(client, "time", clock2)
    client._fetch(_RENDER_URL)
    assert clock2.sleeps and clock2.sleeps[0] == pytest.approx(client._RENDER_MIN_INTERVAL)


def test_5xx_render_retry_after_longer_than_window_is_kept(monkeypatch):
    clock = _Clock()
    monkeypatch.setattr(client, "_last_render_ts", 0.0)
    _install(monkeypatch, [_http_error(503, retry_after="60", url=_RENDER_URL),
                           _FakeResp("ok")])
    monkeypatch.setattr(client, "time", clock)
    client._fetch(_RENDER_URL)
    assert clock.sleeps == [pytest.approx(client._RENDER_MIN_INTERVAL)]


def test_5xx_non_render_schedule_unchanged(monkeypatch):
    calls, sleeps = _install(monkeypatch, [_http_error(503), _http_error(503),
                                           _http_error(503), _FakeResp("ok")])
    assert client._fetch(_URL) == "ok"
    assert sleeps == [5, 15, 30]


@pytest.mark.parametrize("value", ["\u00b2", "0", "-5", "Wed, 21 Oct 2026 07:28:00 GMT",
                                   "", "1.5", "\u0663"])
def test_retry_after_unusable_values_fall_back_to_schedule(monkeypatch, value):
    calls, sleeps = _install(monkeypatch, [_http_error(503, retry_after=value),
                                           _FakeResp("ok")])
    assert client._fetch(_URL) == "ok"
    assert sleeps == [5]


def test_retry_after_below_schedule_is_floored(monkeypatch):
    calls, sleeps = _install(monkeypatch, [_http_error(503, retry_after="1"),
                                           _FakeResp("ok")])
    assert client._fetch(_URL) == "ok"
    assert sleeps == [5]
