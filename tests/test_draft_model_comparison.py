"""Independent draft rounds, signed differences and freshness safeguards."""
import json
import sqlite3
from types import SimpleNamespace
import pytest
import draft_model_comparison as comparison


def test_round_boundaries_and_difference_direction():
    rows=[{'pid':1,'rank':1},{'pid':2,'rank':16},{'pid':3,'rank':17},{'pid':4,'rank':49}]
    comparison.annotate_rounds(rows,16,{'players':{'1':{'rank':33,'round':3},'2':{'rank':1,'round':1},'3':{'rank':1,'round':1}}})
    assert [(r['model_round'],r['round_diff']) for r in rows]==[(1,2),(1,0),(2,-1),(4,None)]
    assert rows[0]['falsone_rank']==33
    assert rows[-1]['falsone_round'] is None


def test_filtering_does_not_rebase_the_round():
    rows=[{'pid':7,'rank':49,'adp':{'exp_round':2}}]
    comparison.annotate_rounds(rows,16,{'players':{'7':{'rank':17,'round':2}}})
    assert rows[0]['model_round']==4 and rows[0]['round_diff']==-2
    assert rows[0]['adp']=={'exp_round':2}  # market forecast remains independent


def make_input(tmp_path):
    c=sqlite3.connect(':memory:')
    for table,columns in [('players','player_id,age'),('latest_ratings','player_id,cntct'),
        ('batting_stats','player_id,year,team_id,split_id,pa'),
        ('pitching_stats','player_id,year,team_id,split_id,outs'),
        ('contracts','player_id,salary'),('teams','team_id,name')]:
        c.execute(f'CREATE TABLE {table} ({columns})')
    c.execute('INSERT INTO players VALUES (1,18)')
    c.execute('INSERT INTO latest_ratings VALUES (1,40)')
    (tmp_path/'config').mkdir()
    (tmp_path/'config/state.json').write_text(json.dumps({'game_date':'1956-03-13','year':1956,'my_team_id':6}))
    return c


def test_signature_covers_raw_ratings_stats_environment_and_game_date(tmp_path):
    c=make_input(tmp_path);source={'sha':'abc'}
    def sig():return comparison.input_signature(c,tmp_path,[1,2],source)
    previous=sig()
    assert previous==comparison.input_signature(c,tmp_path,[2,1],source)
    c.execute('UPDATE latest_ratings SET cntct=45')
    assert sig()!=previous;previous=sig()
    c.execute('INSERT INTO batting_stats VALUES(1,1955,6,1,100)')
    assert sig()!=previous;previous=sig()
    (tmp_path/'config/league_averages.json').write_text('{"dollar_per_war":20000}')
    assert sig()!=previous;previous=sig()
    (tmp_path/'config/state.json').write_text('{"game_date":"1956-04-01","year":1956,"my_team_id":6}')
    assert sig()!=previous
    assert sig()!=comparison.input_signature(c,tmp_path,[1,2],{'sha':'different'})


def source_root(tmp_path,monkeypatch):
    root=tmp_path/'source';root.mkdir()
    (root/'current.json').write_text('{"sha":"abc","version":"1.25.0"}')
    monkeypatch.setattr(comparison,'SOURCE_ROOT',root)
    monkeypatch.setattr(comparison,'input_signature',lambda *args:'fresh')
    return root


def test_fresh_cache_is_reused(tmp_path,monkeypatch):
    source_root(tmp_path,monkeypatch);(tmp_path/'config').mkdir()
    (tmp_path/'config/falsone_draft_comparison.json').write_text(json.dumps({'basis':comparison.COMPARISON_BASIS,'signature':'fresh','players':{'1':{'rank':1,'round':1}}}))
    result=comparison.load_comparison(None,tmp_path,[1])
    assert result['players']['1']['rank']==1 and not result.get('pending')


def test_stale_ranks_are_hidden_and_only_one_refresh_starts(tmp_path,monkeypatch):
    source_root(tmp_path,monkeypatch);(tmp_path/'config').mkdir()
    (tmp_path/'config/falsone_draft_comparison.json').write_text('{"signature":"old","players":{"1":{"round":99}}}')
    calls=[]
    class Thread:
        def __init__(self,**kw):calls.append(kw)
        def start(self):pass
    monkeypatch.setattr(comparison.threading,'Thread',Thread)
    monkeypatch.setattr(comparison,'_jobs',set())
    first=comparison.load_comparison(None,tmp_path,[1])
    second=comparison.load_comparison(None,tmp_path,[1])
    assert first['pending'] and first['players']=={} and second['players']=={}
    assert len(calls)==1


