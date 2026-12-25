"""Tests for #44: decouple 15-year historical team-stats backfill from blocking first-refresh."""

from __future__ import annotations

import json
import pytest

from statsplusplus.data import db, refresh


def test_derive_team_stats_from_players_computes_accurate_aggregates_and_preserves_api_rows(tmp_path):
    db.init_schema(tmp_path)
    conn = db.get_connection(tmp_path)
    try:
        conn.execute("INSERT INTO teams (team_id, name, level) VALUES (1, 'Mets', '1'), (2, 'Braves', '1')")
        conn.execute("INSERT INTO players (player_id, name, level, player_league_id) VALUES (10, 'H1', '1', 100), (11, 'H2', '1', 100), (20, 'P1', '1', 100)")

        # Seed two hitters on team 1 in 2025 (unpaced player stats)
        conn.executemany(
            "INSERT INTO batting_stats (player_id, year, team_id, split_id, league_id, "
            "pa, ab, h, d, t, hr, r, rbi, bb, ibb, hbp, sf, k, sb) "
            "VALUES (?,?,?,?,NULL,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            [
                (10, 2025, 1, 1, 100, 90, 30, 6, 1, 5, 15, 18, 8, 1, 1, 1, 20, 3),
                (11, 2025, 1, 1, 100, 90, 20, 4, 0, 3, 10, 12, 10, 0, 0, 0, 30, 2),
            ],
        )
        # Seed one pitcher on team 1 in 2025 (outs=270 -> 90.0 IP)
        conn.execute(
            "INSERT INTO pitching_stats (player_id, year, team_id, split_id, league_id, "
            "ip, outs, k, bb, hp, ha, r, er, hra, gs, bf, ab, sf) "
            "VALUES (20, 2025, 1, 1, NULL, 90.0, 270, 90, 27, 3, 80, 40, 36, 9, 15, 360, 330, 0)"
        )
        # Seed an authoritative API row for 2026 to prove INSERT OR IGNORE never overwrites it
        conn.execute(
            "INSERT INTO team_batting_stats (team_id, year, split_id, name, pa, ab, h, r, woba) "
            "VALUES (1, 2026, 1, 'Authoritative Mets', 6000, 5400, 1500, 800, 0.3333)"
        )
        conn.execute(
            "INSERT INTO batting_stats (player_id, year, team_id, split_id, league_id, pa, ab, h, r) "
            "VALUES (10, 2026, 1, 1, NULL, 10, 10, 2, 1)"
        )
        conn.commit()

        tb_n, tp_n = refresh._derive_team_stats_from_players(conn, [2025, 2026])
        conn.commit()
        # 2026 already had an authoritative row (ignored), so only 2025 was inserted
        assert tb_n == 1 and tp_n == 1

        tb = conn.execute("SELECT * FROM team_batting_stats WHERE team_id=1 AND year=2025").fetchone()
        assert tb["name"] == "Mets"
        assert tb["pa"] == 200 and tb["ab"] == 180 and tb["h"] == 50
        assert tb["hr"] == 8 and tb["r"] == 25 and tb["bb"] == 18 and tb["k"] == 50
        assert tb["avg"] == pytest.approx(50 / 180, abs=1e-4)
        assert tb["k_pct"] == pytest.approx(25.0, abs=1e-2)
        assert tb["bb_pct"] == pytest.approx(9.0, abs=1e-2)
        assert 0.250 < tb["woba"] < 0.450

        tp = conn.execute("SELECT * FROM team_pitching_stats WHERE team_id=1 AND year=2025").fetchone()
        assert tp["name"] == "Mets"
        assert tp["ip"] == pytest.approx(90.0)
        assert tp["era"] == pytest.approx(3.60, abs=1e-3)
        assert tp["fip"] == pytest.approx(3.60, abs=1e-3)  # single-team league => FIP equals ERA
        assert tp["g"] == 15

        # Authoritative 2026 row untouched
        tb26 = conn.execute("SELECT name, pa, woba FROM team_batting_stats WHERE team_id=1 AND year=2026").fetchone()
        assert tb26["name"] == "Authoritative Mets" and tb26["pa"] == 6000 and tb26["woba"] == pytest.approx(0.3333)
    finally:
        conn.close()


