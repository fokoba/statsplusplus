"""Read-only, batched access to PPL defensive eligibility across web views."""
from __future__ import annotations

from functools import wraps
from flask import g, has_request_context

from statsplusplus.config.ratings import norm
from statsplusplus.evaluation.position_eligibility import POSITION_FIELDS, build_position_eligibility
from web_league_context import get_cfg, get_db

RATING_COLUMNS = tuple(POSITION_FIELDS.values()) + tuple('pot_' + f for f in POSITION_FIELDS.values()) + (
    'ifr', 'ife', 'ifa', 'tdp', 'ofr', 'ofe', 'ofa', 'c_arm', 'c_blk', 'c_frm',
    'pot_cntct', 'pot_gap', 'pot_pow', 'pot_eye',
)


def _profile(row, scale):
    raw = dict(row)
    ratings = {k: norm(raw.get(k), scale) for k in RATING_COLUMNS}
    result = build_position_eligibility(ratings, age=raw.get('age'), throws=raw.get('throws'),
                                      is_pitcher=raw.get('role') in (11, 12, 13) or raw.get('pos') == 1)
    result['snapshot_date'] = raw.get('snapshot_date')
    return result


def _select():
    return ('SELECT p.player_id, p.age, p.pos, p.role, r.throws, r.snapshot_date, ' +
            ', '.join('r.' + c for c in RATING_COLUMNS) +
            ' FROM players p JOIN latest_ratings r ON r.player_id=p.player_id ')


def eligibility_for_players(pids, *, conn=None, cfg=None):
    cfg = cfg or get_cfg()
    if cfg.league_dir.name.lower() != 'ppl':
        return {}
    conn = conn if conn is not None else get_db()
    ids = sorted({int(p) for p in pids if p is not None})
    cache = {}
    if has_request_context():
        key = (str(cfg.league_dir), str(cfg.ratings_scale))
        if not hasattr(g, '_eligibility_cache'):
            g._eligibility_cache = {}
        cache = g._eligibility_cache.setdefault(key, {})
    missing = [p for p in ids if p not in cache]
    for offset in range(0, len(missing), 400):
        chunk = missing[offset:offset+400]
        rows = conn.execute(_select() + f"WHERE p.player_id IN ({','.join('?' for _ in chunk)})", chunk).fetchall()
        for pid in chunk:
            cache[pid] = None
        for row in rows:
            cache[row['player_id']] = _profile(row, cfg.ratings_scale)
    return {pid: cache[pid] for pid in ids if cache.get(pid) is not None}


def annotate_eligibility(rows):
    """Add descriptive fields without changing any existing values or ordering."""
    profiles = eligibility_for_players(p['pid'] for p in rows)
    for p in rows:
        p['position_eligibility'] = profiles.get(p['pid'])
    return rows


def player_eligibility(pid):
    return eligibility_for_players([pid]).get(pid)


def compact_eligibility(profile):
    if not profile:
        return None
    keys = ('current_positions', 'experience_positions', 'training_positions', 'borderline_positions',
            'long_shot_positions', 'scouting_positions', 'discovery_positions', 'conversion', 'snapshot_date')
    result = {k: profile[k] for k in keys}
    result['positions'] = {pos: {k: d[k] for k in ('state', 'label', 'current', 'potential', 'range')}
                           for pos, d in profile['positions'].items()}
    result['positions']['C'].update({k: profile['positions']['C'][k]
                                    for k in ('blocking','framing','arm')})
    return result


def with_position_eligibility(fn=None, *, include_paths=False):
    """Batch-enrich public query results, including nested comparison groups.

    Existing list membership, ordering, role, scores and financial fields are
    untouched. Request caching avoids duplicate reads across views on a page.
    """
    if fn is None:
        return lambda query: with_position_eligibility(query, include_paths=include_paths)

    @wraps(fn)
    def wrapped(*args, **kwargs):
        value = fn(*args, **kwargs)
        targets = []
        seen = set()
        def visit(node):
            if isinstance(node, (dict, list, tuple)):
                if id(node) in seen:
                    return
                seen.add(id(node))
            if isinstance(node, dict):
                if node.get('pid') is not None and node.get('name') is not None:
                    targets.append(node)
                for key, child in node.items():
                    if key != 'position_eligibility':
                        visit(child)
            elif isinstance(node, (list, tuple)):
                for child in node:
                    visit(child)
        visit(value)
        if targets:
            profiles = eligibility_for_players(t['pid'] for t in targets)
            for target in targets:
                profile = profiles.get(target['pid'])
                target['position_eligibility'] = profile if fn.__name__ == 'get_player' else compact_eligibility(profile)
                if include_paths:
                    target['defensive_paths'] = profile['paths'] if profile else {}
                if profile and 'viable_positions' in target:
                    target['viable_positions'] = list(profile['current_positions'])
        return value
    return wrapped


