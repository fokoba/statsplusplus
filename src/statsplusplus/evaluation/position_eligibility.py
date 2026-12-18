"""Descriptive defensive eligibility; deliberately independent of valuation.

Inputs are normalized 20–80 scouting grades. No estimated position grades,
lab gains, projected WAR, or changes to the canonical evaluation bucket.
"""
from __future__ import annotations

from .defensive_paths import defensive_training_path, _grade

POSITION_FIELDS = {
    'C': 'c', '1B': 'first_b', '2B': 'second_b', '3B': 'third_b',
    'SS': 'ss', 'LF': 'lf', 'CF': 'cf', 'RF': 'rf',
}
DISPLAY_ORDER = ('SS', 'CF', 'C', '2B', '3B', 'RF', 'LF', '1B')
STATE_LABELS = {
    'ready': 'Meets target now', 'experience': 'Position reps needed',
    'training': 'Tool improvement needed', 'borderline': 'Borderline CF now',
    'longer_shot': 'Longer shot', 'below_target': 'Below target',
    'scouting': 'Position potential unreported',
    'unknown': 'Insufficient ratings', 'ineligible': 'Throwing-hand restriction',
    'verify_hand': 'Confirm throwing hand',
}
DISCOVERY_STATES = ('ready', 'experience', 'training', 'borderline', 'scouting')


def build_position_eligibility(ratings, *, age=None, throws=None, is_pitcher=False):
    """Evaluate all eight fielding positions, including for listed pitchers.

    PPL targets: C 70/65 blocking/70 framing/65 arm; SS 70/70 IFR, CF 65/70 OFR.
    The generic 65 target retains the former Viable Positions cutoff. These
    are defensive screening targets, not guarantees about ZR or MLB ability.
    """
    hand = str(throws or '').strip().upper()
    positions, paths = {}, {}
    for pos, field in POSITION_FIELDS.items():
        current, potential = _grade(ratings.get(field)), _grade(ratings.get('pot_' + field))
        target = 70 if pos in ('SS', 'C') else 65
        range_field = 'ofr' if pos == 'CF' else 'ifr' if pos == 'SS' else None
        rng = _grade(ratings.get(range_field)) if range_field else None
        notes = []
        path = None
        forbidden = hand == 'L' and pos in ('C', '2B', '3B', 'SS')
        needs_hand = hand not in ('L', 'R') and pos in ('C', '2B', '3B', 'SS')
        if forbidden:
            state = 'ineligible'
            notes.append('Left-handed thrower; this position is excluded from eligibility.')
        else:
            if pos in ('C', 'CF', 'SS'):
                group = ('c',) if pos == 'C' else ('lf', 'cf', 'rf') if pos == 'CF' else ('first_b', 'second_b', 'third_b', 'ss')
                path = defensive_training_path(pos, age=age, current=current, potential=potential,
                    range_rating=rng, error=ratings.get('ofe' if pos == 'CF' else 'ife'),
                    arm=ratings.get('c_arm' if pos == 'C' else 'ofa' if pos == 'CF' else 'ifa'), dp=ratings.get('tdp'),
                    blocking=ratings.get('c_blk'), framing=ratings.get('c_frm'),
                    has_experience=any(_grade(ratings.get(k)) is not None for k in group), throws=hand,
                    is_pitcher=is_pitcher)
                if path:
                    paths[pos] = path
                    notes.extend(path['flags'])
            range_ok = (bool(path and path['tools_ready']) if pos == 'C' else
                        range_field is None or (rng is not None and rng >= 70))
            if needs_hand:
                state = 'verify_hand'
                notes.append('Confirm throwing hand before assuming eligibility.')
            elif (range_field and rng is None) or (pos == 'C' and path is None):
                state = 'unknown'
            elif current is not None and current >= target and range_ok:
                state = 'ready'
                notes = [n for n in notes if 'experience still needed' not in n]
            elif potential is not None and potential >= target and range_ok:
                state = 'experience'
                notes.append('Exported positional potential and current supporting tools meet the target; current position grade does not. No lab gains assumed.')
            elif path and path['borderline_now']:
                state = 'borderline'
            elif path and path['primary'] and potential is None and (current is None or current < target):
                state = 'scouting'
            elif path and path['primary']:
                state = 'training'
                notes.append('Reps alone do not establish target readiness; tool improvement or further scouting is needed.')
            elif path and path['speculative']:
                state = 'longer_shot'
            elif current is not None or potential is not None:
                state = 'below_target'
            else:
                state = 'unknown'
            if range_field and rng is None:
                notes.append('Range unreported; target readiness cannot be confirmed.')
            if pos == 'C' and path is None:
                notes.append('Catcher blocking, framing or arm unreported; elite readiness cannot be confirmed.')
        positions[pos] = {
            'position': pos, 'current': current, 'potential': potential,
            'target': target, 'range': rng, 'range_name': range_field.upper() if range_field else None,
            'range_target': 70 if range_field else None,
            'position_gap': max(0, target-potential) if potential is not None else None,
            'range_gap': max(0, 70-rng) if range_field and rng is not None else None,
            'state': state, 'label': STATE_LABELS[state], 'notes': notes,
            'runway': path['runway'] if path else None,
        }
        if pos == 'C':
            positions[pos].update({
                'blocking': _grade(ratings.get('c_blk')), 'framing': _grade(ratings.get('c_frm')),
                'arm': _grade(ratings.get('c_arm')), 'foundation': path['foundation'] if path else None,
                'fit_score': path['score'] if path else None,
                'tool_targets': {'blocking':65,'framing':70,'arm':65},
                'tool_gaps': path['tool_gaps'] if path else None,
            })
    result = {'version': 1, 'positions': positions, 'paths': paths, 'conversion': is_pitcher,
              'bat_potential_tools': {k: _grade(ratings.get('pot_' + k)) for k in ('cntct', 'gap', 'pow', 'eye')}}
    for key, states in (
        ('current_positions', ('ready',)), ('experience_positions', ('experience',)),
        ('training_positions', ('training',)), ('borderline_positions', ('borderline',)),
        ('scouting_positions', ('scouting',)),
        ('long_shot_positions', ('longer_shot',)), ('discovery_positions', DISCOVERY_STATES),
    ):
        result[key] = [p for p in DISPLAY_ORDER if positions[p]['state'] in states]
    return result
