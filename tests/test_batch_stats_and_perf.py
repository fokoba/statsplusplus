"""Regression coverage for batched statistics and incremental game history."""
from __future__ import annotations

import json
import sqlite3
from unittest.mock import MagicMock, patch

import pytest

from statsplusplus.client import statsplus as client

class _FakeHTTPResponse:
    def __init__(self, body: str = "", status: int = 200, content_type: str = "text/csv"):
        self.status = status
        self._body = body.encode("utf-8")
        self.headers = {"Content-Type": content_type}

    def read(self) -> bytes:
        return self._body

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

def test_batched_player_stats_encodes_repeated_params_and_level(monkeypatch):
    urls: list[str] = []

    def _fake_fetch(url: str, _retries: int = 3) -> str:
        urls.append(url)
        return "player_id,year,league_id,ab\n1,2032,151,100\n2,2033,152,120\n"

    monkeypatch.setattr(client, "_fetch", _fake_fetch)
    monkeypatch.setattr(client, "_league_url", "test")
    monkeypatch.setattr(client, "_token", "tok")

    rows = client.get_player_batting_stats(year=[2032, 2033], split=1, lid=[151, 152], level=2)
    assert len(rows) == 2
    assert len(urls) == 1
    assert urls[0] == (
        "https://statsplus.net/test/api/playerbatstatsv2/"
        "?year=2032&year=2033&split=1&level=2&lid=151&lid=152"
    )

    # Scalar params stay backward-compatible
    urls.clear()
    client.get_player_pitching_stats(year=2033, split=2, lid=151)
    assert urls == ["https://statsplus.net/test/api/playerpitchstatsv2/?year=2033&split=2&lid=151"]

    # Fielding supports repeatable year + level
    urls.clear()
    client.get_player_fielding_stats(year=(2031, 2032), level=1)
    assert urls == ["https://statsplus.net/test/api/playerfieldstatsv2/?year=2031&year=2032&level=1"]

def test_batched_params_chunk_over_25_and_skip_empty_sequences(monkeypatch):
    urls: list[str] = []

    def _fake_fetch(url: str, _retries: int = 3) -> str:
        urls.append(url)
        return "player_id,year,ab\n1,2000,10\n"

    monkeypatch.setattr(client, "_fetch", _fake_fetch)
    monkeypatch.setattr(client, "_league_url", "test")
    monkeypatch.setattr(client, "_token", "tok")

    # Empty sequence -> 0 HTTP requests
    assert client.get_player_batting_stats(year=[], split=1) == []
    assert client.get_player_batting_stats(year=2033, lid=[]) == []
    assert urls == []

    # 30 years -> 2 chunks (25 + 5)
    years_30 = list(range(2001, 2031))
    rows = client.get_player_batting_stats(year=years_30, split=1)
    assert len(urls) == 2
    assert len(rows) == 2
    assert urls[0].count("year=") == 25
    assert urls[1].count("year=") == 5

    # 26 years x 26 lids -> 4 chunks (2 x 2)
    urls.clear()
    client.get_player_pitching_stats(year=list(range(2000, 2026)), lid=list(range(100, 126)), split=1)
    assert len(urls) == 4

def test_http_204_returns_empty_list(monkeypatch):
    monkeypatch.setattr(client, "_league_url", "https://statsplus.net/test/api")
    monkeypatch.setattr(client, "_token", "tok")
    monkeypatch.setattr(client, "_render_cache", None)
    with patch("urllib.request.urlopen", return_value=_FakeHTTPResponse(body="", status=204)):
        assert client.get_player_batting_stats(year=[2032, 2033], split=1) == []

def test_get_game_history_supports_start_end_lid_and_repeatable_year(monkeypatch):
    urls: list[str] = []
    monkeypatch.setattr(client, "_fetch", lambda u, _retries=3: (urls.append(u) or "game_id,date\n1,2033-05-15\n"))
    monkeypatch.setattr(client, "_league_url", "test")
    monkeypatch.setattr(client, "_token", "tok")

    rows = client.get_game_history(year=2033, start="2033-05-14", end="2033-05-20", lid=100)
    assert len(rows) == 1
    assert urls == [
        "https://statsplus.net/test/api/gamehistory/?year=2033&start=2033-05-14&end=2033-05-20&lid=100"
    ]

    urls.clear()
    client.get_game_history(year=[2032, 2033])
    assert urls == ["https://statsplus.net/test/api/gamehistory/?year=2032&year=2033"]

