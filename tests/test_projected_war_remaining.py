"""Banked WAR, current roles and unfinished-season safeguards."""
import math
import sqlite3
from types import SimpleNamespace

import pytest

import projected_war_queries as q


def test_half_season_total_is_not_blended_as_a_full_season():
    prior = q._prior_rate([{"year":1955,"war":8,"sample":600}], "hitter", 1956, 8/600)
    rate, _ = q._forecast_rate(prior, 4, 300, "hitter")
    assert 4 + rate * 300 == pytest.approx(8)


def test_old_full_time_workload_does_not_become_bench_forecast():
    prior = q._prior_rate([{"year":1955,"war":4,"sample":600}], "hitter",1956,4/600)
    rate,_ = q._forecast_rate(prior,0,20,"hitter")
    assert rate * 40 < .3


def test_planning_bands_shrink_to_banked_result_at_completion():
    spread={"p10":-2,"p90":3,"n":100}
    assert q._planning_bounds(4,0,"SP",spread) == (4,4)
    full=q._planning_bounds(4,200,"SP",spread)
    half=q._planning_bounds(4,100,"SP",spread)
    assert half[1]-4 == pytest.approx((full[1]-4)/math.sqrt(2))


def test_unfinished_and_future_seasons_cannot_change_backtest():
    base={"hitter":{},"pitcher":{}}
    for pid in range(30):
        base['hitter'][pid]=[{"year":1955,"war":3,"sample":600,"group":"hitter"},
                             {"year":1954,"war":2,"sample":600,"group":"hitter"}]
    expected=q._build_empirical_spread(base,1956)
    assert sum(s['n'] for s in expected.values())==30
    for seasons in base['hitter'].values():
        seasons[:0]=[{"year":1957,"war":-999,"sample":600,"group":"hitter"},
                     {"year":1956,"war":999,"sample":200,"group":"hitter"}]
    assert q._build_empirical_spread(base,1956)==expected


@pytest.fixture
def forecast(monkeypatch, tmp_path):
    c=sqlite3.connect(':memory:');c.row_factory=sqlite3.Row
    c.executescript('''
        CREATE TABLE players (player_id INT,name TEXT,team_id INT,level TEXT,retired INT DEFAULT 0,
          free_agent INT DEFAULT 0,is_active INT DEFAULT 1,is_on_dl INT DEFAULT 0,
          is_on_dl60 INT DEFAULT 0,designated_for_assignment INT DEFAULT 0,
          role INT DEFAULT 0,pos INT DEFAULT 4,age INT DEFAULT 25,
          injury_left INT DEFAULT 0,injury_dl_left INT DEFAULT 0);
        CREATE TABLE latest_ratings (player_id INT,composite_score INT,tool_only_score INT);
        CREATE TABLE mlb_batting_stats (player_id INT,year INT,team_id INT,split_id INT,
          war REAL,pa REAL,ab REAL,g INT,gs INT);
        CREATE TABLE mlb_pitching_stats (player_id INT,year INT,team_id INT,split_id INT,
          war REAL,ip REAL,g INT,gs INT);
        CREATE TABLE games (date TEXT,home_team INT,away_team INT,played INT,game_type INT);
        CREATE TABLE standings (team_id INT,w INT,l INT,t INT);
        INSERT INTO players(player_id,name,team_id,role,pos) VALUES (1,'Starter',1,11,1);
        INSERT INTO players(player_id,name,team_id) VALUES (2,'Bench veteran',1),(3,'Rookie',1);
        INSERT INTO players(player_id,name,team_id,is_active,designated_for_assignment)
          VALUES (4,'DFA',1,0,1);
        INSERT INTO players(player_id,name,team_id,level,is_active) VALUES (5,'Optioned',1,'2',0);
        INSERT INTO players(player_id,name,team_id) VALUES (6,'Traded',2);
        INSERT INTO players(player_id,name,team_id,is_active,is_on_dl,injury_left)
          VALUES (7,'Long injury',1,0,1,1000);
        UPDATE players SET level='1' WHERE level IS NULL;
        INSERT INTO mlb_pitching_stats VALUES (1,1956,1,1,3,100,15,15);
        INSERT INTO mlb_pitching_stats VALUES (1,1955,1,1,5,200,30,30);
        INSERT INTO mlb_batting_stats VALUES (1,1956,1,1,-.2,40,35,15,15);
        INSERT INTO mlb_batting_stats VALUES (2,1956,1,1,0,20,18,15,2);
        INSERT INTO mlb_batting_stats VALUES (2,1955,1,1,4,600,550,150,145);
        INSERT INTO mlb_batting_stats VALUES (3,1956,1,1,.1,10,9,5,2);
        INSERT INTO mlb_batting_stats VALUES (4,1956,1,1,1,100,90,25,25);
        INSERT INTO mlb_batting_stats VALUES (5,1956,1,1,.5,50,45,15,15);
        INSERT INTO mlb_batting_stats VALUES (6,1956,1,1,2,100,90,25,25);
        INSERT INTO mlb_batting_stats VALUES (6,1956,2,1,.5,20,18,5,5);
        INSERT INTO mlb_batting_stats VALUES (7,1956,1,1,1,100,90,25,25);
        INSERT INTO standings VALUES (1,40,30,0),(2,30,33,0);
    ''')
    for pid in range(1,8):c.execute('INSERT INTO latest_ratings VALUES (?,50,50)',(pid,))
    c.executemany("INSERT INTO games VALUES ('1956-06-24',1,99,1,0)",[()]*70)
    c.executemany("INSERT INTO games VALUES ('1956-06-24',2,98,1,0)",[()]*63)
    monkeypatch.setattr(q,'get_db',lambda:c)
    monkeypatch.setattr(q,'get_cfg',lambda:SimpleNamespace(league_dir=tmp_path/'testleague',has_dh=False))
    monkeypatch.setattr(q,'mlb_team_ids',lambda:[1,2])
    monkeypatch.setattr(q,'team_names_map',lambda:{1:'A',2:'B'})
    monkeypatch.setattr(q,'team_abbr_map',lambda:{1:'A',2:'B'})
    monkeypatch.setattr(q,'_money_divisor',lambda:1000)
    monkeypatch.setattr(q,'_salary_map',lambda *a:{})
    import queries
    import statsplusplus.config.league_config as lc
    import statsplusplus.evaluation.constants as constants
    monkeypatch.setattr(queries,'get_state',lambda:{'game_date':'1956-06-25'})
    monkeypatch.setattr(lc,'games_per_season',lambda *a:154)
    monkeypatch.setattr(lc,'dollars_per_war',lambda *a:20000)
    monkeypatch.setattr(constants,'load_model_weights',lambda *a:None)
    yield c
    c.close()


