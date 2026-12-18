import copy
import pytest

from statsplusplus.evaluation.position_eligibility import build_position_eligibility


def evaluate(**values):
    return build_position_eligibility(values, age=17, throws='R')


def test_cracco_style_pitcher_without_position_experience_is_not_missed():
    p=build_position_eligibility({'cf':0,'pot_cf':80,'ofr':80,'ofe':65,'ofa':65,
                                 'pot_cntct':30,'pot_gap':25,'pot_pow':20,'pot_eye':20},
                                age=22,throws='R',is_pitcher=True)
    assert p['conversion'] and p['experience_positions']==['CF']
    assert p['current_positions']==[] and p['positions']['CF']['current'] is None
    assert p['bat_potential_tools']['cntct']==30


def test_current_cracco_is_ready_without_reaching_every_point_of_potential():
    p=evaluate(cf=75,pot_cf=80,ofr=80,ofe=65,ofa=65)
    assert p['current_positions']==['CF']
    assert not any('experience still needed' in n for n in p['positions']['CF']['notes'])


@pytest.mark.parametrize('pos,field,range_field,target',[('CF','cf','ofr',65),('SS','ss','ifr',70)])
def test_premium_readiness_requires_current_position_and_range(pos,field,range_field,target):
    p=evaluate(**{field:target,'pot_'+field:target,range_field:65,'ofe':60,'ofa':60,'ife':60,'ifa':60,'tdp':60})
    assert pos not in p['current_positions'] and p['positions'][pos]['state']=='training'
    p=evaluate(**{field:target,'pot_'+field:target,range_field:70})
    assert pos in p['current_positions']


@pytest.mark.parametrize('pos,field',[('1B','first_b'),('2B','second_b'),('3B','third_b'),('LF','lf'),('RF','rf')])
def test_other_positions_retain_65_grade_screening_target(pos,field):
    assert pos in evaluate(**{field:65,'pot_'+field:70})['current_positions']
    assert pos in evaluate(**{field:35,'pot_'+field:65})['experience_positions']
    assert pos not in evaluate(**{field:60,'pot_'+field:60})['discovery_positions']


def test_unknown_potential_is_a_scouting_lead_not_an_invented_grade():
    p=evaluate(cf=0,pot_cf=0,ofr=80,ofe=60,ofa=60)
    d=p['positions']['CF']
    assert d['state']=='scouting' and d['potential'] is None
    assert p['scouting_positions']==['CF']
    assert 'CF' not in p['current_positions'] and 'CF' not in p['experience_positions']


def test_unreported_range_cannot_confirm_readiness_or_be_treated_as_bad_range():
    p=evaluate(cf=80,pot_cf=80)
    assert p['positions']['CF']['state']=='unknown'
    assert 'CF' not in p['current_positions']


def test_left_handed_thrower_keeps_outfield_and_first_base_but_not_ss():
    p=build_position_eligibility({'ss':80,'pot_ss':80,'ifr':80,'cf':75,'pot_cf':80,
                                 'ofr':80,'first_b':70,'pot_first_b':70}, age=22,throws='L')
    assert p['positions']['SS']['state']=='ineligible'
    assert set(p['current_positions'])=={'CF','1B'}


def test_unknown_throwing_hand_does_not_confirm_shortstop():
    p=build_position_eligibility({'ss':80,'pot_ss':80,'ifr':80}, age=22,throws=None)
    assert p['positions']['SS']['state']=='verify_hand'


def test_experience_route_does_not_assume_lab_improvements():
    p=evaluate(ss=35,pot_ss=70,ifr=70,ife=60,ifa=60,tdp=60)
    assert p['positions']['SS']['state']=='experience'
    assert p['training_positions']==[]
    assert p['positions']['SS']['range_gap']==0


def test_low_positional_grade_with_high_range_is_visible_with_constraints():
    p=evaluate(ss=40,pot_ss=45,ifr=75,ife=35,ifa=50,tdp=45)
    assert p['training_positions']==['SS']
    assert any('Error rating' in n for n in p['positions']['SS']['notes'])


def test_multiple_eligible_positions_are_never_reduced_to_highest_raw_grade():
    raw={'cf':70,'pot_cf':70,'ofr':70,'lf':80,'pot_lf':80,'rf':80,'pot_rf':80}
    before=copy.deepcopy(raw);p=evaluate(**raw)
    assert set(p['current_positions'])=={'CF','LF','RF'}
    assert raw==before and 'bucket' not in p and 'surplus' not in p


def test_borderline_cf_is_not_strict_ready_or_ss_eligibility():
    p=evaluate(cf=60,pot_cf=60,ofr=70,ss=60,pot_ss=60,ifr=70)
    assert p['borderline_positions']==['CF'] and p['current_positions']==[]
    assert p['positions']['SS']['state']=='training'


def test_catcher_elite_readiness_needs_all_current_tools_and_experience():
    tools={'c_blk':65,'c_frm':70,'c_arm':65}
    assert 'C' in evaluate(c=70,pot_c=70,**tools)['current_positions']
    p=evaluate(c=35,pot_c=70,**tools)
    assert p['experience_positions']==['C']
    assert p['positions']['C']['tool_gaps']=={'blocking':0,'framing':0,'arm':0}
    p=evaluate(c=70,pot_c=70,c_blk=65,c_frm=65,c_arm=65)
    assert p['training_positions']==['C'] and p['current_positions']==[]
    assert p['positions']['C']['tool_gaps']['framing']==5


def test_catcher_unreported_tools_cannot_be_confirmed_elite():
    p=evaluate(c=80,pot_c=80,c_blk=70,c_arm=70)
    assert p['positions']['C']['state']=='unknown'
    assert not p['current_positions']


def test_hidden_catcher_tools_create_scouting_and_pitcher_conversion_paths():
    p=build_position_eligibility({'c':0,'pot_c':0,'c_blk':65,'c_frm':70,'c_arm':65},
                                age=17,throws='R',is_pitcher=True)
    assert p['scouting_positions']==['C'] and p['conversion']
    assert p['positions']['C']['foundation']>60
    assert any('lab eligibility' in n for n in p['positions']['C']['notes'])
    assert 'C' not in p['current_positions']


def test_catcher_left_thrower_and_unknown_hand_never_confirm_readiness():
    raw={'c':80,'pot_c':80,'c_blk':80,'c_frm':80,'c_arm':80}
    assert build_position_eligibility(raw,age=17,throws='L')['positions']['C']['state']=='ineligible'
    assert build_position_eligibility(raw,age=17)['positions']['C']['state']=='verify_hand'
