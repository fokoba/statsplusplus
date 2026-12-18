import itertools
import pytest

from statsplusplus.evaluation.personality import (
    KNOWN_TYPES, NEGATIVE_TYPES, POSITIVE_TYPES, personality_type_info,
    infer_personality_type, development_flags, trait_grade,
)


@pytest.mark.parametrize('ptype',sorted(KNOWN_TYPES))
def test_confirmed_type_always_overrides_inference(ptype):
    p=personality_type_info(ptype,'L','L','L','H','L','L')
    assert p['label']==ptype and p['source']=='confirmed'
    assert p['class']==('neg' if ptype in NEGATIVE_TYPES else 'pos' if ptype in POSITIVE_TYPES else 'neutral')
    assert p['selection_concern']  # separate low work ethic/IQ screening


@pytest.mark.parametrize('field',['lead','loy','greed'])
def test_single_leadership_loyalty_or_ambition_never_excludes(field):
    args=dict(wrk_ethic='N',lead='N',loy='N',greed='N',intel='N',adaptability='N')
    args[field]='H' if field=='greed' else 'L'
    p=personality_type_info('Unknown',**args)
    assert p['class']=='unknown' and not p['selection_concern']


def test_rienstra_negative_family_does_not_get_cancelled_by_high_iq():
    p=personality_type_info('Unknown','N','L','L','H','H','N')
    assert p['label']=='Negative risk — Selfish possible'
    assert p['source']=='inferred' and p['selection_concern']
    assert p['confirmed_type'] is None and p['support']['negative']==60
    assert '38/44' in p['evidence'] and '13/16' in p['evidence']
    assert development_flags('N','H','N')==(True,False)


def test_negative_overlap_and_family_evidence_are_explicit():
    p=personality_type_info('Unknown','L','L','L','H','N','N')
    assert p['possible_type']=='Disruptive' and p['support']==dict(exact=14,total=25,negative=23,league='PPL',as_of='1956-03-23')
    p=personality_type_info('Unknown','L','L','L','H','L','L')
    assert p['possible_type']=='Unmotivated'
    assert 'High confidence' not in p['label']


def test_captain_is_tentative_and_sparkplug_is_inferred_not_confirmed():
    p=personality_type_info('Unknown','H','H','N','N','N','N')
    assert p['label']=='Possible Captain (tentative)' and p['class']=='neutral'
    assert not p['selection_concern'] and p['source']=='inferred'
    p=personality_type_info('Unknown','H','N','N','N','N','H')
    assert p['label']=='Likely Sparkplug (inferred)' and p['class']=='pos'


def test_missing_traits_never_supply_normal_conditions():
    assert trait_grade(None) is None and trait_grade('U') is None
    assert infer_personality_type('H','N','N',None,'N','H') is None
    assert infer_personality_type('H','H','N','N','N',None) is None
    assert personality_type_info('Never Scouted')['source']=='unscouted'
    assert personality_type_info('Unknown')['source']=='unknown'


def test_no_unsupported_archetypes_or_two_trait_unmotivated_rule():
    assert infer_personality_type('L','N','N','N','N','L') is None
    for values in itertools.product('HNL',repeat=6):
        p=infer_personality_type(*values)
        assert p is None or p['possible_type'] not in ('Humble','Outspoken','Fan Fav','Prankster')


def test_shared_web_and_custom_upload_wrappers_agree_for_all_trait_profiles():
    import team_queries as web
    import custom_upload as upload
    for values in itertools.product('HNL',repeat=6):
        expected=personality_type_info('Unknown',*values)
        assert web._personality_type_info('Unknown',*values)==expected
        assert upload._personality_type_class('Unknown',*values)==expected['class']
        we,lead,loy,greed,iq,ad=values
        bundle=web._personality_fields(iq,we,lead,loy,greed,ad,'Unknown')
        assert bundle['personality_filter_concern']==expected['selection_concern']
        assert bundle['personality_evidence']==expected['evidence']


def test_individual_leadership_note_does_not_reduce_combined_confidence():
    import team_queries as web
    p=web._personality_fields('N','N','L','N','N','N','Unknown')
    assert 'Low Leadership' in p['concerns']
    assert web.confidence_tier('Low','VH',p['personality_type_class']=='neg',p['dev_bad'])['score']==100
    p=web._personality_fields('L','N','N','N','N','N','Normal')
    assert p['personality_type_class']=='neutral' and p['dev_bad']
    assert web.confidence_tier('Low','VH',False,p['dev_bad'])['reasons']==['Development trait flag (-15)']


def test_custom_upload_displays_positive_inference_and_preserves_missing_traits(tmp_path):
    import json
    from custom_upload import evaluate_row
    ld=tmp_path/'ppl';(ld/'config').mkdir(parents=True)
    (ld/'config/league_settings.json').write_text(json.dumps({'ratings_scale':'20-80'}))
    base={'ID':'1','Name':'Test','POS':'LF','Age':'20','CON':'50','GAP':'50','POW':'50','EYE':'50','Type':'Unknown','WE':'H','AD':'H'}
    unknown=evaluate_row(base,league_dir=ld)
    spark=evaluate_row({**base,'FIN':'N'},league_dir=ld)
    assert unknown['personality_type']=='Unknown' and unknown['personality_class']=='unknown'
    assert spark['personality_type']=='Likely Sparkplug (inferred)' and spark['personality_class']=='pos'
    assert spark['personality_evidence'] and not spark['personality_filter_concern']
    # Only personality metadata/filtering changes; no archetype value bonus.
    for key in ('composite_score','true_ceiling','fv','surplus'):
        assert unknown[key]==spark[key]


def test_international_plan_recognizes_new_negative_family_labels():
    from international_queries import _excluded_type
    p=personality_type_info('Unknown','N','L','L','H','H','N')
    assert _excluded_type({'personality':{'type':p['label']}},['Selfish'])=='Selfish'


def test_international_scout_disagreement_does_not_manufacture_normal_ambition():
    from international_queries import personality_summary
    reports=[dict(acc='VH',raw_type='Unknown',traits=dict(wrk_ethic='H',adaptability='H',greed=g)) for g in ('H','L')]
    p=personality_summary(reports)
    assert p['traits']['greed'] is None
    assert p['type']=='Unknown' and p['type_class']=='unknown'
