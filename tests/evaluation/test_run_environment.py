import copy
import math

import pytest

from statsplusplus.evaluation.run_environment import align_batting_weights, prime_environment_context, RatingContext, load_rating_context


def fixture_weights():
    return {'hitter':{'CF':{'contact':.2,'gap':.2,'power':.2,'eye':.2,'speed':.05,'defense':.15}},
            'pitcher':{'SP':{'stuff':.4,'movement':.3,'control':.3}},
            'run_space':{'tool_woba_fit':[-.04,.003,.001,.002,.001]},
            'recombination':{'CF':{'offense':.8,'defense':.15,'baserunning':.05}}}


def test_alignment_uses_active_fit_without_reweighting_running_defense_or_pitchers():
    weights=fixture_weights();before=copy.deepcopy(weights);result=align_batting_weights(weights)
    assert result['batting_index_shares']==pytest.approx({'contact':3/7,'gap':1/7,'power':2/7,'eye':1/7})
    assert sum(result['hitter']['CF'].values())==pytest.approx(1)
    assert result['hitter']['CF']['speed']==.05 and result['hitter']['CF']['defense']==.15
    assert result['run_space']==before['run_space'] and result['pitcher']==before['pitcher']
    assert result['recombination']==before['recombination'] and weights==before
    assert align_batting_weights(result)==result


@pytest.mark.parametrize('fit',[None,[],[0,1,1,1],[0,-1,1,1,1],[0,1,0,0,0],[0,math.nan,1,1,1]])
def test_unusable_fit_does_not_manufacture_a_weight_profile(fit):
    weights=fixture_weights();weights['run_space']['tool_woba_fit']=fit
    result=align_batting_weights(weights)
    assert result['hitter']==weights['hitter']
    assert 'batting_index_shares' not in result


def historical():
    return {str(y):{'rpg':4,'hr_pa':.02,'bb_pa':.09,'k_pa':.12,'bip_pa':.75} for y in range(1956,1971)}


def test_prime_years_depend_on_age_not_a_fixed_ten_year_wait():
    hs=prime_environment_context(17,1956,historical())
    college=prime_environment_context(22,1956,historical())
    assert (hs['first_year'],hs['last_year'])==(1965,1969)
    assert (college['first_year'],college['last_year'])==(1960,1964)
    assert hs['indices']['rpg']==1 and hs['covered_seasons']==5


def test_missing_future_years_are_explicit_and_not_filled_with_a_worst_year():
    p=prime_environment_context(15,1956,historical())
    assert p['covered_seasons']==4 and p['requested_seasons']==5
    assert p['last_year']==1971
    assert prime_environment_context(26,1956,historical()) is None
    assert prime_environment_context(None,1956,historical()) is None
    assert prime_environment_context(17,1971,historical()) is None


def test_pro_and_prospect_use_same_calibration_without_giving_young_pros_neutral_defense():
    w=fixture_weights();ctx=RatingContext(w,{'model':'kept'},True)
    pro=ctx.hitter_kwargs('RF',age=22,level='1')
    minor=ctx.hitter_kwargs('RF',age=22,level='2')
    assert pro['bucket']==minor['bucket']=='COF'
    assert pro['run_space'] is w['run_space'] and pro['positional_models']=={'model':'kept'}
    assert not pro['neutral_position'] and minor['neutral_position']
    assert not ctx.hitter_kwargs('SS',age=26,level=2)['neutral_position']
    assert not ctx.hitter_kwargs('SS',age=None,level=None)['neutral_position']


def test_context_adoption_is_ppl_only_and_does_not_mutate_weights(tmp_path):
    w=fixture_weights();before=copy.deepcopy(w)
    assert load_rating_context(tmp_path/'ppl',w).enabled
    other=load_rating_context(tmp_path/'other',w)
    assert not other.enabled and other.hitter_kwargs('CF',age=17,level=2)=={}
    assert w==before


def test_split_context_matches_batch_run_space_formula_and_potential_model():
    from statsplusplus.evaluation.composite import compute_composite_hitter
    from statsplusplus.evaluation.ceiling import compute_true_ceiling
    from statsplusplus.evaluation.constants import DEFENSIVE_WEIGHTS
    w=align_batting_weights(fixture_weights())
    w['run_space'].update({'lg_woba':.32,'woba_scale':1.29,
                          'comp_mapping':{'slope':.4,'target_center':50,'global_center':0,'global_center_mode':True}})
    tools={'contact':65,'gap':50,'power':60,'eye':70,'speed':65,'steal':55,'stl_rt':60}
    defense={'OFR':70,'OFE':60,'OFA':65};dw=DEFENSIVE_WEIGHTS['CF']
    ctx=RatingContext(w,{},True);kwargs=ctx.hitter_kwargs('CF',age=27,level=1)
    a=compute_composite_hitter(tools,w['hitter']['CF'],defense,dw,**kwargs)
    b=compute_composite_hitter(tools,w['hitter']['CF'],defense,dw,
                              run_space=w['run_space'],bucket='CF',positional_models={})
    assert a==b
    potential={**tools,'contact':75,'power':70}
    assert compute_true_ceiling(potential,w['hitter']['CF'],a,defense=defense,def_weights=dw,**kwargs)>=a
