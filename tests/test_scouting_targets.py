from pathlib import Path
from types import SimpleNamespace
import sqlite3

from flask import Flask
import pytest
import scouting_target_queries as q
import scouting_target_routes as routes


@pytest.fixture
def target_db(monkeypatch):
    c=sqlite3.connect(':memory:');c.row_factory=sqlite3.Row
    c.executescript('''
        CREATE TABLE players(player_id INTEGER,name TEXT,age INTEGER,level TEXT,pos INTEGER,
                             organization_id INTEGER,parent_team_id INTEGER,team_id INTEGER,retired INTEGER);
        CREATE TABLE prospect_fv(player_id INTEGER,eval_date TEXT,fv INTEGER,fv_str TEXT,bucket TEXT,
                                 risk TEXT,prospect_surplus REAL);
        CREATE TABLE latest_ratings(player_id INTEGER,acc TEXT,snapshot_date TEXT,
                                    composite_score INTEGER,true_ceiling INTEGER,ceiling_score INTEGER);
        CREATE TABLE teams(team_id INTEGER,name TEXT);
        INSERT INTO teams VALUES(19,'Atlanta');
    ''')
    cfg=SimpleNamespace(mlb_team_ids={6,16,1},team_names_map={6:'Philadelphia',16:'Pittsburgh',1:'Washington'},
                        team_abbr_map={6:'PHA',16:'PIT',1:'WAS'},level_map={'2':'AAA'},league_dir=Path('/tmp/ppl'))
    monkeypatch.setattr(q,'get_cfg',lambda:cfg);monkeypatch.setattr(q,'get_db',lambda:c)
    def add(pid,acc='A',fv=45,surplus=20000,age=18,org=6,parent=6,retired=0,date='1956-03-23',rating=True):
        if not c.execute('SELECT 1 FROM players WHERE player_id=?',(pid,)).fetchone():
            c.execute('INSERT INTO players VALUES(?,?,?,?,?,?,?,?,?)',(pid,'Player '+str(pid),age,'2',7,org,parent,19,retired))
            if rating:c.execute('INSERT INTO latest_ratings VALUES(?,?,?,?,?,?)',(pid,acc,'1956-03-23',35,60,65))
        c.execute('INSERT INTO prospect_fv VALUES(?,?,?,?,?,?,?)',(pid,date,fv,str(fv),'COF','High',surplus))
    yield c,cfg,add
    c.close()


def test_queue_matches_accuracy_and_fv_filters_without_a_top15_cap(target_db):
    c,_,add=target_db
    for pid in range(1,23):add(pid,acc=['A','L','VL',None][pid%4],fv=35 if pid%2 else 50,surplus=10000+pid)
    add(30,acc='H');add(31,acc='VH');add(32,surplus=9999.99);add(33,age=26)
    add(34,retired=1);add(35,org=999);add(36,rating=False,surplus=25000)
    before=c.total_changes;data=q.get_scouting_targets()
    assert len(data['players'])==23
    assert data['players'][0]['pid']==36 and data['players'][0]['accuracy_label']=='Unreported'
    assert {p['pid'] for p in data['players']}==set(range(1,23))|{36}
    assert c.total_changes==before


def test_queue_uses_current_valuation_and_raw_dollars_and_org_precedence(target_db):
    _,_,add=target_db
    add(1,surplus=10000,org=16,parent=6)
    add(2,surplus=10000.1)
    add(2,surplus=999999,date='1955-01-01')
    data=q.get_scouting_targets()
    assert [p['pid'] for p in data['players']]==[2,1]
    assert data['players'][1]['org']=='PIT'
    counts={o['tid']:o['count'] for o in data['organizations']}
    assert counts=={1:0,6:1,16:1}
    assert data['eval_date']=='1956-03-23'


def test_empty_queue_still_lists_every_organization(target_db):
    assert q.get_scouting_targets()['players']==[]
    assert len(q.get_scouting_targets()['organizations'])==3


def test_route_validates_league_org_and_passes_team_filter(target_db,monkeypatch):
    monkeypatch.setattr(routes,'get_cfg',q.get_cfg)
    monkeypatch.setattr(routes,'render_template',lambda template,**kw: {'team':kw['selected_team'],'league':kw['league_key']})
    app=Flask(__name__);app.register_blueprint(routes.scouting_targets_bp)
    client=app.test_client()
    assert client.get('/scouting-targets?team=6').get_json()=={'team':'6','league':'ppl'}
    assert client.get('/scouting-targets?team=999').status_code==400
    assert client.get('/scouting-targets?team=invalid').status_code==400
