"""Professional split displays must use the batch model's calibrated runs."""
from pathlib import Path
from types import SimpleNamespace

import pytest

from statsplusplus.evaluation.run_environment import RatingContext, align_batting_weights
from statsplusplus.evaluation.composite import compute_composite_hitter, compute_composite_pitcher
from statsplusplus.evaluation.constants import DEFENSIVE_WEIGHTS
import scouting_queries as sq
import team_queries as tq


@pytest.fixture
def context():
    w={'hitter':{'COF':{'contact':.3,'gap':.2,'power':.25,'eye':.2,'speed':.05},
                 'CF':{'contact':.25,'gap':.15,'power':.2,'eye':.2,'speed':.05,'defense':.15}},
       'pitcher':{'SP':{'stuff':.29,'movement':.31,'control':.35,'arsenal':.05}},
       'tool_transforms':{'SP':{'stuff':[-8,-4,0,4,8],'movement':[-7,-3,0,7,10],
                                 'control':[-6,-3,0,6,9]}},
       'run_space':{'tool_woba_fit':[-.04,.003,.001,.002,.001],'lg_woba':.32,'woba_scale':1.29,
                    'comp_mapping':{'slope':.4,'target_center':50,'global_center':0,'global_center_mode':True}}}
    return RatingContext(align_batting_weights(w),{},True)


def row(**values):
    values={'player_id':1,'name':'Pro hitter','age':27,'pos':7,'role':0,'level':'1',
            'cntct':65,'gap':50,'pow':60,'eye':70,'cntct_r':65,'gap_r':50,'pow_r':60,'eye_r':70,
            'cntct_l':55,'gap_l':45,'pow_l':50,'eye_l':60,'ofr':70,'ofe':60,'ofa':65,
            'speed':65,'steal':55,'stl_rt':60,'lf':70,'cf':60,'rf':70,
            'composite_score':60,'true_ceiling':65,'ceiling_score':66,**values}
    return tuple(values.get(col.strip().split('.')[-1]) for col in sq._ROW_COLUMNS_SQL.split(','))


def test_shared_professional_views_use_run_space_and_keep_values(context,monkeypatch):
    monkeypatch.setattr(sq,'_money_divisor',lambda:1e6)
    result=sq._build_entries([row()], '20-80',None,context.weights['hitter'],context.weights['pitcher'],
                            set(),True,rating_context=context)[0]
    tools={'contact':65,'gap':50,'power':60,'eye':70,'speed':65,'steal':55,'stl_rt':60}
    defense={'OFR':70,'OFE':60,'OFA':65}
    expected=compute_composite_hitter(tools,context.weights['hitter']['COF'],defense,
                                     DEFENSIVE_WEIGHTS['COF_LF'],**context.hitter_kwargs('LF',age=27,level=1))
    assert result['vr_score']==expected
    assert (result['composite_score'],result['potential'])==(60,65)


def test_same_pitcher_curves_reach_org_defense_and_optimizer_callers(context,monkeypatch):
    monkeypatch.setattr(sq,'_money_divisor',lambda:1e6)
    p=sq._build_entries([row(name='Pitcher',pos=1,role=11,stf=65,mov=60,ctrl=65,
                            stf_r=65,mov_r=60,ctrl_r=65,stm=55,fst=65,crv=60,chg=55)],
                        '20-80',None,context.weights['hitter'],context.weights['pitcher'],set(),True,
                        rating_context=context)[0]
    expected=compute_composite_pitcher({'stuff':65,'movement':60,'control':65},context.weights['pitcher']['SP'],
                                      {'Fst':65,'Crv':60,'Chg':55},55,'SP',context.transforms['SP'])
    assert p['vr_score']==expected


def test_add_candidate_cof_retains_fielding_and_missing_split_fallback(context):
    tools={'contact':65,'gap':50,'power':60,'eye':70}
    kwargs=dict(ratings_scale='20-80',hitter_weights_by_bucket=context.weights['hitter'],bucket='OF',fit='LF',
                cntct_r=None,gap_r=None,pow_r=None,eye_r=None,cntct_l=None,gap_l=None,pow_l=None,eye_l=None,
                speed=65,steal=55,stl_rt=60,c_frm=20,c_blk=20,c_arm=20,
                ifr=20,ife=20,ifa=20,tdp=20,ofr=70,ofe=60,ofa=65,
                c=0,first_b=0,second_b=0,third_b=0,ss=0,lf=70,cf=60,rf=70,
                rating_context=context,age=27,level=1,base_tools=tools)
    vr,vl,_=tq._add_candidate_vr_vl_def(**kwargs)
    expected=compute_composite_hitter({**tools,'speed':65,'steal':55,'stl_rt':60},context.weights['hitter']['COF'],
                                     {'OFR':70,'OFE':60,'OFA':65},DEFENSIVE_WEIGHTS['COF_LF'],
                                     **context.hitter_kwargs('COF',age=27,level=1))
    assert vr==vl==expected
    bad,_,_=tq._add_candidate_vr_vl_def(**{**kwargs,'ofr':30,'ofe':30,'ofa':30})
    assert bad<vr