def find_position_candidates(position='CF', mode='all', team_id=None, kind='all', search='', limit=200, include_older=False):
    """League-wide discovery, including pitchers and blanks at target position."""
    cfg, conn = get_cfg(), get_db()
    if cfg.league_dir.name.lower() != 'ppl':
        return {'players': [], 'total': 0, 'enabled': False}
    if position not in POSITION_FIELDS:
        raise ValueError('Choose a fielding position.')
    modes = {'all': {'ready', 'experience', 'training', 'borderline', 'scouting'},
             'ready': {'ready'}, 'experience': {'experience'}, 'training': {'training'},
             'scouting': {'scouting'},
             'longer_shot': {'longer_shot'}, 'borderline': {'borderline'}}
    if mode not in modes or kind not in ('all', 'pitchers', 'hitters'):
        raise ValueError('Invalid eligibility filter.')
    clauses, params = ['COALESCE(p.retired,0)=0'], []
    if team_id is not None:
        clauses.append('COALESCE(NULLIF(p.organization_id,0),NULLIF(p.parent_team_id,0),p.team_id)=?')
        params.append(team_id)
    # Keep filtering in SQL for names; parameters never interpolate user values.
    if search:
        clauses.append('LOWER(p.name) LIKE ?')
        params.append('%'+search.lower()+'%')
    sql = _select().replace('SELECT p.player_id,', 'SELECT p.name, p.team_id, p.level, p.player_id,')
    rows = conn.execute(sql + 'WHERE ' + ' AND '.join(clauses), params).fetchall()
    team_names = {r[0]:r[1] for r in conn.execute('SELECT team_id,name FROM teams')}
    found = []
    hidden_older = 0
    for row in rows:
        profile = _profile(row, cfg.ratings_scale)
        is_pitcher = profile['conversion']
        if kind == 'pitchers' and not is_pitcher or kind == 'hitters' and is_pitcher:
            continue
        d = profile['positions'][position]
        if d['state'] not in modes[mode]:
            continue
        if position in ('C','CF','SS') and not include_older:
            from statsplusplus.evaluation.defensive_paths import early_training_candidate
            path=profile['paths'].get(position)
            if path and not early_training_candidate(path):
                hidden_older += 1
                continue
        found.append({'pid': row['player_id'], 'name': row['name'], 'age': row['age'],
                      'pos': 'SP' if row['role'] == 11 else 'RP' if is_pitcher else cfg.pos_map.get(row['pos'], '?'),
                      'team_id': row['team_id'], 'team': cfg.team_abbr_map.get(row['team_id']) or team_names.get(row['team_id']) or 'FA/Draft',
                      'level': cfg.level_map.get(str(row['level']), str(row['level'])),
                      'fit': d, 'conversion': is_pitcher, 'snapshot_date': profile['snapshot_date'],
                      'bat_potential_tools': profile['bat_potential_tools'],
                      'current_positions': profile['current_positions'],
                      'experience_positions': profile['experience_positions']})
    priority = {'ready': 0, 'experience': 1, 'borderline': 2, 'training': 3, 'scouting': 4, 'longer_shot': 5}
    found.sort(key=lambda p: (priority[p['fit']['state']],
                             -((p['fit'].get('foundation') if position == 'C' else p['fit']['range']) or 0),
                             -(p['fit'].get('fit_score') or 0) if position == 'C' else 0,
                             -(p['fit']['potential'] or 0), p['age'] if p['age'] is not None else 99, p['pid']))
    return {'players': found[:limit], 'total': len(found), 'enabled': True, 'position': position, 'mode': mode,
            'hidden_older':hidden_older,'include_older':include_older}
