"""PPL defensive training discovery, separate from player valuation.

Fit scores are transparent scouting heuristics, not calibrated probabilities.
Position potential means the grade with experience on today's tools; lab gains
are additional uncertain improvements, never assumed in current readiness.
"""
from __future__ import annotations

from math import isfinite

# A conservative youth-focus filter, not an OOTP eligibility or success cutoff.
EARLY_TRAINING_HORIZON = 24


def early_training_candidate(path):
    """Keep ready defenders and unknown ages; older trainees are opt-in."""
    return bool(path and (path['ready_now'] or path.get('runway') is None or path['runway']>0))

PATHS = {
    'C': {'target': 70, 'blocking_target': 65, 'framing_target': 70, 'arm_target': 65,
          'tool_weights': {'framing': .45, 'blocking': .35, 'arm': .20}},
    'CF': {'target': 65, 'ideal': 70, 'range_name': 'OFR',
           'weights': {'position': .35, 'range': .50, 'runway': .10, 'error': .03, 'arm': .02}},
    'SS': {'target': 70, 'ideal': 70, 'range_name': 'IFR',
           'weights': {'position': .35, 'range': .50, 'runway': .10, 'error': .02, 'arm': .02, 'dp': .01}},
}


def _grade(value):
    if value is None:
        return None
    try:
        value = float(value)
    except (TypeError, ValueError):
        return None
    return min(80.0, max(20.0, value)) if isfinite(value) and value > 0 else None


def defensive_training_path(position, *, age, current, potential, range_rating=None,
                            error=None, arm=None, dp=None, has_experience=False, throws=None,
                            is_pitcher=False, bat_potential=None, blocking=None, framing=None):
    """Describe the route to PPL targets without changing an evaluation bucket.

    Range opens discovery even when the position has no reported grade.
    Actual exported positional potential is retained; an unknown grade is
    never replaced with an inferred one. Listed pitchers are not excluded.
    """
    if position == 'C':
        return catcher_training_path(age=age, current=current, potential=potential,
            blocking=blocking, framing=framing, arm=arm, has_experience=has_experience,
            throws=throws, is_pitcher=is_pitcher, bat_potential=bat_potential)
    cfg = PATHS[position]
    cur, pot, rng, err, arm, dp = map(_grade, (current, potential, range_rating, error, arm, dp))
    if rng is None:
        return None  # insufficient scouting is not evidence of incapability
    try:
        age = int(age) if age is not None else None
    except (ValueError, TypeError):
        age = None
    windows = max(0, EARLY_TRAINING_HORIZON-age) if age is not None and age >= 0 else None
    hand = str(throws or '').upper()
    if position == 'SS' and hand == 'L':
        return None
    known_hand = position != 'SS' or hand == 'R'
    young = age is not None and age <= 18
    range_lead = rng >= 65 or (young and rng >= 60 and pot is None)
    primary = known_hand and (range_lead or (pot is not None and rng >= 60 and
                               (pot >= 50 or (young and pot >= 45))))
    speculative = known_hand and not primary and (rng >= 60 or
        (position == 'CF' and age is not None and age <= 19 and rng >= 55 and
         pot is not None and pot >= 40))
    # Current readiness is a separate assessment using actual positional reps.
    ready = cur is not None and cur >= cfg['target'] and rng >= 70 and known_hand
    borderline = position == 'CF' and cur is not None and 60 <= cur < 65 and rng >= 70
    if ready:
        tier = 'Meets target now'
        primary = True
    elif borderline:
        tier = 'Borderline CF now'
        primary = True
    elif primary and pot is not None and pot >= 50:
        tier = 'Stronger foundation'
    elif primary and young and pot is not None and pot >= 45:
        tier = 'Young project'
    elif primary:
        tier = 'Range-led lead'
    elif speculative:
        tier = 'Longer shot'
    else:
        tier = 'Outside shortlist'
    components = {'position':pot, 'range':rng, 'error':err, 'arm':arm, 'dp':dp,
                  'runway':None if windows is None else windows/7*70}
    score = None
    if all(components[k] is not None for k in cfg['weights']):
        score = round(sum(w * min(100, components[k]/70*100) for k,w in cfg['weights'].items()), 1)
    flags = []
    if not has_experience:
        flags.append(('OF' if position == 'CF' else 'IF') + ' reps needed; confirm lab eligibility')
    if pot is None:
        flags.append(position + ' potential unreported; scout position before assuming fit')
    elif cur is None or cur < pot:
        flags.append(position + ' experience still needed to reach trained grade')
    if position == 'SS' and not known_hand:
        flags.append('Confirm throwing hand')
    if arm is not None and arm < 50:
        flags.append('Arm also needs improvement')
    if err is not None and err < 45:
        flags.append('Error rating also needs improvement')
    if age is None:
        flags.append('Age unavailable; runway unknown')
    if is_pitcher:
        flags.append('Pitcher conversion: batting potential ' +
                     (str(bat_potential) if bat_potential is not None else 'unreported') +
                     '; fielding tools alone do not establish a playable bat')
    now = 'Meets target now' if ready else 'Borderline CF now' if borderline else 'Not target-ready'
    position_gap = max(0,cfg['target']-pot) if pot is not None else None
    needs = (f"{position_gap:g} {position} points beyond positional potential" if position_gap is not None
             else f"{position} potential unreported; positional gap unknown")
    needs += f"; {max(0,70-rng):g} range points beyond current range"
    explanation = (f"{position}: current grade {cur if cur is not None else 'unrated'}, positional potential {pot if pot is not None else 'unreported'}, "
        f"{cfg['range_name']} {rng:g}. Target {cfg['target']}/{70}; ideal {cfg['ideal']}/70. {needs}. "
        f"Early-focus window is 24 minus age: {windows if windows is not None else 'unknown'} seasons (score credit caps at seven). "
        "Age 24 is a conservative scouting filter, not a proven optimum or a lab cutoff; older players can still improve. "
        "Planning assumes one defense-lab cycle per season; these are opportunities, not successes or a promised future grade. "
        "Discovery rank sorts range first, then fit. Fit = 50% range, 35% positional potential, 10% runway, 5% supporting tools. "
        "Missing inputs leave fit unknown. Not a success probability.")
    return {'position':position,'current':cur,'trained':pot,'range':rng,'error':err,'arm':arm,'dp':dp,
        'runway':windows,'score':score,'tier':tier,'primary':primary,'speculative':speculative,
        'ready_now':ready,'borderline_now':borderline,'readiness':now,
        'position_gap':position_gap,'range_gap':max(0,70-rng),
        'conversion':is_pitcher,'bat_potential':bat_potential,
        'needs_experience':not has_experience,'flags':flags,'explanation':explanation}