def test_upsert_stats_preserves_mlb_null_and_batched_milb_row_league_id(tmp_path):
    from statsplusplus.data import db, refresh

    db.init_schema(tmp_path)
    conn = db.get_connection(tmp_path)

    # MLB upsert: even if CSV row has league_id=100, use_row_league_id=False keeps league_id=NULL
    # so mlb_batting_stats view sees the row.
    refresh._upsert_batting(
        conn,
        [{"player_id": 1, "year": 2033, "team_id": 10, "split_id": 1, "ab": 100, "h": 30, "league_id": 100}],
    )
    assert conn.execute("SELECT league_id FROM batting_stats WHERE player_id=1").fetchone()[0] is None
    assert conn.execute("SELECT COUNT(*) FROM mlb_batting_stats WHERE player_id=1").fetchone()[0] == 1

    # Batched multi-lid MiLB upsert: use_row_league_id=True stores each row's distinct league_id
    refresh._upsert_batting(
        conn,
        [
            {"player_id": 2, "year": 2033, "team_id": 20, "split_id": 1, "ab": 50, "h": 15, "league_id": 151},
            {"player_id": 3, "year": 2033, "team_id": 21, "split_id": 1, "ab": 40, "h": 10, "league_id": 152},
        ],
        use_row_league_id=True,
    )
    lids = dict(conn.execute("SELECT player_id, league_id FROM batting_stats WHERE player_id IN (2, 3)").fetchall())
    assert lids == {2: 151, 3: 152}
    # MiLB rows stay excluded from mlb_batting_stats
    assert conn.execute("SELECT COUNT(*) FROM mlb_batting_stats WHERE player_id IN (2, 3)").fetchone()[0] == 0

    refresh._upsert_pitching(
        conn,
        [
            {"player_id": 4, "year": 2033, "team_id": 20, "split_id": 1, "outs": 30, "league_id": 151},
            {"player_id": 5, "year": 2033, "team_id": 21, "split_id": 1, "outs": 24, "league_id": 152},
        ],
        use_row_league_id=True,
    )
    plids = dict(conn.execute("SELECT player_id, league_id FROM pitching_stats WHERE player_id IN (4, 5)").fetchall())
    assert plids == {4: 151, 5: 152}
    conn.close()

