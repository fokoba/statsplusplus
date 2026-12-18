import copy
from pathlib import Path
import sqlite3
from types import SimpleNamespace

from flask import Flask
import pytest

import position_queries as pq
from position_routes import position_bp


@pytest.fixture
def eligibility_db(monkeypatch):
    conn=sqlite3.connect(':memory:');conn.row_factory=sqlite3.Row
    conn.execute('CREATE TABLE teams(team_id INTEGER PRIMARY KEY,name TEXT)')
    conn.execute("INSERT INTO teams VALUES(19,'Atlanta Firebirds')")
    conn.execute('CREATE TABLE players(player_id INTEGER PRIMARY KEY,name TEXT,age INTEGER,pos INTEGER,role INTEGER,team_id INTEGER,parent_team_id INTEGER,organization_id INTEGER,level TEXT,retired INTEGER)')
    conn.execute('CREATE TABLE latest_ratings(player_id INTEGER,throws TEXT,snapshot_date TEXT,'+
                 ','.join(c+' INTEGER' for c in pq.RATING_COLUMNS)+')')
    cfg=SimpleNamespace(league_dir=Path('/tmp/ppl'),ratings_scale='20-80',pos_map={7:'LF',8:'CF',6:'SS'},
                        team_abbr_map={6:'PHA',19:'ATL'},level_map={'1':'MLB','2':'AAA'})
    monkeypatch.setattr(pq,'get_db',lambda:conn);monkeypatch.setattr(pq,'get_cfg',lambda:cfg)
    def add(pid,name='Player',role=0,pos=7,hand='R',org=6,retired=0,**grades):
        conn.execute('INSERT INTO players VALUES(?,?,?,?,?,?,?,?,?,?)',(pid,name,18,pos,role,19,6,org,'2',retired))
        fields=['player_id','throws','snapshot_date']+list(grades)
        conn.execute('INSERT INTO latest_ratings('+','.join(fields)+') VALUES('+','.join('?' for _ in fields)+')',
                     [pid,hand,'1956-03-13']+list(grades.values()))
    yield conn,cfg,add
    conn.close()


def test_loader_batches_400_ids_and_preserves_database(eligibility_db):
    conn,cfg,add=eligibility_db
    for pid in range(1,402):add(pid,pot_cf=80,ofr=80,role=12,pos=1)
    before=conn.total_changes;queries=[];conn.set_trace_callback(queries.append)
    result=pq.eligibility_for_players(range(1,402),conn=conn,cfg=cfg)
    assert len(result)==401 and result[1]['experience_positions']==['CF']
    assert len([q for q in queries if q.startswith('SELECT')])==2
    assert conn.total_changes==before


def test_request_cache_is_reused_but_refreshes_on_next_request(eligibility_db):
    conn,cfg,add=eligibility_db;add(1,cf=35,pot_cf=80,ofr=80)
    app=Flask(__name__);queries=[];conn.set_trace_callback(queries.append)
    with app.test_request_context('/'):
        pq.eligibility_for_players([1],conn=conn,cfg=cfg)
        pq.eligibility_for_players([1],conn=conn,cfg=cfg)
    assert len([q for q in queries if q.startswith('SELECT')])==1
    conn.execute('UPDATE latest_ratings SET cf=75 WHERE player_id=1')
    with app.test_request_context('/'):
        assert pq.eligibility_for_players([1],conn=conn,cfg=cfg)[1]['current_positions']==['CF']


def test_nested_query_enrichment_preserves_values_and_order(eligibility_db):
    _,_,add=eligibility_db;add(1,cf=35,pot_cf=80,ofr=80);add(2,cf=70,pot_cf=80,ofr=80)
    source={'hitters':[{'pid':2,'name':'Second','bucket':'COF','fv':55,'surplus':200000},
                       {'pid':1,'name':'First','bucket':'RP','fv':35,'surplus':12000}]}
    before=copy.deepcopy(source)
    @pq.with_position_eligibility
    def get_examples():return source
    result=get_examples()
    for row,original in zip(result['hitters'],before['hitters']):
        assert {k:v for k,v in row.items() if k!='position_eligibility'}==original
        assert row['position_eligibility']


