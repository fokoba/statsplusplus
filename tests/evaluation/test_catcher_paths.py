"""Catcher discovery must not turn training opportunity into promised ability."""
import copy
import pytest
from statsplusplus.evaluation.defensive_paths import defensive_training_path, annotate_path_ranks


def catcher(**kw):
    args=dict(age=17,current=35,potential=55,blocking=55,framing=55,arm=50,
              throws='R',has_experience=True)
    args.update(kw)
    return defensive_training_path('C',**args)


def test_balanced_foundations_are_primary_without_claiming_elite_readiness():
    p=catcher()
    assert p['primary'] and not p['ready_now'] and not p['speculative']
    assert p['tool_gaps']=={'blocking':10,'framing':15,'arm':15}
    assert p['position_gap']==15 and p['runway']==7
    assert 'not guaranteed successes or +5 gains' in p['explanation']


def test_exceptional_framing_with_sufficient_blocking_and_arm_is_not_lost():
    p=catcher(blocking=50,framing=70,arm=55)
    assert p['primary'] and p['tool_gaps']['blocking']==15
    assert not catcher(blocking=45,framing=80,arm=80)['primary']


@pytest.mark.parametrize('tool',['blocking','framing','arm'])
def test_every_tool_must_meet_elite_target(tool):
    args={'current':70,'potential':70,'blocking':65,'framing':70,'arm':65}
    assert catcher(**args)['ready_now']
    args[tool]-=5
    assert not catcher(**args)['ready_now']


def test_positional_potential_and_youth_do_not_substitute_for_current_readiness():
    p=catcher(current=0,potential=80,blocking=70,framing=80,arm=70,has_experience=False)
    assert p['primary'] and not p['ready_now'] and p['needs_experience']
    assert any('C reps needed' in s for s in p['flags'])


def test_pitcher_or_blank_position_does_not_hide_catcher_foundation():
    p=catcher(current=0,potential=0,blocking=65,framing=70,arm=65,
              is_pitcher=True,has_experience=False,bat_potential=25)
    assert p['primary'] and p['trained'] is None and p['score'] is None
    assert p['position_gap'] is None and p['conversion']
    assert any('batting potential 25' in s for s in p['flags'])


@pytest.mark.parametrize('tool',['blocking','framing','arm'])
@pytest.mark.parametrize('missing',[None,0,float('nan')])
def test_missing_tool_is_unknown_not_an_invented_skill(tool,missing):
    assert catcher(**{tool:missing}) is None


def test_arm_cannot_rescue_noncatcher_blocking_and_framing():
    p=catcher(blocking=20,framing=20,arm=80,potential=70)
    assert not p['primary'] and not p['speculative'] and not p['ready_now']


def test_optional_young_projects_are_separate_from_main_shortlist():
    p=catcher(blocking=50,framing=50,arm=40)
    assert p['speculative'] and not p['primary']
    assert not catcher(age=21,blocking=50,framing=50,arm=40)['speculative']


def test_left_thrower_excluded_unknown_hand_flagged():
    assert catcher(throws='L') is None
    p=catcher(throws=None)
    assert not p['primary'] and not p['ready_now']
    assert 'Confirm throwing hand' in p['flags']


def test_runway_and_potential_improve_fit_but_do_not_assume_success():
    assert catcher(age=17)['score']>catcher(age=22)['score']
    assert catcher(age=16)['score']==catcher(age=17)['score']
    assert catcher(potential=60)['score']>catcher(potential=55)['score']
    assert catcher(age=24)['runway']==0
    assert catcher(age=None)['score'] is None


def test_catcher_rank_sorts_actual_foundation_first_preserving_value_and_inputs():
    rows=[{'pid':1,'age':17,'fv':55,'surplus':.2,'bucket':'COF','defensive_paths':{'C':catcher()}},
          {'pid':2,'age':21,'fv':35,'surplus':.1,'bucket':'RP',
           'defensive_paths':{'C':catcher(age=21,current=0,potential=0,blocking=65,framing=70,arm=65)}}]
    before=copy.deepcopy(rows)
    annotate_path_ranks(rows)
    assert rows[1]['defensive_paths']['C']['rank']==1
    for old,new in zip(before,rows):
        assert {k:v for k,v in old.items() if k!='defensive_paths'}=={k:v for k,v in new.items() if k!='defensive_paths'}
        assert old['defensive_paths']['C']=={k:v for k,v in new['defensive_paths']['C'].items() if k!='rank'}
