"""Uploaded scouting paths share draft rules without borrowing database ratings."""
import json

import pytest

from custom_upload import _defensive_paths_from_export, annotate_upload_draft_ranks, evaluate_row
from statsplusplus.evaluation.defensive_paths import defensive_training_path
from statsplusplus.utils.names import display_player_name


@pytest.fixture
def league(tmp_path):
    ld = tmp_path / 'ppl'
    (ld / 'config').mkdir(parents=True)
    (ld / 'config' / 'league_settings.json').write_text(json.dumps({'ratings_scale': '20-80'}))
    return ld


def test_range_finds_pitcher_conversion_without_reported_cf_grade():
    paths = _defensive_paths_from_export(
        {'OF RNG': '75', 'OF ERR': '60', 'OF ARM': '65', 'T': 'Right'},
        '20-80', 17, True, 30,
    )
    expected = defensive_training_path(
        'CF', age=17, current=None, potential=None, range_rating=75,
        error=60, arm=65, throws='R', is_pitcher=True, bat_potential=30,
    )
    assert paths['CF'] == expected
    assert paths['CF']['primary'] and paths['CF']['conversion']
    assert paths['CF']['trained'] is None and paths['CF']['needs_experience']
    assert any('batting potential 30' in flag for flag in paths['CF']['flags'])


def test_catcher_and_shortstop_share_hand_and_tool_requirements():
    row = {'C ABI': '60', 'C FRM': '65', 'C ARM': '60', 'C Pot': '65',
           'IF RNG': '70', 'IF ERR': '60', 'IF ARM': '60', 'TDP': '60', 'SS Pot': '65'}
    right = _defensive_paths_from_export({**row, 'T': 'Right'}, '20-80', 18, False, 60)
    assert right['C']['primary'] and right['SS']['primary']
    assert not right['C']['ready_now'] and not right['SS']['ready_now']
    left = _defensive_paths_from_export({**row, 'T': 'Left'}, '20-80', 18, False, 60)
    assert 'C' not in left and 'SS' not in left
    missing = _defensive_paths_from_export({'T': 'Right', 'C ARM': '80'}, '20-80', 17, False, 60)
    assert 'C' not in missing


def test_export_path_tools_are_normalized_once():
    p = _defensive_paths_from_export(
        {'OF RNG': '75', 'OF ERR': '75', 'OF ARM': '75', 'CF Pot': '75', 'T': 'R'},
        '1-100', 18, False, 60,
    )['CF']
    assert p['range'] == p['error'] == p['arm'] == p['trained'] == 65


def test_upload_tags_use_early_window_but_keep_ready_older_defenders(league):
    base = {'ID': '1', 'Name': 'Upload Test', 'POS': 'CF', 'Age': '23', 'T': 'Right',
            'CON': '50', 'GAP': '50', 'POW': '50', 'EYE': '50',
            'OF RNG': '70', 'OF ERR': '60', 'OF ARM': '60', 'CF Pot': '70'}
    assert evaluate_row(base, league)['defensive_path_tags'] == ['CF']
    assert evaluate_row({**base, 'Age': '24'}, league)['defensive_path_tags'] == []
    assert evaluate_row({**base, 'Age': '28', 'CF': '70'}, league)['defensive_path_tags'] == ['CF']


def test_paths_do_not_change_scouting_scores_or_values(league, monkeypatch):
    row = {'ID': '1', 'Name': 'Upload Test', 'POS': 'LF', 'Age': '18', 'T': 'Right',
           'CON': '50', 'GAP': '50', 'POW': '50', 'EYE': '50', 'OF RNG': '70',
           'OF ERR': '60', 'OF ARM': '60', 'CF Pot': '65'}
    tagged = evaluate_row(row, league)
    monkeypatch.setattr('custom_upload._defensive_paths_from_export', lambda *a: {})
    plain = evaluate_row(row, league)
    assert tagged['defensive_path_tags'] == ['CF'] and plain['defensive_path_tags'] == []
    for key in ('bucket', 'composite_score', 'true_ceiling', 'fv', 'risk', 'surplus'):
        assert tagged[key] == plain[key]


def test_other_leagues_do_not_get_ppl_defensive_targets(tmp_path):
    row = {'ID': '1', 'Name': 'Upload Test', 'POS': 'CF', 'Age': '18', 'T': 'Right', 'OF RNG': '95'}
    assert evaluate_row(row, tmp_path / 'other')['defensive_paths'] == {}


@pytest.mark.parametrize('raw,expected', [
    ('JEREMY LITTLE', 'Jeremy Little'), ('MATT MCKENZIE', 'Matt McKenzie'),
    ('J.J. HERRON', 'J.J. Herron'), ("DAN O'NEILL", "Dan O'Neill"),
    ('VITO VAN DEN HOOGEN', 'Vito van den Hoogen'), ('JOSÉ MARTÍNEZ', 'José Martínez'),
    ('RICHARD SMITH III', 'Richard Smith III'), ('Ken MacKenzie', 'Ken MacKenzie'),
    ('Eric de la Cruz', 'Eric de la Cruz'), ('', ''),
])
def test_uppercase_shortlist_names_are_presentational(raw, expected):
    assert display_player_name(raw) == expected


def test_uploaded_name_is_normalized_without_changing_identity(league):
    p = evaluate_row({'ID': '123', 'Name': 'ADAM REED', 'RL': 'SP', 'Age': '17'}, league)
    assert p['name'] == 'Adam Reed' and p['pid'] == '123'


