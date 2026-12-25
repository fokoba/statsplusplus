"""Alerts helpers."""
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from statsplusplus.data.db import get_connection, init_schema

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "web"))

import alerts_queries as aq


def test_state_roundtrip(tmp_path):
    (tmp_path / "config").mkdir()
    assert aq._load_state(tmp_path) == {"seen": []}
    aq._save_state(tmp_path, {"seen": [1, 2]})
    assert aq._load_state(tmp_path)["seen"] == [1, 2]


def test_tool_lists_cover_hitters_and_pitchers():
    assert {c for c, *_ in aq.HIT_TOOLS} >= {"cntct", "pow", "eye"}
    assert {c for c, *_ in aq.PIT_TOOLS} >= {"stf", "mov", "ctrl"}


@pytest.fixture
def ratings_league(tmp_path, monkeypatch):
    init_schema(tmp_path)
    conn = get_connection(tmp_path)
    cfg = SimpleNamespace(mlb_team_ids={10, 20},
                          team_names_map={10: 'Alpha', 20: 'Beta', 21: 'Affiliate'},
                          team_abbr_map={10: 'ALP', 20: 'BET'})
    monkeypatch.setattr(aq, 'get_cfg', lambda: cfg)
    # First two belong to the selected club; the third has only an organization
    # ID. Its stale parent must not place it in the other organization's list.
    for pid, team, parent, org, level, contact in [
        (1, 10, 0, 10, '1', 60),
        (2, 21, 20, 20, '2', 40),
        (3, 22, 10, 20, '8', 65),
        (4, 20, 0, 20, '1', 55),
    ]:
        conn.execute('''INSERT INTO players
            (player_id,name,age,team_id,parent_team_id,organization_id,level,role)
            VALUES (?,?,?,?,?,?,?,0)''',
                     (pid, f'Player {pid}', 21, team, parent, org, level))
        conn.execute('INSERT INTO ratings(player_id,snapshot_date,cntct) VALUES (?,?,?)',
                     (pid, '2030-06-01', contact))
        conn.execute('INSERT INTO ratings_history(player_id,snapshot_date,cntct) VALUES (?,?,?)',
                     (pid, '2030-05-01', 50))
    conn.commit()
    yield conn
    conn.close()


def test_team_choices_only_include_active_league_pro_clubs(ratings_league):
    assert aq.ratings_scope_teams() == [
        dict(id=10, name='Alpha', abbr='ALP'),
        dict(id=20, name='Beta', abbr='BET'),
    ]


def test_team_scope_includes_affiliates_and_uses_current_organization(ratings_league):
    result = aq.ratings_changes(ratings_league, 10, scope='team:20')
    assert {p['pid'] for p in result['rows']} == {2, 3, 4}
    assert {p['team'] for p in result['rows']} == {'BET'}
    assert (result['risers'], result['fallers']) == (2, 1)
    assert result['baseline'] == '2030-05-01'
    own = aq.ratings_changes(ratings_league, 10)
    assert [p['pid'] for p in own['rows']] == [1]


@pytest.mark.parametrize('scope', ['bad', 'team:999', 'team:21', 'team:x',
                                 'team:20 OR 1=1', None])
def test_invalid_scope_falls_back_safely(ratings_league, scope):
    assert aq.normalize_ratings_scope(scope) == 'org'
    assert [p['pid'] for p in aq.ratings_changes(ratings_league, 10, scope=scope)['rows']] == [1]


def test_existing_scopes_and_threshold_are_preserved(ratings_league):
    assert {p['pid'] for p in aq.ratings_changes(ratings_league, 10, scope='mlb')['rows']} == {1, 4}
    assert {p['pid'] for p in aq.ratings_changes(ratings_league, 10, scope='league')['rows']} == {1, 2, 3, 4}
    result = aq.ratings_changes(ratings_league, 10, scope='team:20', min_change=15)
    assert [p['pid'] for p in result['rows']] == [3]


def test_no_history_has_zero_counts(ratings_league):
    ratings_league.execute('DELETE FROM ratings_history')
    result = aq.ratings_changes(ratings_league, 10, scope='team:20')
    assert result['rows'] == []
    assert (result['risers'], result['fallers']) == (0, 0)