def test_first_refresh_never_calls_team_stats_api_for_15_historical_years(tmp_path, monkeypatch):
    """Initial deep-league refresh calls /teambatstats and /teampitchstats ONLY for
    current and prior year — never for the 15 historical backfill years (#44).
    """
    (tmp_path / "config").mkdir(parents=True)
    (tmp_path / "config" / "league_settings.json").write_text(json.dumps({
        "league": "Deep", "statsplus_slug": "deep", "ratings_scale": "20-80",
        "minimum_salary": 720000, "default_team_id": 1,
    }))
    (tmp_path / "config" / "state.json").write_text(json.dumps({"game_date": "2033-05-01", "year": 2033, "my_team_id": 1}))
    db.init_schema(tmp_path)

    team_bat_years: list[int] = []
    team_pit_years: list[int] = []

    monkeypatch.setattr(refresh, "get_league_dir", lambda: tmp_path)
    monkeypatch.setattr(refresh.client, "get_date", lambda: "2033-07-01")
    monkeypatch.setattr(refresh.client, "start_ratings_export", lambda: "https://poll/1")
    monkeypatch.setattr(refresh.client, "get_ratings", lambda **kw: [
        {"ID": 100, "Ovr": 55, "Pot": 60, "Cntct": 55, "Gap": 50, "Pow": 55, "Eye": 50, "Ks": 50}
    ])
    monkeypatch.setattr(refresh.client, "get_teams", lambda: [
        {"ID": 1, "Name": "NY", "Nickname": "Mets", "Level": "1", "Parent Team ID": 0, "League": "NL"},
        {"ID": 99, "Name": "Tokyo", "Nickname": "Giants", "Level": "1", "Parent Team ID": 0, "League": "NPB"},
    ])
    monkeypatch.setattr(refresh.client, "get_players", lambda **kw: [
        {"ID": 100, "First Name": "Joe", "Last Name": "Hit", "Age": 26, "Team ID": 1, "Parent Team ID": 1, "Organization ID": 1, "League ID": 100, "Level": "1", "Pos": 6, "Role": 0},
        # Co-resident non-primary top-level league (e.g. NPB league 228) — MUST NOT pollute team_*_stats
        {"ID": 200, "First Name": "Ken", "Last Name": "Foreign", "Age": 27, "Team ID": 99, "Parent Team ID": 99, "Organization ID": 99, "League ID": 228, "Level": "1", "Pos": 7, "Role": 0},
    ])
    monkeypatch.setattr(refresh.client, "get_contracts", lambda: [])
    monkeypatch.setattr(refresh.client, "get_contract_extensions", lambda: [])
    monkeypatch.setattr(
        refresh.client, "get_player_batting_stats",
        lambda year=None, split=1, lid=None, level=None: (
            [
                row
                for y in (year if isinstance(year, list) else [year])
                for row in (
                    {"player_id": 100, "year": y, "team_id": 1, "split_id": split, "pa": 500, "ab": 450, "h": 130, "d": 25, "t": 2, "hr": 20, "r": 70, "rbi": 70, "bb": 40, "ibb": 2, "hp": 5, "sf": 5, "k": 100, "sb": 5, "war": 3.0},
                    {"player_id": 200, "year": y, "team_id": 99, "split_id": split, "pa": 500, "ab": 450, "h": 140, "d": 20, "t": 1, "hr": 25, "r": 80, "rbi": 80, "bb": 40, "ibb": 1, "hp": 4, "sf": 4, "k": 90, "sb": 3, "war": 3.5},
                )
            ]
            if lid is None else []
        ),
    )
    monkeypatch.setattr(
        refresh.client, "get_player_pitching_stats",
        lambda year=None, split=1, lid=None, level=None: (
            [
                row
                for y in (year if isinstance(year, list) else [year])
                for row in (
                    {"player_id": 100, "year": y, "team_id": 1, "split_id": split, "ip": 100.0, "outs": 300, "k": 100, "bb": 30, "hp": 2, "ha": 90, "r": 45, "er": 40, "hra": 10, "gs": 16, "bf": 420, "ab": 388, "sf": 0, "war": 2.0},
                    {"player_id": 200, "year": y, "team_id": 99, "split_id": split, "ip": 100.0, "outs": 300, "k": 110, "bb": 25, "hp": 1, "ha": 85, "r": 35, "er": 32, "hra": 8, "gs": 16, "bf": 410, "ab": 384, "sf": 0, "war": 2.5},
                )
            ]
            if lid is None else []
        ),
    )
    monkeypatch.setattr(refresh.client, "get_player_fielding_stats", lambda **kw: [])
    monkeypatch.setattr(refresh.client, "get_game_history", lambda **kw: [])
    monkeypatch.setattr(refresh.client, "get_lgdata", lambda: {
        "leagues": [
            {"league_id": 100, "name": "MLB", "level": 1, "primary_league": True},
            {"league_id": 228, "name": "NPB", "level": 1, "primary_league": False},
        ],
        "teams": [{"team_id": 1, "league_id": 100}, {"team_id": 99, "league_id": 228}],
        "standings": [],
    })
    monkeypatch.setattr(refresh.client, "get_tradeblock", lambda: {"player_ids": []})
    monkeypatch.setattr(refresh.client, "get_team_batting_stats", lambda year=None, split=1: (
        team_bat_years.append(year) or [{"tid": 1, "name": "Mets", "pa": 6000, "ab": 5400, "h": 1400, "r": 750, "hr": 200, "bb": 500, "k": 1200, "sb": 80, "avg": 0.259, "obp": 0.325, "slg": 0.430, "ops": 0.755, "iso": 0.171, "k_pct": 20.0, "bb_pct": 8.3, "babip": 0.295, "woba": 0.320}]
    ))
    monkeypatch.setattr(refresh.client, "get_team_pitching_stats", lambda year=None, split=1: (
        team_pit_years.append(year) or [{"tid": 1, "name": "Mets", "ip": 1440.0, "outs": 4320, "era": 4.00, "k": 1300, "bb": 450, "ha": 1350, "r": 700, "er": 640, "hra": 170, "g": 162, "k_pct": 21.5, "bb_pct": 7.5, "fip": 4.00, "babip": 0.295, "avg": 0.250, "obp": 0.315}]
    ))
    monkeypatch.setattr(refresh, "_refresh_stat_percentiles", lambda y: None)
    monkeypatch.setattr(refresh, "_refresh_league_averages", lambda y: None)
    monkeypatch.setattr(refresh, "_refresh_dollar_per_war", lambda *a, **kw: None)
    monkeypatch.setattr(refresh, "_detect_league_structure", lambda c, y: None)
    monkeypatch.setattr(refresh, "_detect_minimum_salary", lambda: None)
    monkeypatch.setattr("time.sleep", lambda _s: None)

    refresh.refresh_league(2033)

    # Zero historical years (2018..2031) hit the render-paced /team*stats endpoints,
    # while current (2033) and prior (2032) years still fetch authoritative API rows.
    assert set(team_bat_years) == {2032, 2033}
    assert set(team_pit_years) == {2032, 2033}

    # Historical team_batting_stats & team_pitching_stats WERE populated via derivation
    # AND foreign top-level league team 99 (NPB) was excluded (scoped after /lgdata).
    conn = db.get_connection(tmp_path)
    try:
        hist_bat_yrs = {r[0] for r in conn.execute("SELECT DISTINCT year FROM team_batting_stats").fetchall()}
        hist_pit_yrs = {r[0] for r in conn.execute("SELECT DISTINCT year FROM team_pitching_stats").fetchall()}
        bat_tids = {r[0] for r in conn.execute("SELECT DISTINCT team_id FROM team_batting_stats").fetchall()}
        pit_tids = {r[0] for r in conn.execute("SELECT DISTINCT team_id FROM team_pitching_stats").fetchall()}
    finally:
        conn.close()
    assert 2018 in hist_bat_yrs and 2031 in hist_bat_yrs and 2032 in hist_bat_yrs and 2033 in hist_bat_yrs
    assert 2018 in hist_pit_yrs and 2031 in hist_pit_yrs and 2032 in hist_pit_yrs and 2033 in hist_pit_yrs
    assert bat_tids == {1} and pit_tids == {1}