def test_refresh_batches_stats_and_uses_incremental_game_history(tmp_path, monkeypatch):
    """End-to-end mocked refresh verifies:
    - MLB current+prior year, historical gap years, and MiLB leagues are batched into
      multi-year / multi-lid calls instead of per-(year, lid) loops.
    - /gamehistory uses start=<max_played_date> once played games for the year exist.
    """
    from statsplusplus.data import db, refresh

    (tmp_path / "config").mkdir(parents=True)
    (tmp_path / "config" / "league_settings.json").write_text(json.dumps({}))
    (tmp_path / "config" / "state.json").write_text(json.dumps({"game_date": "2033-04-12", "year": 2033}))
    db.init_schema(tmp_path)
    conn = db.get_connection(tmp_path)
    try:
        # Seed 1 played game on 2033-04-10 AND 1 future unplayed game on 2033-05-01 (played=0);
        # incremental /gamehistory must use start='2033-04-10' (ignoring played=0).
        conn.execute(
            "INSERT INTO players (player_id, name, team_id, level, player_league_id) VALUES (1, 'Test MLB', 1, 1, 100)"
        )
        conn.execute(
            "INSERT INTO games (game_id, home_team, away_team, date, runs0, runs1, game_type, played) "
            "VALUES (1, 1, 2, '2033-04-10', 4, 2, 0, 1), (99, 1, 2, '2033-05-01', 0, 0, 0, 0)"
        )
        conn.execute(
            "INSERT INTO team_batting_stats (team_id, year, split_id, name, pa, ab, h) "
            "VALUES (1, 2033, 1, 'Test', 100, 90, 25)"
        )
        # Seed 12 of the 15 historical years so hist_years has exactly 3 missing years (2018..2020)
        for y in range(2021, 2032):
            conn.execute(
                "INSERT INTO batting_stats (player_id, year, team_id, split_id, ab, h, league_id) "
                "VALUES (99, ?, 1, 1, 10, 3, NULL)",
                (y,),
            )
            conn.execute(
                "INSERT INTO batting_stats (player_id, year, team_id, split_id, ab, h, league_id) "
                "VALUES (99, ?, 1, 2, 5, 1, NULL)",
                (y,),
            )
            conn.execute(
                "INSERT INTO fielding_stats (player_id, year, team_id, position, g, league_id) "
                "VALUES (99, ?, 1, 6, 10, NULL)",
                (y,),
            )
        conn.commit()

        bat_calls: list[dict] = []
        pit_calls: list[dict] = []
        fld_calls: list[dict] = []
        gh_calls: list[dict] = []

        def _bat(**kw):
            bat_calls.append(kw)
            yrs = kw["year"] if isinstance(kw["year"], list) else [kw["year"]]
            lids = kw.get("lid")
            if isinstance(lids, list):
                return [
                    {"player_id": 200 + i, "year": yrs[0], "team_id": 20, "split_id": kw["split"], "ab": 10, "h": 3, "league_id": lid}
                    for i, lid in enumerate(lids)
                ]
            return [{"player_id": 1, "year": y, "team_id": 1, "split_id": kw["split"], "ab": 10, "h": 3} for y in yrs]

        def _pit(**kw):
            pit_calls.append(kw)
            yrs = kw["year"] if isinstance(kw["year"], list) else [kw["year"]]
            lids = kw.get("lid")
            if isinstance(lids, list):
                return [
                    {"player_id": 300 + i, "year": yrs[0], "team_id": 20, "split_id": kw["split"], "outs": 9, "league_id": lid}
                    for i, lid in enumerate(lids)
                ]
            return [{"player_id": 2, "year": y, "team_id": 1, "split_id": kw["split"], "outs": 9} for y in yrs]

        def _fld(**kw):
            fld_calls.append(kw)
            yrs = kw["year"] if isinstance(kw["year"], list) else [kw["year"]]
            return [{"player_id": 1, "year": y, "team_id": 1, "position": 6, "g": 5} for y in yrs]

        def _gh(**kw):
            gh_calls.append(kw)
            return [{"game_id": 2, "home_team": 1, "away_team": 2, "date": "2033-04-11", "runs0": 3, "runs1": 1, "game_type": 0, "played": 1}]

        monkeypatch.setattr(refresh.client, "start_ratings_export", lambda: "http://poll")
        monkeypatch.setattr(refresh.client, "get_teams", lambda: [])
        monkeypatch.setattr(refresh.client, "get_players", lambda retired=None: [])
        monkeypatch.setattr(refresh.client, "get_contracts", lambda: [])
        monkeypatch.setattr(refresh.client, "get_contract_extensions", lambda: [])
        monkeypatch.setattr(refresh.client, "get_player_batting_stats", _bat)
        monkeypatch.setattr(refresh.client, "get_player_pitching_stats", _pit)
        monkeypatch.setattr(refresh.client, "get_player_fielding_stats", _fld)
        monkeypatch.setattr(refresh.client, "get_game_history", _gh)
        monkeypatch.setattr(
            refresh.client,
            "get_lgdata",
            lambda: {
                "leagues": [
                    {"league_id": 100, "primary_league": True, "level": 1, "name": "MLB", "abbr": "MLB"},
                    {"league_id": 151, "primary_league": False, "level": 2, "parent_league_id": 100, "name": "AAA", "abbr": "AAA"},
                    {"league_id": 152, "primary_league": False, "level": 3, "parent_league_id": 100, "name": "AA", "abbr": "AA"},
                    {"league_id": 153, "primary_league": False, "level": 4, "parent_league_id": 100, "name": "A+", "abbr": "A+"},
                ]
            },
        )
        monkeypatch.setattr(refresh.client, "get_ratings", lambda *a, **kw: [])
        monkeypatch.setattr(refresh.client, "get_tradeblock", lambda: {})
        monkeypatch.setattr(refresh, "get_league_dir", lambda: tmp_path)
        monkeypatch.setattr(refresh, "BASE", tmp_path)
        monkeypatch.setattr(refresh, "_upsert_team_stats", lambda *a, **kw: None)
        monkeypatch.setattr(refresh, "_compute_milb_averages", lambda *a, **kw: None)
        monkeypatch.setattr(refresh, "_detect_league_structure", lambda *a, **kw: None)
        monkeypatch.setattr(refresh, "_refresh_league_averages", lambda *a, **kw: None)
        monkeypatch.setattr(refresh, "_refresh_dollar_per_war", lambda *a, **kw: None)
        monkeypatch.setattr(refresh, "_snapshot_ratings_history", lambda *a, **kw: None)
        fake_time = MagicMock()
        fake_time.monotonic.side_effect = [0.0, 35.0]
        fake_time.sleep.return_value = None

        monkeypatch.setattr(refresh, "_refresh_stat_percentiles", lambda *a: None)
        monkeypatch.setattr(refresh, "_detect_minimum_salary", lambda *a: None)
        refresh._refresh_league_body(conn, 2033, "2033-04-12", False, fake_time, tmp_path)

        # Current+prior (3 splits) + 3 hist years batched (3 splits) + MiLB current (1 batched) + MiLB hist (1 batched) = 8 calls
        # (Unbatched would have been 6 + 9 + 3 + 15 = 33 batting calls!)
        assert len(bat_calls) == 8
        assert len(pit_calls) == 8
        # Fielding: 1 batched hist call + 1 batched current+prior call = 2 calls (vs 5 unbatched)
        assert len(fld_calls) == 2
        # Incremental /gamehistory passes start='2033-04-10'
        assert gh_calls == [{"year": 2033, "start": "2033-04-10"}]
        # Re-open DB (_refresh_league_body closes conn) and verify upserted rows
        check_conn = db.get_connection(tmp_path)
        try:
            milb_lids = {
                r[0]
                for r in check_conn.execute(
                    "SELECT DISTINCT league_id FROM batting_stats WHERE league_id IS NOT NULL"
                ).fetchall()
            }
            assert milb_lids == {151, 152, 153}
            # Verify MLB rows kept league_id IS NULL
            mlb_yrs = {
                r[0]
                for r in check_conn.execute(
                    "SELECT DISTINCT year FROM mlb_batting_stats WHERE player_id=1"
                ).fetchall()
            }
            assert mlb_yrs == {2018, 2019, 2020, 2032, 2033}
        finally:
            check_conn.close()
    finally:
        conn.close()

