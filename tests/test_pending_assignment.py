"""Signing and temporary assignments must preserve prospect evaluation context."""
import json
from pathlib import Path
import sqlite3

import pytest

from statsplusplus.data import db, evaluation_engine, fv_calc
from statsplusplus.data.player_stage import (
    awaiting_draft_assignment, pending_draft_assignment_ids, draft_valuation_ids,
)


@pytest.mark.parametrize('override', [
    {}, {'active': True}, {'dfa': False}, {'major_contract': True},
    {'service_days': 1}, {'service_years': 1}, {'level': '6'},
    {'draft_year': 2032}, {'major_contract': None}, {'active': None},
])
def test_explicit_transition_evidence_required(override):
    args=dict(level='1', draft_year=2033, season_year=2033, active=False,
              dfa=True, major_contract=False, service_years=0, service_days=0)
    args.update(override)
    assert awaiting_draft_assignment(**args) == (not override)


@pytest.fixture
def league(tmp_path):
    ld=tmp_path/'ppl'
    (ld/'config').mkdir(parents=True)
    (ld/'config/league_settings.json').write_text(json.dumps({
        'ratings_scale':'20-80', 'team_names':{'10':'Test Club'},
        'team_abbr':{'10':'TST'}, 'role_map':{'0':'position_player'},
        'use_custom_scores':True,
    }))
    (ld/'config/state.json').write_text(json.dumps({'year':2033,'game_date':'2033-06-01'}))
    db.init_schema(ld)
    c=db.get_connection(ld)
    c.execute("INSERT INTO teams(team_id,name) VALUES(10,'Test Club')")
    c.execute('''INSERT INTO players(player_id,name,age,level,pos,role,team_id,
        parent_team_id,organization_id,draft_year,draft_eligible,free_agent,
        is_active,designated_for_assignment,mlb_service_years,mlb_service_days)
        VALUES(1,'Test Prospect',18,'0',7,0,0,0,0,2033,1,1,0,0,0,0)''')
    c.execute('''INSERT INTO ratings(player_id,snapshot_date,cntct,gap,pow,eye,speed,
        pot_cntct,pot_gap,pot_pow,pot_eye,acc,int_,wrk_ethic,lead,loy,greed,
        ofr,ofe,ofa,pot_lf,lf)
        VALUES(1,'2033-06-01',25,35,30,35,60,45,75,80,80,'VH','N','N','N','N','N',50,45,50,55,20)''')
    c.commit()
    yield ld,c
    c.close()


def sign(c):
    c.execute('''UPDATE players SET level='1',team_id=10,organization_id=10,
        designated_for_assignment=1,draft_eligible=0,free_agent=0 WHERE player_id=1''')
    c.execute('INSERT INTO contracts(player_id,is_major,years,current_year) VALUES(1,0,1,0)')
    c.commit()


def test_real_playing_history_excludes_transition(league):
    ld,c=league
    sign(c)
    assert pending_draft_assignment_ids(c,2033)=={1}
    c.execute('INSERT INTO batting_stats(player_id,year,split_id,ab,pa) VALUES(1,2033,1,1,1)')
    assert pending_draft_assignment_ids(c,2033)==set()


def test_assignment_removes_temporary_context(league):
    ld,c=league
    sign(c)
    c.execute("UPDATE players SET level='6',designated_for_assignment=0 WHERE player_id=1")
    assert pending_draft_assignment_ids(c,2033)==set()
    assert draft_valuation_ids(c,2033)=={1}
    assert draft_valuation_ids(c,2034)==set()


@pytest.mark.parametrize('level', ['2', '3', '4', '5', '6', '8'])
def test_first_placement_does_not_inflate_draft_surplus(league,monkeypatch,level):
    ld,c=league
    class Shared:
        def __getattr__(self,key): return getattr(c,key)
        def close(self): pass
    monkeypatch.setattr(db,'get_conn',lambda *a,**kw:Shared())
    monkeypatch.setattr(db,'init_schema',lambda *a,**kw:None)
    monkeypatch.setattr(fv_calc,'_compute_dev_speed_pass',lambda *a,**kw:None)
    evaluation_engine.run(ld,conn=c)
    fv_calc.run(ld)
    before=dict(c.execute('SELECT * FROM prospect_fv WHERE player_id=1').fetchone())
    sign(c)
    c.execute('''UPDATE players SET level=?,designated_for_assignment=0,
                 pro_service_days=20 WHERE player_id=1''',(level,))
    # A handful of professional appearances does not establish a new level.
    c.execute('''INSERT INTO batting_stats(player_id,year,team_id,split_id,ab,pa,league_id)
                 VALUES(1,2033,11,1,18,20,230)''')
    c.execute("INSERT INTO teams(team_id,name,parent_team_id) VALUES(11,'Affiliate',10)")
    c.commit()
    assert draft_valuation_ids(c,2033)=={1}
    evaluation_engine.run(ld,conn=c)
    fv_calc.run(ld)
    after=dict(c.execute('SELECT * FROM prospect_fv WHERE player_id=1').fetchone())
    assert after==before
    assert c.execute('SELECT level FROM players WHERE player_id=1').fetchone()[0]==level