def catcher_training_path(*, age, current, potential, blocking, framing, arm,
                          has_experience=False, throws=None, is_pitcher=False, bat_potential=None):
    """Find balanced catcher foundations, including ungraded conversions.

    Targets and weights are explicit PPL scouting preferences, not calibrated
    probabilities or an assertion that lesser defenders cannot catch in MLB.
    A strong arm cannot compensate for inadequate blocking/framing gates.
    """
    cfg = PATHS['C']
    cur, pot, blk, frm, arm = map(_grade, (current, potential, blocking, framing, arm))
    hand = str(throws or '').strip().upper()
    if hand == 'L' or any(v is None for v in (blk, frm, arm)):
        return None
    try:
        age = int(age) if age is not None else None
    except (ValueError, TypeError, OverflowError):
        age = None
    if age is not None and age < 0:
        age = None
    windows = max(0, EARLY_TRAINING_HORIZON-age) if age is not None else None
    foundation = sum(cfg['tool_weights'][k]*v for k,v in
                     (('blocking',blk),('framing',frm),('arm',arm)))
    known_hand = hand == 'R'
    balanced = min(blk,frm) >= 55 and arm >= 45
    standout = min(blk,frm) >= 50 and arm >= 45 and foundation >= 57.5
    primary = known_hand and (balanced or standout)
    speculative = known_hand and not primary and min(blk,frm) >= 50 and (
        arm >= 45 or (age is not None and age <= 19 and arm >= 40))
    tools_ready = blk >= cfg['blocking_target'] and frm >= cfg['framing_target'] and arm >= cfg['arm_target']
    ready = known_hand and cur is not None and cur >= cfg['target'] and tools_ready
    if ready:
        primary, tier = True, 'Meets elite C target now'
    elif primary and pot is None:
        tier = 'Tools-led lead'
    elif primary:
        tier = 'Stronger foundation' if foundation >= 60 or pot >= 55 else 'Balanced foundation'
    elif speculative:
        tier = 'Young project' if age is not None and age <= 19 else 'Longer shot'
    else:
        tier = 'Outside shortlist'
    score = None
    if pot is not None and windows is not None:
        score = round(.75*min(100,foundation/70*100) + .15*min(100,pot/70*100)
                      + .10*min(100,windows/7*100),1)
    gaps = {'blocking': max(0,cfg['blocking_target']-blk),
            'framing': max(0,cfg['framing_target']-frm), 'arm': max(0,cfg['arm_target']-arm)}
    flags = []
    if not has_experience:
        flags.append('C reps needed; confirm catcher-defense lab eligibility')
    if pot is None:
        flags.append('C potential unreported; scout position before assuming fit')
    elif cur is None or cur < pot:
        flags.append('C experience still needed to reach trained grade')
    if not known_hand:
        flags.append('Confirm throwing hand')
    for tool,gap in gaps.items():
        if gap:
            flags.append(f'{tool.capitalize()} needs +{gap:g} to elite target')
    if age is None:
        flags.append('Age unavailable; runway unknown')
    if is_pitcher:
        flags.append('Pitcher conversion: batting potential ' +
                     (str(bat_potential) if bat_potential is not None else 'unreported') +
                     '; fielding tools alone do not establish a playable bat')
    position_gap = max(0,cfg['target']-pot) if pot is not None else None
    explanation = (
        f'C: current {cur if cur is not None else "unrated"}, positional potential {pot if pot is not None else "unreported"}; '
        f'blocking {blk:g}, framing {frm:g}, arm {arm:g}. Elite screening target: 70 C / 65 blocking / 70 framing / 65 arm. '
        'Primary: blocking and framing each 55+, arm 45+; also a standout route with both 50+, arm 45+, foundation 57.5+. '
        'Longer shots: both 50+, arm 45+ (or arm 40+ through age 19). '
        'Foundation = 45% framing + 35% blocking + 20% arm; discovery sorts foundation first, then fit. '
        'Fit = 75% tool foundation + 15% exported C potential + 10% runway, normalized to 0–100; missing inputs leave fit unknown. '
        f'Early-focus window: {windows if windows is not None else "unknown"} seasons before 24 (score credit caps at seven). '
        'Age 24 is a scouting filter, not a proven optimum or a lab cutoff; older players can still improve. '
        'Planning assumes one catcher-defense lab cycle per season, not guaranteed successes or +5 gains. '
        'Catcher experience is required before assuming lab eligibility. Targets are scouting preferences, not a success probability or proven engine cutoff.')
    return {'position':'C','current':cur,'trained':pot,'range':None,'error':None,'arm':arm,'dp':None,
        'blocking':blk,'framing':frm,'foundation':round(foundation,2),'tool_gaps':gaps,
        'tools_ready':tools_ready,'runway':windows,'score':score,'tier':tier,
        'primary':primary,'speculative':speculative,'ready_now':ready,'borderline_now':False,
        'readiness':'Meets elite C target now' if ready else 'Not elite-target-ready',
        'position_gap':position_gap,'range_gap':None,'conversion':is_pitcher,
        'bat_potential':bat_potential,'needs_experience':not has_experience,
        'flags':flags,'explanation':explanation}


def annotate_path_ranks(players):
    """Full-pool defensive fit ranks, independent of bat value or UI filters."""
    for pos in PATHS:
        candidates = [p for p in players if (p.get('defensive_paths') or {}).get(pos)]
        candidates.sort(key=lambda p: (
            -(p['defensive_paths'][pos]['foundation'] if pos == 'C' else p['defensive_paths'][pos]['range']),
            -((p['defensive_paths'][pos]['score']) if p['defensive_paths'][pos]['score'] is not None else -1),
            -(p['defensive_paths'][pos]['trained'] or 0),
            p.get('age') if p.get('age') is not None else 99, p['pid']))
        # Only ranks among displayed candidate paths; outside the shortlist is not a candidate.
        eligible = [p for p in candidates if p['defensive_paths'][pos]['primary'] or p['defensive_paths'][pos]['speculative']]
        for rank,p in enumerate(eligible,1):
            p['defensive_paths'][pos]['rank'] = rank
