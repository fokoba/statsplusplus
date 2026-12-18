import sqlite3
import pytest

from statsplusplus.evaluation.observation_policy import (
    observation_weight,bound_observed_composite,recent_hitter_facets,recent_pitcher_signal,
)


@pytest.mark.parametrize('kind,cap,full',[('bat',.25,700),('baserunning',.15,1200),
    ('fielding',.15,2700),('SP',.25,300),('RP',.15,150)])
def test_observations_never_take_majority_and_ramp_with_exposure(kind,cap,full):
    samples=[0,10,50,100,full,full*10]
    weights=[observation_weight(kind,s) for s in samples]
    assert weights==sorted(weights)
    assert max(weights)==cap and all(1-w>=.75 for w in weights)
    assert observation_weight(kind,float('nan'))==0


@pytest.mark.parametrize('role,cap,sample',[('hitter',4,700),('SP',4,300),('RP',3,150)])
def test_positive_negative_extremes_remain_minor_and_symmetric(role,cap,sample):
    assert bound_observed_composite(50,80,sample,role)==50+cap
    assert bound_observed_composite(50,20,sample,role)==50-cap
    assert bound_observed_composite(50,80,0,role)==50
    tiny=50 if role=='hitter' else 15
    assert abs(bound_observed_composite(50,80,tiny,role)-50)<=1


def db():
    c=sqlite3.connect(':memory:');c.row_factory=sqlite3.Row
    c.execute('CREATE TABLE mlb_batting_stats(player_id,year,split_id,pa,ab,h,d,t,hr,bb,ibb,hbp,sf,ubr)')
    c.execute('CREATE TABLE fielding_stats(player_id,year,league_id,position,zr,ip)')
    c.execute('CREATE TABLE mlb_pitching_stats(player_id,year,split_id,ip,outs,k,bb,hra,hp,er)')
    return c


def test_hitter_stints_are_exposure_weighted_and_stale_future_splits_ignored():
    c=db()
    # Same-year traded stints must be combined before calculating rates.
    c.executemany('INSERT INTO mlb_batting_stats VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)',[
        (1,1955,1,100,90,20,2,0,1,10,0,0,0,None),
        (1,1955,1,400,360,100,10,0,5,40,0,0,0,None),
        (1,1955,3,1000,900,600,50,0,30,100,0,0,0,10),
        (1,1950,1,500,450,200,10,0,30,50,0,0,0,10),
        (1,1957,1,500,450,200,10,0,30,50,0,0,0,10)])
    weights={'ubb':.7,'hbp':.73,'b1':.9,'b2':1.28,'b3':1.63,'hr':2.12}
    r=recent_hitter_facets(c,1,{'woba_weights':weights,'lg_woba':.32,'woba_scale':1.29},'SS',1956)
    assert r['bat_pa']==pytest.approx(350)
    assert r['br_pa']==0 and r['br_runs'] is None
    from statsplusplus.evaluation.woba import player_woba
    wo=player_woba({'pa':500,'ab':450,'h':120,'d':12,'t':0,'hr':6,'bb':50,'ibb':0,'hbp':0,'sf':0},weights)
    assert r['bat_runs']==pytest.approx((wo-.32)/1.29*600)
    assert r['ratings_first'] and observation_weight('bat',r['bat_pa'])<.11


def test_fielding_is_rate_normalized_not_full_confidence_from_a_partial_season():
    c=db();c.execute('INSERT INTO fielding_stats VALUES(1,1955,NULL,6,1,100)')
    c.execute('INSERT INTO fielding_stats VALUES(1,1955,2,6,100,1000)')  # foreign/minor data
    w={'woba_weights':{'ubb':.7,'hbp':.73,'b1':.9,'b2':1.28,'b3':1.63,'hr':2.12}}
    r=recent_hitter_facets(c,1,w,'SS',1956)
    assert r['fld_ip']==pytest.approx(70)
    assert r['fld_runs']==pytest.approx(13.5)
    assert observation_weight('fielding',r['fld_ip'])==0


def test_pitcher_evidence_uses_fip_not_era_and_ignores_old_seasons():
    c=db();c.executemany('INSERT INTO mlb_pitching_stats VALUES(?,?,?,?,?,?,?,?,?,?)',[
        (1,1955,1,100,300,80,25,8,2,10),
        (2,1955,1,100,300,80,25,8,2,80),
        (1,1950,1,300,900,500,0,0,0,0)])
    a,sa=recent_pitcher_signal(c,1,1956,4.)
    b,sb=recent_pitcher_signal(c,2,1956,4.)
    assert a==b and sa==sb==pytest.approx(70)
    assert observation_weight('RP',sa)<.07