def test_legacy_cli_cache_is_hidden_even_with_matching_input_signature(tmp_path, monkeypatch):
    source_root(tmp_path, monkeypatch)
    (tmp_path/'config').mkdir()
    (tmp_path/'config/falsone_draft_comparison.json').write_text(
        '{"signature":"fresh","players":{"1":{"rank":1,"round":1}}}')
    class Thread:
        def __init__(self, **kw): pass
        def start(self): pass
    monkeypatch.setattr(comparison.threading, 'Thread', Thread)
    monkeypatch.setattr(comparison, '_jobs', set())
    result = comparison.load_comparison(None, tmp_path, [1])
    assert result['pending'] and result['players'] == {}


def test_recent_failure_is_explicit_not_fake_data(tmp_path,monkeypatch):
    source_root(tmp_path,monkeypatch);(tmp_path/'config').mkdir()
    (tmp_path/'config/falsone_draft_error.json').write_text(json.dumps({'signature':'fresh','time':comparison.time.time()}))
    result=comparison.load_comparison(None,tmp_path,[1])
    assert result['unavailable'] and result['players']=={} and not result.get('pending')


def test_missing_source_does_not_masquerade_as_custom_scores(tmp_path,monkeypatch):
    monkeypatch.setattr(comparison,'SOURCE_ROOT',tmp_path/'missing')
    assert comparison.load_comparison(None,tmp_path,[1])=={'players':{},'unavailable':True}


def test_custom_calibration_and_derived_grades_cannot_change_stock_signature(tmp_path):
    c = make_input(tmp_path)
    c.execute('ALTER TABLE latest_ratings ADD COLUMN composite_score')
    source = {'sha': 'abc'}
    before = comparison.input_signature(c, tmp_path, [1], source)
    for name in ('model_weights', 'tool_weights', 'carrying_tool_config'):
        (tmp_path/'config'/f'{name}.json').write_text('{"custom":true}')
    c.execute('UPDATE latest_ratings SET composite_score=80')
    assert comparison.input_signature(c, tmp_path, [1], source) == before


def test_fielding_changes_invalidate_stock_calibration(tmp_path):
    c = make_input(tmp_path)
    c.execute('CREATE TABLE fielding_stats (player_id,year,zr)')
    c.execute('INSERT INTO fielding_stats VALUES(1,1955,2.0)')
    source = {'sha': 'abc'}
    before = comparison.input_signature(c, tmp_path, [1], source)
    c.execute('UPDATE fielding_stats SET zr=10.0')
    assert comparison.input_signature(c, tmp_path, [1], source) != before


def test_stock_web_rank_drives_primary_round_and_preserves_custom_grades():
    rows = [{'pid': 1, 'rank': 17, 'ovr': 45, 'pot': 70, 'fv': 60, 'surplus': .3}]
    other = {'rank': 65, 'round': 5, 'value_rank': 5, 'value_round': 1,
             'expected_round': 2, 'ovr': 40, 'pot': 65, 'fv': 55, 'surplus': .1}
    comparison.annotate_rounds(rows, 16, {'players': {'1': other}})
    r = rows[0]
    assert (r['falsone_rank'], r['falsone_round'], r['round_diff']) == (65, 5, 3)
    assert (r['falsone_detail']['value_rank'], r['falsone_detail']['expected_round']) == (5, 2)
    assert (r['ovr'], r['pot'], r['fv'], r['surplus']) == (45, 70, 60, .3)


def test_stock_scrub_preserves_scouting_and_removes_only_custom_outputs():
    from falsone_draft_runner import clear_custom_outputs
    c = sqlite3.connect(':memory:')
    c.execute('CREATE TABLE ratings (player_id,cntct,composite_score,true_ceiling)')
    c.execute('INSERT INTO ratings VALUES(1,55,80,80)')
    c.execute('CREATE TABLE player_evaluation (player_id,composite)')
    c.execute('INSERT INTO player_evaluation VALUES(1,80)')
    clear_custom_outputs(c)
    assert c.execute('SELECT * FROM ratings').fetchone() == (1, 55, None, None)
    assert c.execute('SELECT count(*) FROM player_evaluation').fetchone()[0] == 0


def test_stock_web_order_uses_surplus_then_fv_and_stable_ties():
    from falsone_draft_runner import stock_web_order
    rows = [{'pid': 1, 'surplus': .1, 'fv': 50, 'fv_str': '50'},
            {'pid': 2, 'surplus': .1, 'fv': 55, 'fv_str': '55'},
            {'pid': 3, 'surplus': .1, 'fv': 55, 'fv_str': '55'},
            {'pid': 4, 'surplus': .2, 'fv': 40, 'fv_str': '40'}]
    assert [r['pid'] for r in stock_web_order(rows)] == [4, 2, 3, 1]


@pytest.mark.parametrize('payload',[{}, {'pids':[]},{'pids':['1']},{'pids':[True]},{'pids':[-1]}])
def test_invalid_poll_requests_are_rejected(payload):
    from flask import Flask
    from api_routes import api_bp
    app=Flask(__name__);app.register_blueprint(api_bp)
    r=app.test_client().post('/api/draft-model-comparison',json=payload)
    assert r.status_code==400