def test_minor_roster_can_opt_into_the_same_draft_paths_without_changing_values(eligibility_db):
    _,_,add=eligibility_db
    add(1,name='Hidden CF pitcher',role=12,pos=1,ofr=70,pot_cf=70)
    add(2,name='Hidden catcher',pos=7,c_blk=60,c_frm=60,c_arm=55)
    add(3,name='Hidden shortstop',pos=4,ifr=70,pot_ss=70)
    source={'hitters':[{'pid':2,'name':'Hidden catcher','fv':40,'surplus':12000},
                       {'pid':3,'name':'Hidden shortstop','fv':45,'surplus':22000}],
            'pitchers':[{'pid':1,'name':'Hidden CF pitcher','fv':50,'surplus':50000}]}
    before=copy.deepcopy(source)
    @pq.with_position_eligibility(include_paths=True)
    def roster(): return source
    result=roster()
    for group in ('hitters','pitchers'):
        for row,original in zip(result[group],before[group]):
            assert {k:v for k,v in row.items() if k not in ('position_eligibility','defensive_paths')}==original
            assert row['defensive_paths']==pq.player_eligibility(row['pid'])['paths']
    assert result['pitchers'][0]['defensive_paths']['CF']['primary']
    assert result['hitters'][0]['defensive_paths']['C']['primary']
    assert result['hitters'][1]['defensive_paths']['SS']['primary']


def test_minor_paths_are_empty_for_missing_profiles_and_other_leagues(eligibility_db):
    _,cfg,_=eligibility_db
    @pq.with_position_eligibility(include_paths=True)
    def roster(): return [{'pid':999,'name':'No report','surplus':50}]
    assert roster()[0]['defensive_paths']=={}
    cfg.league_dir=Path('/tmp/other')
    assert roster()[0]['defensive_paths']=={}


def test_empty_missing_and_other_league_do_not_invent_profiles(eligibility_db):
    conn,cfg,_=eligibility_db
    assert pq.eligibility_for_players([],conn=conn,cfg=cfg)=={}
    assert pq.eligibility_for_players([999],conn=conn,cfg=cfg)=={}
    cfg.league_dir=Path('/tmp/other')
    assert pq.eligibility_for_players([1],conn=conn,cfg=cfg)=={}


def test_finder_includes_pitchers_and_filters_organizations_and_retired(eligibility_db):
    _,_,add=eligibility_db
    add(1,name='Hidden pitcher',role=12,pos=1,pot_cf=80,ofr=80)
    add(2,name='Other org',org=16,pot_cf=80,ofr=80)
    add(3,name='Retired',retired=1,pot_cf=80,ofr=80)
    data=pq.find_position_candidates('CF',mode='experience',team_id=6,kind='pitchers')
    assert [p['pid'] for p in data['players']]==[1]
    assert data['players'][0]['conversion'] and data['players'][0]['fit']['current'] is None
    assert pq.find_position_candidates('CF',search="' OR 1=1 --")['total']==0


def test_finder_does_not_treat_unknown_potential_as_known_training_gains(eligibility_db):
    _,_,add=eligibility_db;add(1,ofr=80,cf=0,pot_cf=0)
    assert pq.find_position_candidates('CF',mode='scouting')['total']==1
    assert pq.find_position_candidates('CF',mode='ready')['total']==0
    assert pq.find_position_candidates('CF',mode='experience')['total']==0


def test_finder_shortstop_excludes_left_handed_throwers(eligibility_db):
    _,_,add=eligibility_db
    add(1,hand='L',ss=80,pot_ss=80,ifr=80)
    add(2,ss=35,pot_ss=70,ifr=70)
    assert [p['pid'] for p in pq.find_position_candidates('SS')['players']]==[2]


