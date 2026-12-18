"""Pitcher pace follows elapsed team games, including historical workloads."""
import json
import sqlite3

import pytest

import war_pace
from statsplusplus.evaluation.war import injury_adjusted_pace, war_pace as calculate_pace


@pytest.fixture
def season(tmp_path):
    config = tmp_path / "config"
    config.mkdir()
    (config / "league_settings.json").write_text(json.dumps({"games_per_season": 154}))
    c = sqlite3.connect(":memory:")
    c.row_factory = sqlite3.Row
    c.executescript("""
        CREATE TABLE players (player_id INT PRIMARY KEY, team_id INT, parent_team_id INT,
                              pos INT, role INT, injury_is_injured INT, injury_left INT);
        CREATE TABLE mlb_pitching_stats (player_id INT, year INT, team_id INT,
                                        split_id INT, ip REAL, war REAL);
        CREATE TABLE mlb_batting_stats (player_id INT, year INT, team_id INT,
                                       split_id INT, g INT, war REAL);
        CREATE TABLE games (date TEXT, home_team INT, away_team INT, played INT, game_type INT);
        CREATE TABLE standings (team_id INT, w INT, l INT, t INT);
        INSERT INTO players VALUES (1, 6, 0, 1, 11, 0, 0);
        INSERT INTO mlb_pitching_stats VALUES (1, 1956, 6, 1, 167.6666667, 4.0859);
        INSERT INTO standings VALUES (6, 42, 28, 0);
    """)
    c.executemany("INSERT INTO games VALUES ('1956-06-24', 6, 1, 1, 0)", [()] * 70)
    c.executemany("INSERT INTO games VALUES (?,6,1,?,?)", [
        ("1956-03-24", 1, 1), ("1956-10-01", 1, 3), ("1956-06-25", 0, 0)])
    yield tmp_path, c
    c.close()


def test_starter_uses_actual_schedule_and_usage(season):
    league, c = season
    single = war_pace.get_war_pace(1, league, c)
    bulk = war_pace.get_all_war_paces(league, c)[1]
    assert single["pace_war"] == bulk["pace_war"] == 8.99
    assert single["team_games_played"] == bulk["team_games_played"] == 70
    assert single["is_historic"] and bulk["is_historic"]
    c.execute("INSERT INTO mlb_pitching_stats VALUES (1,1956,13,1,100,8)")
    assert war_pace.get_war_pace(1, league, c)["pace_war"] == 8.99


def test_usage_not_role_label_determines_pitcher_pace(season):
    league, c = season
    c.execute("UPDATE players SET role=12")
    assert war_pace.get_war_pace(1, league, c)["pace_war"] == 8.99
    assert war_pace.get_all_war_paces(league, c)[1]["pace_war"] == 8.99


def test_pitcher_batting_cannot_supply_pace_below_pitching_threshold(season):
    league, c = season
    c.execute("UPDATE mlb_pitching_stats SET ip=22, war=.6168")
    c.execute("INSERT INTO mlb_batting_stats VALUES (1,1956,6,1,22,.0472)")
    assert war_pace.get_war_pace(1, league, c) is None
    assert 1 not in war_pace.get_all_war_paces(league, c)


def test_injury_preserves_usage_and_banked_war(season):
    league, c = season
    c.execute("UPDATE players SET injury_is_injured=1, injury_left=20")
    expected = round(4.0859 + 4.0859 / 70 * (154 - 70 - 20), 2)
    assert war_pace.get_war_pace(1, league, c)["pace_war"] == expected
    assert war_pace.get_all_war_paces(league, c)[1]["pace_war"] == expected
    c.execute("UPDATE players SET injury_left=1000")
    assert war_pace.get_war_pace(1, league, c)["pace_war"] == 4.09
    assert war_pace.get_all_war_paces(league, c)[1]["pace_war"] == 4.09


def test_completed_season_is_final_not_extrapolated(season):
    league, c = season
    c.executemany("INSERT INTO games VALUES ('1956-09-30',6,1,1,0)", [()] * 84)
    assert war_pace.get_war_pace(1, league, c)["pace_war"] == 4.09
    assert war_pace.get_all_war_paces(league, c)[1]["pace_war"] == 4.09


def test_pitcher_pure_schedule_calculations():
    assert calculate_pace(2, 100, "SP", 154, team_games_played=77) == 4
    assert calculate_pace(2, 35, "RP", 154, team_games_played=77) == 4
    assert calculate_pace(2, 100, "SP", 154, team_games_played=155) == 2
    assert injury_adjusted_pace(2, 100, "SP", 154, 20, team_games_played=77) == 2.52
    assert injury_adjusted_pace(2, 100, "SP", 154, 0, team_games_played=77) == 2