def test_starter_batting_does_not_hide_pitcher_and_rookies_are_included(forecast):
    data=q.get_projected_war();rows={p['pid']:p for p in data['players']}
    assert set(rows)=={1,2,3,6,7}
    assert rows[1]['group']=='pitcher'
    assert rows[1]['current_war']==pytest.approx(2.8)
    assert rows[3]['prior_year'] is None and rows[3]['baseline_war']>.1
    assert 'No recent MLB track record' in rows[3]['notes']


def test_injured_player_receives_no_imaginary_remaining_work(forecast):
    p=next(p for p in q.get_projected_war()['players'] if p['pid']==7)
    assert p['status']=='IL' and p['remaining_workload']==0
    assert p['floor_war']==p['baseline_war']==p['ceiling_war']==1


def test_traded_and_optioned_production_stays_with_original_team(forecast):
    data=q.get_projected_war();teams={r['team_id']:r for r in q.get_team_projection_table(data)}
    assert teams[1]['current_war']==pytest.approx(7.4)
    assert teams[2]['current_war']==pytest.approx(.5)
    traded=next(p for p in data['players'] if p['pid']==6)
    assert traded['current_war']==2.5  # all clubs on the player row
    assert traded['team_current_war']==.5
    for tid,r in teams.items():
        remaining=sum(p['remaining_war'] for p in data['players'] if p['team_id']==tid)
        assert r['baseline_war']==pytest.approx(round(data['team_banked'][tid]+remaining,1))


def test_each_team_has_its_own_season_clock(forecast):
    data=q.get_projected_war()
    assert data['team_games']=={1:70,2:63}
    assert next(p for p in data['players'] if p['pid']==6)['season_pct']==40.9


def test_finished_season_collapses_every_player_and_team_band(forecast):
    forecast.execute("UPDATE games SET played=0")
    forecast.execute('UPDATE standings SET w=100,l=54')
    data=q.get_projected_war()
    for p in data['players']:
        assert p['remaining_workload']==0
        assert p['floor_war']==p['baseline_war']==p['ceiling_war']==p['current_war']
    for t in q.get_team_projection_table(data):
        assert t['floor_war']==t['baseline_war']==t['ceiling_war']==t['current_war']