def test_derive_team_stats_edge_cases_team_zero_outs_fallback_and_zero_denominators(tmp_path):
    """team_id=0 traded-player aggregate rows are excluded, outs=0 falls back to ip, and
    zero denominators produce NULL rather than ZeroDivisionError."""
    db.init_schema(tmp_path)
    conn = db.get_connection(tmp_path)
    try:
        conn.execute("INSERT INTO teams (team_id, name, level) VALUES (1, 'Mets', '1'), (2, 'Zeros', '1')")
        conn.execute(
            "INSERT INTO players (player_id, name, level, player_league_id) "
            "VALUES (10, 'Traded', '1', 100), (11, 'ZeroBat', '1', 100), (20, 'IpOnly', '1', 100), (21, 'ZeroPit', '1', 100)"
        )
        # team_id=0 combined row MUST be ignored
        conn.execute(
            "INSERT INTO batting_stats (player_id, year, team_id, split_id, league_id, pa, ab, h) "
            "VALUES (10, 2024, 0, 1, NULL, 400, 350, 100)"
        )
        # Zero-denominator batting row (pa=0, ab=0, babip_den=0)
        conn.execute(
            "INSERT INTO batting_stats (player_id, year, team_id, split_id, league_id, pa, ab, h, k, hr, sf) "
            "VALUES (11, 2024, 2, 1, NULL, 0, 0, 0, 0, 0, 0)"
        )
        # Pitcher with outs=0 -> falls back to ip=12.0; plus zero-denom pitcher (outs=0, ip=0, bf=0, ab=0)
        conn.execute(
            "INSERT INTO pitching_stats (player_id, year, team_id, split_id, league_id, ip, outs, k, bb, hp, ha, r, er, hra, gs, bf, ab, sf) "
            "VALUES (20, 2024, 1, 1, NULL, 12.0, 0, 12, 3, 0, 10, 4, 4, 1, 2, 48, 45, 0)"
        )
        conn.execute(
            "INSERT INTO pitching_stats (player_id, year, team_id, split_id, league_id, ip, outs, k, bb, hp, ha, r, er, hra, gs, bf, ab, sf) "
            "VALUES (21, 2024, 2, 1, NULL, 0.0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0)"
        )
        conn.commit()

        tb_n, tp_n = refresh._derive_team_stats_from_players(conn, [2024])
        conn.commit()
        assert tb_n == 1 and tp_n == 2

        assert conn.execute("SELECT COUNT(*) FROM team_batting_stats WHERE team_id = 0").fetchone()[0] == 0
        zb = conn.execute("SELECT avg, obp, slg, ops, iso, k_pct, bb_pct, babip, woba FROM team_batting_stats WHERE team_id = 2").fetchone()
        assert all(v is None for v in zb)

        p1 = conn.execute("SELECT ip, era FROM team_pitching_stats WHERE team_id = 1").fetchone()
        assert p1["ip"] == pytest.approx(12.0) and p1["era"] == pytest.approx(3.0, abs=1e-3)

        zp = conn.execute("SELECT era, k_pct, bb_pct, fip, babip, avg, obp FROM team_pitching_stats WHERE team_id = 2").fetchone()
        assert all(v is None for v in zp)
    finally:
        conn.close()