def test_draft_view_ranks_full_pool_and_keeps_existing_scores(league):
    (league / 'config' / 'osa_top200.json').write_text(json.dumps({'ranks_by_player_id': {'17': 42}}))
    rows = [{'pid': str(i), 'fv': 55, 'surplus': 100 - i, 'draft': {}} for i in range(1, 18)]
    before = [{k:v for k,v in p.items() if k != 'draft'} for p in rows]
    annotate_upload_draft_ranks(rows, 16, league)
    assert rows[15]['draft']['model_round'] == 1
    assert rows[16]['draft'] == {'rank': 17, 'model_round': 2, 'osa_rank': 42}
    # Removing selected players later never changes their original pool rank.
    filtered = rows[16:]
    assert filtered[0]['draft']['rank'] == 17
    assert before == [{k:v for k,v in p.items() if k != 'draft'} for p in rows]


def test_osa_legacy_names_match_only_unique_players_and_ids_take_precedence(league):
    (league / 'config' / 'osa_top200.json').write_text(json.dumps({
        'ranks': ['ADAM REED', 'Mike Scott'], 'ranks_by_player_id': {'4': 350}}))
    rows = [{'pid': str(i), 'name': name, 'draft': {}}
            for i, name in enumerate(['Adam Reed', 'Mike Scott', 'Mike Scott', 'Mike Scott'], 1)]
    annotate_upload_draft_ranks(rows, 16, league)
    assert [p['draft']['osa_rank'] for p in rows] == [1, None, None, 350]


@pytest.mark.parametrize('demand', ['Impossible', 'Impos.', ' IMPOSSIBLE '])
def test_impossible_signing_is_independent_of_positive_personality(league, demand):
    row = {'ID': '1', 'Name': 'Test', 'POS': 'LF', 'Age': '18',
           'WE': 'H', 'INT': 'H', 'AD': 'H', 'FIN': 'N'}
    ordinary = evaluate_row(row, league)
    impossible = evaluate_row({**row, 'DEM': demand}, league)
    assert impossible['unsignable'] and not ordinary['unsignable']
    assert not impossible['personality_filter_concern']
    assert impossible['personality_class'] == 'pos'
    for field in ('composite_score', 'true_ceiling', 'fv', 'surplus'):
        assert impossible[field] == ordinary[field]


def test_osa_rank_refresh_resolves_legacy_pitchers_by_id(league, monkeypatch):
    import sqlite3
    from types import SimpleNamespace
    from flask import Flask
    import api_routes
    import web_league_context

    (league / 'config' / 'osa_top200.json').write_text(json.dumps({
        'ranks': [None] * 7 + ['Adam Reed'] + [None] * 43 + ['Tristan Cohen']}))
    conn = sqlite3.connect(':memory:')
    conn.execute('CREATE TABLE players (player_id INTEGER, name TEXT)')
    conn.executemany('INSERT INTO players VALUES (?,?)', [(31247, 'ADAM REED'), (32124, 'Tristan Cohen')])
    monkeypatch.setattr(api_routes, '_get_cfg', lambda: SimpleNamespace(league_dir=league))
    monkeypatch.setattr(web_league_context, 'get_db', lambda: conn)
    app = Flask(__name__)
    app.register_blueprint(api_routes.api_bp)
    with app.test_client() as client:
        data = client.post('/api/draft-osa-ranks', json={'player_ids': ['31247', 32124]}).get_json()
        assert data['ranks'] == {'31247': 8, '32124': 52}
        assert client.post('/api/draft-osa-ranks', json={'player_ids': ['bad']}).status_code == 400
    conn.close()


def test_live_draft_picks_use_league_abbreviations_and_actual_pick_numbers(league, monkeypatch):
    from types import SimpleNamespace
    from flask import Flask
    import api_routes
    from statsplusplus.client import statsplus

    cfg = SimpleNamespace(league_dir=league, settings={}, team_abbr_map={2: 'KCI', 6: 'PHA'})
    monkeypatch.setattr(api_routes, '_get_cfg', lambda: cfg)
    monkeypatch.setattr(api_routes, 'get_statsplus_cookie', lambda *_: '')
    monkeypatch.setattr(api_routes, 'get_statsplus_token', lambda *_: '')
    monkeypatch.setattr(statsplus, 'get_draft', lambda: [
        {'ID': 31247, 'Player Name': 'Adam Reed', 'Team': 'Philadelphia Athletics',
         'Team ID': '6', 'Position': 'SP', 'Age': 17, 'Round': 1,
         'Pick In Round': 16, 'Overall': 16, 'College': 0},
        {'ID': 30390, 'Player Name': "Adam Dell'Orto", 'Team': 'Kansas City Indians',
         'Team ID': 2, 'Position': 'SP', 'Age': 18, 'Round': 2,
         'Pick In Round': 1, 'Overall': 18, 'College': 0, 'Supp': True},
    ])
    app = Flask(__name__)
    app.register_blueprint(api_routes.api_bp)
    with app.test_client() as client:
        picks = client.get('/api/draft-picks').get_json()['picks']
    assert [p['team_abbr'] for p in picks] == ['PHA', 'KCI']
    # Preserve API numbering (including supplemental picks), never derive it from a 16-team round.
    assert [(p['round'], p['pick'], p['overall']) for p in picks] == [(1, 16, 16), (2, 1, 18)]
