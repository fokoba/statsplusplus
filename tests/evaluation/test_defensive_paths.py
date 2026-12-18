"""PPL draft training routes: observations and preferences, not probabilities."""
import copy
import pytest
from statsplusplus.evaluation.defensive_paths import defensive_training_path, annotate_path_ranks
from statsplusplus.evaluation.defensive_paths import early_training_candidate


def test_early_focus_hides_later_trainees_but_keeps_ready_and_unknown_ages():
    assert early_training_candidate(profile(age=23))
    assert not early_training_candidate(profile(age=24))
    assert not early_training_candidate(profile(age=28))
    assert early_training_candidate(profile(age=28,current=70,potential=70,range_rating=70))
    assert early_training_candidate(profile(age=None))
    assert not early_training_candidate(None)


def profile(pos='CF',**kw):
    args=dict(age=17,current=35,potential=55,range_rating=65,error=60,arm=55,dp=55,has_experience=True,throws='R')
    args.update(kw)
    return defensive_training_path(pos,**args)


@pytest.mark.parametrize('pos',['CF','SS'])
def test_young_premium_position_foundation_is_not_lost_to_easier_grades(pos):
    p=profile(pos)
    assert p['primary'] and p['tier']=='Stronger foundation'
    assert p['runway']==7 and not p['ready_now']
    assert 'not successes' in p['explanation'] and 'Not a success probability' in p['explanation']


def test_age_and_range_have_separate_monotonic_effects():
    assert profile(age=17)['score']>profile(age=21)['score']
    assert profile(range_rating=65)['score']>profile(range_rating=60)['score']>profile(range_rating=55)['score']
    assert profile(potential=55)['score']>profile(potential=50)['score']


def test_youth_does_not_promote_low_range_to_ready():
    r=profile('SS',age=17,current=70,potential=70,range_rating=65)
    assert not r['ready_now'] and r['range_gap']==5
    assert r['readiness']=='Not target-ready'


def test_cf_borderline_exception_is_not_ss_readiness():
    assert profile('CF',age=28,current=60,potential=60,range_rating=70)['borderline_now']
    assert not profile('CF',age=28,current=60,potential=60,range_rating=70)['ready_now']
    ss=profile('SS',current=60,potential=60,range_rating=70)
    assert not ss['borderline_now'] and not ss['ready_now']


@pytest.mark.parametrize('pos,target',[('CF',65),('SS',70)])
def test_readiness_uses_current_grade_not_trained_grade(pos,target):
    assert profile(pos,current=target,potential=target,range_rating=70)['ready_now']
    r=profile(pos,current=35,potential=target,range_rating=70)
    assert not r['ready_now'] and r['position_gap']==0 and r['range_gap']==0
    assert any('experience still needed' in f for f in r['flags'])


def test_longer_shots_do_not_fill_the_primary_shortlist():
    p=profile(potential=45,range_rating=55)
    assert p['speculative'] and not p['primary']
    assert not profile(potential=20,range_rating=40)['primary']
    assert not profile(age=22,potential=40,range_rating=55)['speculative']


def test_young_45_range60_path_is_identified_without_guaranteeing_gains():
    for pos in ['CF','SS']:
        r=profile(pos,potential=45,range_rating=60)
        assert r['primary'] and r['tier']=='Young project'
        assert r['position_gap']==(20 if pos=='CF' else 25) and r['range_gap']==10
        assert not r['ready_now']


def test_left_handed_thrower_cannot_be_a_shortstop_but_can_play_cf():
    assert profile('SS',throws='L') is None
    assert profile('CF',throws='L')['primary']


def test_missing_throwing_hand_does_not_claim_ss_viability():
    r=profile('SS',throws=None)
    assert not r['primary'] and 'Confirm throwing hand' in r['flags']


def test_missing_range_cannot_create_a_range_led_path():
    assert profile(range_rating=None) is None
    assert profile(range_rating=0) is None


@pytest.mark.parametrize('potential',[None,0])
def test_unreported_position_potential_does_not_hide_elite_range(potential):
    p=profile(current=0,potential=potential,range_rating=80,age=21)
    assert p['primary'] and p['tier']=='Range-led lead'
    assert p['trained'] is None and p['score'] is None and p['position_gap'] is None
    assert not p['ready_now']
    assert any('potential unreported' in f for f in p['flags'])


def test_high_range_ss_with_low_known_position_grade_is_a_visible_lead():
    p=profile('SS',age=21,current=40,potential=45,range_rating=75,error=35)
    assert p['primary'] and p['tier']=='Range-led lead'
    assert 'Error rating also needs improvement' in p['flags']


def test_pitcher_conversion_with_blank_current_position_and_hidden_potential():
    p=profile(current=0,potential=80,range_rating=80,has_experience=False,
              is_pitcher=True,bat_potential=25)
    assert p['primary'] and p['conversion'] and p['trained']==80
    assert not p['ready_now'] and p['needs_experience']
    assert any('batting potential 25' in f for f in p['flags'])


def test_range_led_discovery_rank_does_not_bury_unreported_position_grade():
    rows=[{'pid':1,'age':17,'defensive_paths':{'CF':profile()}},
          {'pid':2,'age':21,'defensive_paths':{'CF':profile(age=21,current=0,potential=None,range_rating=80)}}]
    annotate_path_ranks(rows)
    assert rows[1]['defensive_paths']['CF']['rank']==1


def test_supporting_tools_and_training_eligibility_are_visible():
    p=profile(current=0,arm=35,error=30,has_experience=False)
    assert p['current'] is None and p['needs_experience']
    assert any('confirm lab eligibility' in f for f in p['flags'])
    assert 'Arm also needs improvement' in p['flags']
    assert 'Error rating also needs improvement' in p['flags']


def test_unknown_age_or_supporting_tools_cannot_manufacture_a_complete_score():
    assert profile(age=None)['score'] is None
    assert profile(error=None)['score'] is None
    assert profile('SS',dp=None)['score'] is None


def test_runway_counts_years_without_extrapolating_success_or_unbounded_youth_bonus():
    assert profile(age=16)['runway']==8
    assert profile(age=16)['score']==profile(age=17)['score']
    assert profile(age=24)['runway']==0


def test_path_ranks_are_deterministic_without_changing_fv_buckets_or_rounds():
    rows=[{'pid':1,'age':21,'fv':55,'bucket':'COF','model_round':2,'defensive_paths':{'CF':profile(age=21)}},
          {'pid':2,'age':17,'fv':35,'bucket':'COF','model_round':5,'defensive_paths':{'CF':profile(age=17)}}]
    before=copy.deepcopy(rows)
    annotate_path_ranks(rows)
    assert rows[1]['defensive_paths']['CF']['rank']==1
    for old,new in zip(before,rows):
        assert (old['fv'],old['bucket'],old['model_round'])==(new['fv'],new['bucket'],new['model_round'])
