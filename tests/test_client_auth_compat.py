"""Offline regression tests for selective upstream API authentication fixes."""

from __future__ import annotations

import io
import json
import logging
import sys
import urllib.error
from email.message import Message
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent.parent / "src"))

from statsplusplus.client import statsplus as client

def _http_error(code: int, body: str, url: str = "https://statsplus.net/test/api/players/") -> urllib.error.HTTPError:
    hdrs = Message()
    hdrs["Content-Type"] = "text/plain"
    return urllib.error.HTTPError(url, code, "Error", hdrs, io.BytesIO(body.encode("utf-8")))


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


# ---------------------------------------------------------------------------
# R1: HTTP 401 classification & TokenExpiredError
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "body",
    [
        "API token has expired. Tokens are valid for 90 days.",
        "Invalid or unknown API token",
        "This API requires user to be logged in",
        "Invalid Token",
        "Token expired",
        "Missing API token",
        "Missing token",
        "Unauthorized",
    ],
)
def test_fetch_401_auth_body_raises_token_expired_without_retry(monkeypatch, body):
    calls = {"n": 0}
    monkeypatch.setattr(client, "_resolve_creds", lambda: ("emlb", "", "tok-abc"))

    def fake_urlopen(req, **kw):
        calls["n"] += 1
        raise _http_error(401, body, req.full_url)

    monkeypatch.setattr(client.urllib.request, "urlopen", fake_urlopen)

    with pytest.raises(client.TokenExpiredError):
        client._fetch("https://statsplus.net/emlb/api/players/")
    assert calls["n"] == 1


def test_fetch_401_invalid_param_reraises_readable_http_error_without_retry(monkeypatch):
    calls = {"n": 0}
    monkeypatch.setattr(client, "_resolve_creds", lambda: ("emlb", "", "tok-abc"))

    def fake_urlopen(req, **kw):
        calls["n"] += 1
        raise _http_error(401, "Invalid year: 9999", req.full_url)

    monkeypatch.setattr(client.urllib.request, "urlopen", fake_urlopen)

    with pytest.raises(urllib.error.HTTPError) as exc_info:
        client._fetch("https://statsplus.net/emlb/api/playerbatstatsv2/?year=9999")
    assert exc_info.value.code == 401
    # Body stream must remain readable by downstream callers after _fetch inspects it.
    assert exc_info.value.read() == b"Invalid year: 9999"
    assert calls["n"] == 1


def test_fetch_200_plaintext_expired_token_still_raises_token_expired(monkeypatch):
    monkeypatch.setattr(client, "_resolve_creds", lambda: ("emlb", "", "tok-abc"))
    monkeypatch.setattr(
        client.urllib.request,
        "urlopen",
        lambda req, **kw: _FakeResp("API token has expired.", content_type="text/plain"),
    )
    with pytest.raises(client.TokenExpiredError):
        client._fetch("https://statsplus.net/emlb/api/players/")


# ---------------------------------------------------------------------------
# R2: Authorization: Bearer header (no ?token= on URLs)
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "url",
    [
        "https://statsplus.net/emlb/api/players/",
        "https://statsplus.net/emlb/api/players/?retired=0",
        "https://statsplus.net/emlb/api/mycsv/?request=req-123",
    ],
)
def test_fetch_sends_bearer_header_and_never_appends_token_query(monkeypatch, url):
    captured = {}
    monkeypatch.setattr(client, "_resolve_creds", lambda: ("emlb", "", "secret-tok-999"))

    def fake_urlopen(req, **kw):
        captured["url"] = req.full_url
        captured["auth"] = req.get_header("Authorization")
        return _FakeResp("[]", content_type="application/json")

    monkeypatch.setattr(client.urllib.request, "urlopen", fake_urlopen)

    assert client._fetch(url) == "[]"
    assert captured["url"] == url
    assert "token=" not in captured["url"]
    assert captured["auth"] == "Bearer secret-tok-999"


def test_tokencheck_sends_bearer_header_and_redacts_errors(monkeypatch):
    captured = {}

    def ok_urlopen(req, **kw):
        captured["url"] = req.full_url
        captured["auth"] = req.get_header("Authorization")
        return _FakeResp("44", content_type="text/plain")

    monkeypatch.setattr(client.urllib.request, "urlopen", ok_urlopen)
    ok, detail = client.tokencheck("emlb", "tok-secret-1234")
    assert (ok, detail) == (True, "44")
    assert captured["url"] == "https://statsplus.net/emlb/api/tokencheck/"
    assert "token=" not in captured["url"]
    assert captured["auth"] == "Bearer tok-secret-1234"

    # HTTP 400 and HTTP 401 both return (False, detail) with any echoed token scrubbed.
    for code in (400, 401):
        monkeypatch.setattr(
            client.urllib.request,
            "urlopen",
            lambda req, _c=code, **kw: (_ for _ in ()).throw(
                _http_error(_c, "Invalid Token: tok-secret-1234", req.full_url)
            ),
        )
        ok, detail = client.tokencheck("emlb", "tok-secret-1234")
        assert ok is False
        assert "tok-secret-1234" not in detail
        assert "[redacted]" in detail


# ---------------------------------------------------------------------------

@pytest.mark.parametrize("status", [200, 401])
def test_cookie_fallback_and_login_failure_remain_supported(monkeypatch, status):
    monkeypatch.setattr(client, "_resolve_creds", lambda: ("test", "session=cookie", ""))
    seen = []
    def fetch(req, **kw):
        seen.append(req)
        if status == 401:
            raise _http_error(401, "This API requires user to be logged in")
        return _FakeResp("This API requires user to be logged in", "text/plain")
    monkeypatch.setattr(client.urllib.request, "urlopen", fetch)
    with pytest.raises(client.CookieExpiredError):
        client._fetch("https://statsplus.net/test/api/players/")
    assert seen[0].get_header("Cookie") == "session=cookie"
    assert seen[0].get_header("Authorization") is None


def test_poll_job_query_token_is_preserved(monkeypatch):
    monkeypatch.setattr(client, "_resolve_creds", lambda: ("test", "", "team-token"))
    url = "https://statsplus.net/test/api/mycsv/?request=job&token=job-token"
    def fetch(req, **kw):
        assert req.full_url == url
        assert req.get_header("Authorization") == "Bearer team-token"
        return _FakeResp("ID,Name\n1,Example\n", "text/csv")
    monkeypatch.setattr(client.urllib.request, "urlopen", fetch)
    assert client._fetch(url).startswith("ID,Name")


def test_short_plaintext_csv_is_not_an_auth_error(monkeypatch):
    monkeypatch.setattr(client, "_resolve_creds", lambda: ("test", "", "token"))
    data = "ID,Name\n1,Unauthorized Example\n"
    monkeypatch.setattr(client.urllib.request, "urlopen", lambda *a, **kw: _FakeResp(data, "text/plain"))
    assert client._fetch("https://statsplus.net/test/api/players/") == data