def test_catcher_finder_and_compact_badges_share_tools_and_conversion_logic(eligibility_db):
    _,_,add=eligibility_db
    add(1,name='Hidden catcher',pos=1,role=12,c=0,pot_c=0,c_blk=65,c_frm=70,c_arm=65)
    add(2,name='Arm only',c=0,pot_c=70,c_blk=20,c_frm=20,c_arm=80)
    add(3,name='Young catcher',c=35,pot_c=55,c_blk=55,c_frm=55,c_arm=50)
    rows=pq.find_position_candidates('C')['players']
    assert [p['pid'] for p in rows]==[3,1]  # readiness state before foundation
    assert rows[1]['conversion'] and rows[1]['fit']['state']=='scouting'
    profile=pq.player_eligibility(1)
    compact=pq.compact_eligibility(profile)['positions']['C']
    assert (compact['blocking'],compact['framing'],compact['arm'])==(65,70,65)
    assert compact['state']=='scouting'


def test_catcher_finder_requires_tools_for_ready_and_sorts_foundations(eligibility_db):
    _,_,add=eligibility_db
    add(1,name='Missing framing',c=80,pot_c=80,c_blk=80,c_arm=80)
    add(2,name='Stronger',c=35,pot_c=55,c_blk=60,c_frm=60,c_arm=65)
    add(3,name='Younger foundation',c=35,pot_c=60,c_blk=55,c_frm=55,c_arm=45)
    add(4,name='Elite ready',c=70,pot_c=70,c_blk=65,c_frm=70,c_arm=65)
    rows=pq.find_position_candidates('C')['players']
    assert [p['pid'] for p in rows]==[4,2,3]
    assert [p['pid'] for p in pq.find_position_candidates('C',mode='ready')['players']]==[4]


@pytest.mark.parametrize('position,grades',[
    ('C',dict(c=35,pot_c=70,c_blk=65,c_frm=70,c_arm=65)),
    ('SS',dict(ss=35,pot_ss=70,ifr=70,ife=65,ifa=65,tdp=65)),
    ('CF',dict(cf=35,pot_cf=70,ofr=70,ofe=65,ofa=65)),
])
def test_finder_older_toggle_keeps_ready_defenders_and_unknown_ages(eligibility_db,position,grades):
    conn,_,add=eligibility_db
    for pid in (1,2,3,4):add(pid,**grades)
    conn.execute('UPDATE players SET age=28 WHERE player_id IN (1,2)')
    conn.execute('UPDATE players SET age=NULL WHERE player_id=4')
    field={'C':'c','SS':'ss','CF':'cf'}[position]
    conn.execute(f'UPDATE latest_ratings SET {field}=70 WHERE player_id=2')
    app=Flask(__name__);app.register_blueprint(position_bp)
    client=app.test_client()
    focused=client.get('/api/position-finder?position='+position).get_json()
    expanded=client.get('/api/position-finder?position='+position+'&include_older=1').get_json()
    assert {p['pid'] for p in focused['players']}=={2,3,4}
    assert focused['hidden_older']==1 and not focused['include_older']
    assert {p['pid'] for p in expanded['players']}=={1,2,3,4}
    assert expanded['include_older']


@pytest.mark.parametrize('query',['position=DH','mode=wrong','limit=nope','team=abc','kind=other'])
def test_finder_route_validates_input(eligibility_db,query):
    app=Flask(__name__);app.register_blueprint(position_bp)
    assert app.test_client().get('/api/position-finder?'+query).status_code==400


@pytest.mark.parametrize('query',['ids=nope','ids=0','ids=-1','ids='+','.join('1' for _ in range(301))])
def test_batch_route_validates_ids(eligibility_db,query):
    app=Flask(__name__);app.register_blueprint(position_bp)
    assert app.test_client().get('/api/position-eligibility?'+query).status_code==400