@pytest.mark.parametrize('override', ['major_contract','service','mlb_game','older_draft'])
def test_established_players_keep_normal_level_context(league,override):
    ld,c=league
    sign(c)
    c.execute("UPDATE players SET level='3',designated_for_assignment=0 WHERE player_id=1")
    if override=='major_contract':
        c.execute('UPDATE contracts SET is_major=1 WHERE player_id=1')
    elif override=='service':
        c.execute('UPDATE players SET mlb_service_days=1 WHERE player_id=1')
    elif override=='mlb_game':
        c.execute('INSERT INTO batting_stats(player_id,year,split_id,ab,pa) VALUES(1,2033,1,1,1)')
    else:
        c.execute('UPDATE players SET draft_year=2032 WHERE player_id=1')
    assert draft_valuation_ids(c,2033)==set()


def test_signing_preserves_scores_and_surplus_without_changing_roster_data(league,monkeypatch):
    ld,c=league
    # The batch owns its connection; keep the test connection open between runs.
    class Shared:
        def __getattr__(self,key): return getattr(c,key)
        def close(self): pass
    monkeypatch.setattr(db,'get_conn',lambda *a,**kw:Shared())
    monkeypatch.setattr(db,'init_schema',lambda *a,**kw:None)
    monkeypatch.setattr(fv_calc,'_compute_dev_speed_pass',lambda *a,**kw:None)
    def evaluate():
        evaluation_engine.run(ld,conn=c)
        fv_calc.run(ld)
        scores=tuple(c.execute('''SELECT composite_score,ceiling_score,true_ceiling
                                FROM latest_ratings WHERE player_id=1''').fetchone())
        value=dict(c.execute('SELECT * FROM prospect_fv WHERE player_id=1').fetchone())
        return scores,value
    before=evaluate()
    sign(c)
    after=evaluate()
    assert after==before
    assert after[1]['level']=='Draft'
    assert c.execute('SELECT level FROM players WHERE player_id=1').fetchone()[0]=='1'
    assert c.execute('SELECT count(*) FROM player_surplus WHERE player_id=1').fetchone()[0]==0
    import contract_value
    assert contract_value.contract_value(1,league_dir=ld,_conn=c) is None


@pytest.mark.parametrize('level,dfa', [('MLB','Yes'),('AAA','No'),('AA','No'),('R','No')])
def test_csv_status_transition_preserves_evaluation_and_display(league,level,dfa):
    from custom_upload import evaluate_row
    ld,c=league
    row={'ID':'1','Name':'CSV Prospect','Age':'18','POS':'LF','CON':'25','GAP':'35',
         'POW':'30','EYE':'35','CON P':'45','GAP P':'75','POW P':'80','EYE P':'80',
         'Lev':'High School','Lev__1':'HS','SctAcc':'Very High','Draft':'2033',
         'MLY':'0','MLD':'0','DFA':'No','ACT':'No','SLR':'-'}
    before=evaluate_row(row,ld)
    after=evaluate_row({**row,'Lev':level,'Lev__1':level,'DFA':dfa},ld)
    assert before['level']=='HS' and after['level']==level
    assert after['valuation_level']=='Draft'
    for key in ('composite_score','true_ceiling','fv','surplus'):
        assert before[key]==after[key],key


def test_draft_board_preserves_a_calculated_zero(league,monkeypatch):
    import queries
    import prospect_value
    from statsplusplus.config.league_config import LeagueConfig
    from statsplusplus.client import statsplus
    ld,c=league
    (ld/'config'/'draft_pool.json').write_text(json.dumps({'player_ids':[1]}))
    c.execute('''INSERT INTO prospect_fv(player_id,eval_date,fv,fv_str,level,bucket,
                 prospect_surplus,risk,fv_continuous)
                 VALUES(1,'2033-06-01',60,'60','Draft','COF',0,'High',60)''')
    c.execute("INSERT INTO players(player_id,name,level,team_id) VALUES(2,'Veteran','1',10)")
    c.commit()
    monkeypatch.setattr(queries,'get_db',lambda:c)
    monkeypatch.setattr(queries,'get_cfg',lambda:LeagueConfig(base_dir=ld))
    monkeypatch.setattr(statsplus,'get_draft',lambda:[])
    monkeypatch.setattr(prospect_value,'prospect_surplus_with_option',lambda *a,**kw:999999)
    from statsplusplus.config import league_context
    monkeypatch.setattr(league_context,'get_league_dir',lambda *a:ld)
    board=queries.get_draft_pool.__wrapped__()
    player=next(p for p in board['players'] if p['pid']==1)
    assert player['surplus']==0