@pytest.mark.parametrize("response_problem", ["history", "missing_current_league", "foreign_current_league"])
def test_refresh_gamehistory_full_pull_when_unplayed_and_milb_batch_fallback(tmp_path, monkeypatch, response_problem):
    """Verify two edge paths:
    1) When games has no played=1 rows for the current year, /gamehistory pulls full year (no start=).
    2) When the batched MiLB history call raises, refresh logs a warning and falls back to per-(year, lid).
    """
    from statsplusplus.data import db, refresh

    (tmp_path / "config").mkdir(parents=True)
    (tmp_path / "config" / "league_settings.json").write_text(json.dumps({}))
    (tmp_path / "config" / "state.json").write_text(json.dumps({"game_date": "2033-04-01", "year": 2033}))
    db.init_schema(tmp_path)
    conn = db.get_connection(tmp_path)
    try:
        conn.execute(
            "INSERT INTO team_batting_stats (team_id, year, split_id, name, pa, ab, h) "
            "VALUES (1, 2033, 1, 'Test', 100, 90, 25)"
        )
        # Only an unplayed game exists for 2033 -> must NOT pass start=
        conn.execute(
            "INSERT INTO games (game_id, home_team, away_team, date, runs0, runs1, game_type, played) "
            "VALUES (1, 1, 2, '2033-04-02', 0, 0, 0, 0)"
        )
        # Seed MLB historical years + 4 of 5 MiLB hist years so only 2028 is missing for MiLB backfill
        for y in range(2018, 2032):
            conn.execute("INSERT INTO batting_stats (player_id, year, team_id, split_id, ab, h, league_id) VALUES (99, ?, 1, 1, 10, 3, NULL)", (y,))
            conn.execute("INSERT INTO batting_stats (player_id, year, team_id, split_id, ab, h, league_id) VALUES (99, ?, 1, 2, 5, 1, NULL)", (y,))
            conn.execute("INSERT INTO fielding_stats (player_id, year, team_id, position, g, league_id) VALUES (99, ?, 1, 6, 10, NULL)", (y,))
        for y in range(2029, 2033):
            conn.execute("INSERT INTO batting_stats (player_id, year, team_id, split_id, ab, h, league_id) VALUES (98, ?, 20, 1, 10, 3, 151)", (y,))
        conn.commit()

        gh_calls: list[dict] = []
        milb_fallback_calls: list[tuple] = []

        def _bat(**kw):
            if isinstance(kw.get("lid"), list) and not isinstance(kw.get("year"), list) and response_problem != "history":
                row = {"player_id": 900, "year": kw["year"], "team_id": 20, "split_id": 1, "ab": 10, "h": 3}
                if response_problem == "foreign_current_league":
                    row["league_id"] = 999
                return [row]
            if isinstance(kw.get("lid"), list) and isinstance(kw.get("year"), list):
                raise RuntimeError("defunct historical lid")
            if isinstance(kw.get("lid"), int):
                milb_fallback_calls.append((kw["year"], kw["lid"]))
                return [{"player_id": 500 + kw["lid"], "year": kw["year"], "team_id": 20, "split_id": 1, "ab": 10, "h": 3}]
            return []

        monkeypatch.setattr(refresh.client, "start_ratings_export", lambda: "http://poll")
        monkeypatch.setattr(refresh.client, "get_teams", lambda: [])
        monkeypatch.setattr(refresh.client, "get_players", lambda retired=None: [])
        monkeypatch.setattr(refresh.client, "get_contracts", lambda: [])
        monkeypatch.setattr(refresh.client, "get_contract_extensions", lambda: [])
        monkeypatch.setattr(refresh.client, "get_player_batting_stats", _bat)
        monkeypatch.setattr(refresh.client, "get_player_pitching_stats", lambda **kw: [])
        monkeypatch.setattr(refresh.client, "get_player_fielding_stats", lambda **kw: [])
        monkeypatch.setattr(refresh.client, "get_game_history", lambda **kw: (gh_calls.append(kw) or []))
        monkeypatch.setattr(
            refresh.client,
            "get_lgdata",
            lambda: {
                "leagues": [
                    {"league_id": 100, "primary_league": True, "level": 1, "name": "MLB", "abbr": "MLB"},
                    {"league_id": 151, "primary_league": False, "level": 2, "parent_league_id": 100, "name": "AAA", "abbr": "AAA"},
                    {"league_id": 152, "primary_league": False, "level": 3, "parent_league_id": 100, "name": "AA", "abbr": "AA"},
                ]
            },
        )
        monkeypatch.setattr(refresh.client, "get_ratings", lambda *a, **kw: [])
        monkeypatch.setattr(refresh.client, "get_tradeblock", lambda: {})
        monkeypatch.setattr(refresh, "get_league_dir", lambda: tmp_path)
        monkeypatch.setattr(refresh, "BASE", tmp_path)
        monkeypatch.setattr(refresh, "_upsert_team_stats", lambda *a, **kw: None)
        monkeypatch.setattr(refresh, "_compute_milb_averages", lambda *a, **kw: None)
        monkeypatch.setattr(refresh, "_detect_league_structure", lambda *a, **kw: None)
        monkeypatch.setattr(refresh, "_refresh_league_averages", lambda *a, **kw: None)
        monkeypatch.setattr(refresh, "_refresh_dollar_per_war", lambda *a, **kw: None)
        monkeypatch.setattr(refresh, "_snapshot_ratings_history", lambda *a, **kw: None)
        fake_time = MagicMock()
        fake_time.monotonic.side_effect = [0.0, 35.0]
        fake_time.sleep.return_value = None

        monkeypatch.setattr(refresh, "_refresh_stat_percentiles", lambda *a: None)
        monkeypatch.setattr(refresh, "_detect_minimum_salary", lambda *a: None)
        refresh._refresh_league_body(conn, 2033, "2033-04-01", False, fake_time, tmp_path)

        # No played games for 2033 -> full year pull without start=
        assert gh_calls == [{"year": 2033}]
        # Batched MiLB hist call failed -> fell back to per-(year, lid) for missing year 2028
        assert milb_fallback_calls == ([(2033, 151), (2033, 152)] if response_problem != "history" else []) + [(2028, 151), (2028, 152)]
        check_conn = db.get_connection(tmp_path)
        try:
            stored = {
                r[0] for r in check_conn.execute("SELECT league_id FROM batting_stats WHERE year=2028 AND league_id IS NOT NULL").fetchall()
            }
            assert stored == {151, 152}
            assert check_conn.execute("SELECT COUNT(*) FROM batting_stats WHERE player_id=900").fetchone()[0] == 0
        finally:
            check_conn.close()
    finally:
        conn.close()


def test_ambiguous_minor_league_rows_are_rejected_before_storage():
    import pytest
    from statsplusplus.data.refresh import _validate_minor_stats
    with pytest.raises(ValueError, match="league IDs"):
        _validate_minor_stats([{"player_id": 1}], [151, 152])
    with pytest.raises(ValueError, match="league IDs"):
        _validate_minor_stats([{"player_id": 1, "league_id": 999}], [151, 152])
    _validate_minor_stats([{"player_id": 1}], [151])
    _validate_minor_stats([{"player_id": 1, "league_id": 151}], [151, 152])