def test_team_gap_years_self_heals_locally_without_api_calls(tmp_path, monkeypatch):
    """When historical player stats already exist (hist_years empty) but a historical year is
    missing from team_batting_stats/team_pitching_stats, refresh derives it locally with zero
    historical /team*stats calls and leaves authoritative years untouched."""
    (tmp_path / "config").mkdir(parents=True)
    (tmp_path / "config" / "league_settings.json").write_text(json.dumps({
        "league": "Deep", "statsplus_slug": "deep", "ratings_scale": "20-80",
        "minimum_salary": 720000, "default_team_id": 1,
    }))
    (tmp_path / "config" / "state.json").write_text(json.dumps({"game_date": "2033-05-01", "year": 2033, "my_team_id": 1}))
    db.init_schema(tmp_path)

    # Pre-seed ALL 14 historical years (2018..2031) in batting_stats + pitching_stats so hist_years == []
    # Leave 2025 missing from team_batting_stats & team_pitching_stats, and seed authoritative 2026
    conn = db.get_connection(tmp_path)
    try:
        conn.execute("INSERT INTO teams (team_id, name, level) VALUES (1, 'Mets', '1')")
        conn.execute("INSERT INTO players (player_id, name, level, player_league_id) VALUES (100, 'Joe Hit', '1', 100)")
        for y in range(2018, 2032):
            conn.execute(
                "INSERT INTO batting_stats (player_id, year, team_id, split_id, league_id, pa, ab, h, hr, r, bb, k) "
                "VALUES (100, ?, 1, 1, NULL, 500, 450, 130, 20, 70, 40, 100)",
                (y,),
            )
            conn.execute(
                "INSERT INTO batting_stats (player_id, year, team_id, split_id, league_id, pa, ab, h) "
                "VALUES (100, ?, 1, 2, NULL, 100, 90, 25)",
                (y,),
            )
            conn.execute(
                "INSERT INTO pitching_stats (player_id, year, team_id, split_id, league_id, ip, outs, k, bb, hp, ha, r, er, hra, gs, bf, ab, sf) "
                "VALUES (100, ?, 1, 1, NULL, 90.0, 270, 90, 27, 3, 80, 40, 36, 9, 15, 360, 330, 0)",
                (y,),
            )
            conn.execute(
                "INSERT INTO fielding_stats (player_id, year, team_id, position, league_id, g) "
                "VALUES (100, ?, 1, 6, NULL, 100)",
                (y,),
            )
            if y != 2025:
                conn.execute(
                    "INSERT INTO team_batting_stats (team_id, year, split_id, name, pa, ab, h, r, woba) "
                    "VALUES (1, ?, 1, ?, 6000, 5400, 1500, 800, 0.3333)",
                    (y, "Auth 2026" if y == 2026 else "Mets"),
                )
                conn.execute(
                    "INSERT INTO team_pitching_stats (team_id, year, split_id, name, ip, era) "
                    "VALUES (1, ?, 1, 'Mets', 1440.0, 4.00)",
                    (y,),
                )
        conn.commit()
    finally:
        conn.close()

    team_bat_years: list[int] = []
    team_pit_years: list[int] = []
    monkeypatch.setattr(refresh, "get_league_dir", lambda: tmp_path)
    monkeypatch.setattr(refresh.client, "get_date", lambda: "2033-07-01")
    monkeypatch.setattr(refresh.client, "start_ratings_export", lambda: "https://poll/1")
    monkeypatch.setattr(refresh.client, "get_ratings", lambda **kw: [
        {"ID": 100, "Ovr": 55, "Pot": 60, "Cntct": 55, "Gap": 50, "Pow": 55, "Eye": 50, "Ks": 50}
    ])
    monkeypatch.setattr(refresh.client, "get_teams", lambda: [{"ID": 1, "Name": "NY", "Nickname": "Mets", "Level": "1", "Parent Team ID": 0, "League": "NL"}])
    monkeypatch.setattr(refresh.client, "get_players", lambda **kw: [
        {"ID": 100, "First Name": "Joe", "Last Name": "Hit", "Age": 26, "Team ID": 1, "Parent Team ID": 1, "Organization ID": 1, "League ID": 100, "Level": "1", "Pos": 6, "Role": 0}
    ])
    monkeypatch.setattr(refresh.client, "get_contracts", lambda: [])
    monkeypatch.setattr(refresh.client, "get_contract_extensions", lambda: [])
    monkeypatch.setattr(refresh.client, "get_player_batting_stats", lambda **kw: [])
    monkeypatch.setattr(refresh.client, "get_player_pitching_stats", lambda **kw: [])
    monkeypatch.setattr(refresh.client, "get_player_fielding_stats", lambda **kw: [])
    monkeypatch.setattr(refresh.client, "get_game_history", lambda **kw: [])
    monkeypatch.setattr(refresh.client, "get_lgdata", lambda: {
        "leagues": [{"league_id": 100, "name": "MLB", "level": 1, "primary_league": True}],
        "teams": [{"team_id": 1, "league_id": 100}],
        "standings": [],
    })
    monkeypatch.setattr(refresh.client, "get_tradeblock", lambda: {"player_ids": []})
    monkeypatch.setattr(refresh.client, "get_team_batting_stats", lambda year=None, split=1: (
        team_bat_years.append(year) or [{"tid": 1, "name": "Mets", "pa": 6000, "ab": 5400, "h": 1400, "r": 750, "hr": 200, "bb": 500, "k": 1200, "sb": 80, "avg": 0.259, "obp": 0.325, "slg": 0.430, "ops": 0.755, "iso": 0.171, "k_pct": 20.0, "bb_pct": 8.3, "babip": 0.295, "woba": 0.320}]
    ))
    monkeypatch.setattr(refresh.client, "get_team_pitching_stats", lambda year=None, split=1: (
        team_pit_years.append(year) or [{"tid": 1, "name": "Mets", "ip": 1440.0, "outs": 4320, "era": 4.00, "k": 1300, "bb": 450, "ha": 1350, "r": 700, "er": 640, "hra": 170, "g": 162, "k_pct": 21.5, "bb_pct": 7.5, "fip": 4.00, "babip": 0.295, "avg": 0.250, "obp": 0.315}]
    ))
    monkeypatch.setattr(refresh, "_refresh_stat_percentiles", lambda y: None)
    monkeypatch.setattr(refresh, "_refresh_league_averages", lambda y: None)
    monkeypatch.setattr(refresh, "_refresh_dollar_per_war", lambda *a, **kw: None)
    monkeypatch.setattr(refresh, "_detect_league_structure", lambda c, y: None)
    monkeypatch.setattr(refresh, "_detect_minimum_salary", lambda: None)
    monkeypatch.setattr("time.sleep", lambda _s: None)

    refresh.refresh_league(2033)

    assert set(team_bat_years) == {2032, 2033}
    assert set(team_pit_years) == {2032, 2033}

    conn = db.get_connection(tmp_path)
    try:
        r25_bat = conn.execute("SELECT pa, r FROM team_batting_stats WHERE team_id=1 AND year=2025").fetchone()
        r25_pit = conn.execute("SELECT ip, era FROM team_pitching_stats WHERE team_id=1 AND year=2025").fetchone()
        r26_bat = conn.execute("SELECT name, pa FROM team_batting_stats WHERE team_id=1 AND year=2026").fetchone()
    finally:
        conn.close()
    assert r25_bat is not None and r25_bat["pa"] == 500 and r25_bat["r"] == 70
    assert r25_pit is not None and r25_pit["ip"] == pytest.approx(90.0) and r25_pit["era"] == pytest.approx(3.60, abs=1e-3)
    assert r26_bat["name"] == "Auth 2026" and r26_bat["pa"] == 6000
