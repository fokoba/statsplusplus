"""Park factors must remain event-specific, not fabricated financial returns."""
import pytest
from statsplusplus.evaluation.park_fit import describe_home_park_effects, compute_batter_park_fit

PARK = dict(park='Connie Mack Stadium', avg=.999, avg_l=1.001, avg_r=.999,
            hr=.964, hr_l=.757, hr_r=1.076, doubles=.996, triples=.973, overall=.982)


def test_lefty_and_righty_show_actual_hr_factors_not_surplus_multipliers():
    left = describe_home_park_effects(PARK, 'L')
    right = describe_home_park_effects(PARK, 'R')
    assert left['hr_pct'] == pytest.approx(-24.3)
    assert left['label'] == '−24.3%' and left['class'] == 'neg'
    assert right['hr_pct'] == pytest.approx(7.6)
    assert right['label'] == '+7.6%' and right['class'] == 'pos'
    assert 'AVG +0.1%' in left['tooltip']
    assert '2B −0.4%' in left['tooltip'] and '3B −2.7%' in left['tooltip']
    assert 'not a season-wide' in left['tooltip']


def test_average_tool_fit_zero_does_not_mean_neutral_park_effect():
    tools=dict(contact=50, gap=50, power=50)
    assert compute_batter_park_fit(tools,'L',dict(contact=.4,gap=.2,power=.4),PARK)==0
    assert describe_home_park_effects(PARK,'L')['hr_pct'] < 0


def test_switch_hitter_does_not_invent_equal_batting_side_usage():
    effects=describe_home_park_effects(PARK,'S')
    assert effects['label']=='L −24.3% / R +7.6%'
    assert effects['hr_pct'] is None and effects['class']==''
    assert 'actual switch-hitter usage is unknown' in effects['tooltip']


def test_pitcher_effect_uses_opponent_batting_mix_not_pitcher_hand():
    left=describe_home_park_effects(PARK,'L',is_pitcher=True)
    right=describe_home_park_effects(PARK,'R',is_pitcher=True)
    assert left==right
    assert left['hr_pct']==pytest.approx(-3.6)
    assert left['label']=='allowed −3.6%' and left['class']=='pos'
    assert 'batter-handedness mix is unknown' in left['tooltip']
    assert describe_home_park_effects(dict(PARK,hr=1.10),is_pitcher=True)['class']=='neg'


def test_missing_and_neutral_factors():
    assert describe_home_park_effects(None) is None
    assert describe_home_park_effects({}) is None
    assert describe_home_park_effects({'avg':1}) is None
    neutral=describe_home_park_effects(dict(PARK,hr=1,hr_l=1),'L')
    assert neutral['hr_pct']==0 and neutral['label']=='0.0%' and neutral['class']==''
    # A partial profile falls back to park-wide factors for unknown splits.
    assert describe_home_park_effects({'hr':1.05},'L')['hr_pct']==pytest.approx(5)
