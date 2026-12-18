"""Shared, DB-free personality screening, separate from talent valuation.

Evidence: 1,353 active PPL players with a confirmed type and all six traits,
game date 1956-03-23. These are cross-sectional match counts, not probabilities
of future personality changes, talent spikes or lab success. Sparse subgroup
checks do not justify high-confidence exact-type predictions.
"""
POSITIVE_TYPES = frozenset({'Fan Fav','Sparkplug','Captain','Humble','Prankster'})
NEGATIVE_TYPES = frozenset({'Selfish','Outspoken','Unmotivated','Disruptive'})
KNOWN_TYPES = POSITIVE_TYPES | NEGATIVE_TYPES | {'Normal'}
_TYPE_NAMES = {name.casefold():name for name in KNOWN_TYPES}

TRAIT_NOTES = {
    'wrk_ethic': {'H':('buff','Hard Worker'),'L':('concern','Low Work Ethic')},
    'int_': {'H':('buff','High IQ'),'L':('concern','Low IQ')},
    'lead': {'H':('buff','Leader'),'L':('concern','Low Leadership')},
    'loy': {'H':('buff','Loyal'),'L':('concern','Low Loyalty')},
    'greed': {'H':('concern','Greedy'),'L':('buff','Not Greedy')},
    'adaptability': {'H':('buff','Adaptable'),'L':('concern','Low Adaptability')},
}


def trait_grade(value):
    """Normalize reported H/N/L grades; absent/unrecognized is never Normal."""
    return {'H':'H','HIGH':'H','N':'N','NORMAL':'N','AVERAGE':'N','L':'L','LOW':'L'}.get(
        str(value).strip().upper()) if value is not None else None


def trait_notes(wrk_ethic, intel, lead, loy, greed, adaptability):
    buffs, concerns = [], []
    for key,value in zip(('wrk_ethic','int_','lead','loy','greed','adaptability'),
                         (wrk_ethic,intel,lead,loy,greed,adaptability)):
        note = TRAIT_NOTES[key].get(trait_grade(value))
        if note:
            (buffs if note[0]=='buff' else concerns).append(note[1])
    return buffs, concerns


def development_flags(wrk_ethic, intel, adaptability):
    values = tuple(map(trait_grade,(wrk_ethic,intel,adaptability)))
    return 'H' in values, 'L' in values


def infer_personality_type(wrk_ethic, lead, loy, greed, intel=None, adaptability=None):
    we,ld,ly,fi,iq,ad = map(trait_grade,(wrk_ethic,lead,loy,greed,intel,adaptability))
    # Overlap precedence is deliberate: low-WE negative combinations come
    # before the selfish-family rule. Positive traits never cancel a match.
    rule = None
    if we=='L' and iq=='L' and ad=='L':
        rule = ('Unmotivated','neg',22,26,24,
                'Low work ethic + low intelligence + low adaptability')
    elif we=='L' and ld=='L' and ly=='L':
        rule = ('Disruptive','neg',14,25,23,
                'Low work ethic + low leadership + low loyalty')
    elif ld=='L' and ly=='L' and fi=='H':
        rule = ('Selfish','neg',45,67,60,
                'Low leadership + low loyalty + high financial ambition')
    elif we=='H' and fi=='N' and ad=='H':
        rule = ('Sparkplug','pos',68,99,None,
                'High work ethic + normal financial ambition + high adaptability')
    elif we=='H' and ld=='H' and ad=='N':
        rule = ('Captain','neutral',25,45,None,
                'High work ethic + high leadership + normal adaptability')
    if rule is None:
        return None
    target,kind,exact,n,negative,conditions = rule
    if kind=='neg':
        label = f'Negative risk — {target} possible'
        evidence = f'{conditions}. PPL: {negative}/{n} matches had a negative archetype; {exact}/{n} were specifically {target}.'
    elif target=='Captain':
        label = 'Possible Captain (tentative)'
        evidence = f'{conditions}. PPL: {exact}/{n} matches were Captain. Tentative only; no automatic positive highlight.'
    else:
        label = f'Likely {target} (inferred)'
        evidence = f'{conditions}. PPL: {exact}/{n} matches were {target}.'
    if target=='Selfish' and we=='N':
        evidence += ' With normal work ethic: 38/44 were Selfish; 13/16 in the held-out subset.'
    evidence += ' Observed trait association, not a confirmed game type or a prediction of future talent changes.'
    return dict(label=label, **{'class':kind}, source='inferred', possible_type=target,
                confirmed_type=None, evidence=evidence,
                support=dict(exact=exact,total=n,negative=negative,league='PPL',as_of='1956-03-23'))


def personality_type_info(ptype, wrk_ethic=None, lead=None, loy=None, greed=None, intel=None, adaptability=None):
    raw = str(ptype).strip() if ptype is not None else ''
    confirmed = _TYPE_NAMES.get(raw.casefold())
    if confirmed:
        kind = 'neg' if confirmed in NEGATIVE_TYPES else 'pos' if confirmed in POSITIVE_TYPES else 'neutral'
        result = dict(label=confirmed, **{'class':kind}, source='confirmed', confirmed_type=confirmed,
                      possible_type=None, support=None,
                      evidence='Confirmed OOTP type. Trait inference does not replace the report. Development traits are assessed separately.')
    else:
        result = infer_personality_type(wrk_ethic,lead,loy,greed,intel,adaptability)
        if result is None:
            unscouted = raw.casefold() in ('','never scouted','unscouted','unreported','-')
            result = dict(label='Never Scouted' if unscouted else raw or 'Unknown',
                          **{'class':'unscouted' if unscouted else 'unknown'},
                          source='unscouted' if unscouted else 'unknown',
                          confirmed_type=None,possible_type=None,support=None,
                          evidence='No confirmed type or supported trait combination. Unknown is not evidence of a bad personality.')
    # Selection policy matches the existing draft's strict development flags.
    # Leadership/loyalty/ambition alone are informational, never exclusions.
    reasons = []
    if result['class']=='neg':
        reasons.append('Confirmed negative personality' if result['source']=='confirmed' else 'Supported negative-personality trait combination')
    if trait_grade(wrk_ethic)=='L': reasons.append('Low work ethic — development flag')
    if trait_grade(intel)=='L': reasons.append('Low intelligence — development flag')
    result.update(selection_concern=bool(reasons),selection_reasons=reasons)
    return result
