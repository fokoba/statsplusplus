from audit_run_environments import compare, rates


def test_rates_use_team_games_and_plate_appearances_not_raw_totals():
    t=dict(pa=1000,ab=850,r=120,hr=20,bb=100,k=120,sb=10,cs_known=5,
           sb_cs_known=10,cs_coverage=1,error_coverage=1,e=30,team_games=30,
           h=220,hbp=10,sf=10,d=40,t=5,er=100,outs=810)
    r=rates(t)
    assert r['rpg']==4 and r['hr_pa']==.02 and r['bb_pa']==.1
    assert r['bip_pa']==.72 and r['sb_success']==2/3 and r['errors_g']==1
    assert r['slg']==(220+40+10+60)/850


def test_incomplete_cs_or_fielding_data_does_not_invent_zero_rates():
    t=dict(pa=1000,ab=850,r=120,hr=20,bb=100,k=120,sb=10,cs_known=0,
           sb_cs_known=10,cs_coverage=.7,error_coverage=.7,e=0,team_games=30,
           h=220,hbp=10,sf=10,d=40,t=5,er=100,outs=810)
    assert rates(t)['sb_success'] is None and rates(t)['errors_g'] is None


def test_rolling_environment_backtest_does_not_train_on_target_ppl_season():
    from audit_run_environments import METRICS
    real={y:{'rates':{k:float(y-1940) for k in METRICS}} for y in range(1948,1956)}
    ppl={y:{'rates':{k:float(2*(y-1940)) for k in METRICS}} for y in range(1948,1956)}
    baseline=compare(ppl,real)['rpg']['rolling_predictions'][0]
    ppl[1951]['rates']['rpg']=10000
    changed=compare(ppl,real)['rpg']['rolling_predictions'][0]
    assert baseline['fixed']==changed['fixed']
    assert baseline['historical_scaled']==changed['historical_scaled']
    assert baseline['historical_scaled']==22
