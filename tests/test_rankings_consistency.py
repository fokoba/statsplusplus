from pathlib import Path
from types import SimpleNamespace
import sqlite3

import queries
import team_queries as tq
import position_queries as pq


def test_farm_headline_includes_whole_pool_and_retains_core_subtotal(monkeypatch):
    c=sqlite3.connect(':memory:')
    c.executescript('CREATE TABLE players(player_id,organization_id,parent_team_id,team_id,age);'
                    'CREATE TABLE prospect_fv(player_id,eval_date,fv,prospect_surplus);')
    c.executemany('INSERT INTO players VALUES(?,?,?,?,?)',[(1,6,0,0,17),(2,6,0,0,19),(3,6,0,0,29),(4,16,6,0,18)])
    c.executemany('INSERT INTO prospect_fv VALUES(?,?,?,?)',[(1,'1956-03-13',50,100000),
        (2,'1956-03-13',35,25000),(3,'1956-03-13',50,5000),(4,'1956-03-13',50,200000),
        (1,'1955-01-01',50,999999)])
    monkeypatch.setattr(tq,'get_db',lambda:c)
    monkeypatch.setattr(tq,'mlb_team_ids',lambda:[6,16,9])
    monkeypatch.setattr(tq,'team_names_map',lambda:{6:'PHA',16:'PIT',9:'CHC'})
    monkeypatch.setattr(tq,'team_abbr_map',lambda:{6:'PHA',16:'PIT',9:'CHC'})
    monkeypatch.setattr(tq,'my_team_id',lambda:6)
    monkeypatch.setattr(tq,'_money_divisor',lambda:1000)
    changes=c.total_changes;data=tq.get_farm_system_rankings();d={r['tid']:r for r in data}
    assert d[6]['surplus']==130 and d[6]['count']==3
    assert d[6]['core_surplus']==100 and d[6]['core_count']==1
    assert [r['tid'] for r in data]==[16,6,9]  # organization_id overrides stale parent
    assert d[9]['surplus']==0 and d[9]['core_count']==0
    assert c.total_changes==changes


def test_premium_prospect_rankings_find_unlisted_hidden_positions_without_revaluing(monkeypatch):
    c=sqlite3.connect(':memory:');c.row_factory=sqlite3.Row
    c.execute('CREATE TABLE players(player_id,name,age,pos,role,team_id,parent_team_id,organization_id,level,free_agent)')
    cols=list(dict.fromkeys(['player_id','snapshot_date','composite_score','true_ceiling','tool_only_score',
                            'offensive_grade','defensive_value','ctrl','throws']+list(pq.RATING_COLUMNS)))
    c.execute('CREATE TABLE latest_ratings('+','.join(cols)+')')
    c.executescript('CREATE TABLE prospect_fv(player_id,bucket,fv,fv_str,risk,prospect_surplus);'
                    'CREATE TABLE mlb_pitching_stats(player_id,year,split_id,gs,g);'
                    'CREATE TABLE mlb_batting_stats(player_id);')
    def add(pid,name,role=0,hand='R',fv=50,**grades):
        c.execute('INSERT INTO players VALUES(?,?,?,?,?,?,?,?,?,?)',(pid,name,18,1 if role else 4,role,19,6,6,'3',0))
        values={'player_id':pid,'snapshot_date':'1956-03-13','composite_score':40,'true_ceiling':60,
                'throws':hand,'pot_cntct':45,'pot_gap':45,'pot_pow':40,'pot_eye':40,**grades}
        c.execute('INSERT INTO latest_ratings('+','.join(values)+') VALUES('+','.join('?' for _ in values)+')',list(values.values()))
        c.execute('INSERT INTO prospect_fv VALUES(?,?,?,?,?,?)',(pid,'RP' if role else 'COF',fv,str(fv),'High',pid*10000))
    add(1,'Hidden shortstop',ss=0,pot_ss=70,ifr=70,ife=60,ifa=60,tdp=60)
    add(2,'Unlisted center fielder',cf=0,pot_cf=60,ofr=70,ofe=60,ofa=60,fv=35)
    add(3,'Left thrower',hand='L',ss=60,pot_ss=70,ifr=75,ife=60,ifa=60,tdp=60)
    add(4,'Arm without range',cf=30,pot_cf=40,ofr=35,ofe=60,ofa=80)
    add(5,'Pitcher conversion',role=12,cf=0,pot_cf=80,ofr=80,ofe=65,ofa=65)
    add(6,'Older catcher trainee',fv=80,c=35,pot_c=70,c_blk=65,c_frm=70,c_arm=65)
    add(7,'Ready older catcher',fv=70,c=70,pot_c=70,c_blk=65,c_frm=70,c_arm=65)
    add(8,'Young catcher',fv=35,c=35,pot_c=60,c_blk=55,c_frm=55,c_arm=50)
    c.execute('UPDATE players SET age=25 WHERE player_id IN (6,7)')
    # Over twenty higher-valued older CF trainees must not crowd out young leads.
    for pid in range(20,42):
        add(pid,'Later CF '+str(pid),fv=80,cf=35,pot_cf=70,ofr=70,ofe=65,ofa=65)
        c.execute('UPDATE players SET age=25 WHERE player_id=?',(pid,))
    cfg=SimpleNamespace(year=1956,ratings_scale='20-80',league_dir=Path('/tmp/ppl'))
    for module in [queries,pq]:
        monkeypatch.setattr(module,'get_db',lambda:c);monkeypatch.setattr(module,'get_cfg',lambda:cfg)
    monkeypatch.setattr(queries,'team_abbr_map',lambda:{6:'PHA'})
    monkeypatch.setattr(queries,'mlb_team_ids',lambda:[6])
    monkeypatch.setattr(queries,'_money_divisor',lambda:1000)
    before=c.total_changes;data=dict(queries.get_positional_rankings())
    assert [p['pid'] for p in data['SS']['prospects']]==[1]
    assert {p['pid'] for p in data['CF']['prospects']}=={2,5}
    conversion=next(p for p in data['CF']['prospects'] if p['pid']==5)
    assert conversion['conversion'] and conversion['path']['trained']==80
    assert conversion['fv']==50 and conversion['surplus']==50
    assert not conversion['path']['ready_now']
    assert [p['pid'] for p in data['C']['prospects']]==[7,8]
    assert [p['pid'] for p in data['C']['prospects_with_older']]==[6,7,8]
    assert data['C']['older_trainees_hidden']==1
    assert len(data['CF']['prospects_with_older'])==20
    assert data['CF']['older_trainees_hidden']==22
    assert [p['rank'] for p in data['CF']['prospects']]==[1,2]
    assert c.total_changes==before
