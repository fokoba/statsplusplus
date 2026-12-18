"""Staff ratings compare like roles, flag vacancies, and isolate club chemistry."""
import sqlite3

import pytest

import coaching_queries as cq


def test_weighted_and_simple_average_exclude_executives_and_scout(monkeypatch):
    monkeypatch.setattr(cq, 'compute_composite', lambda c: c.get('score'))
    staff = [dict(job=j, score=100 if j == 'Pitching Coach' else 50)
             for j in cq.PRO_STAFF_WEIGHTS]
    staff += [dict(job='Owner', score=0), dict(job='Scouting Director', score=0)]
    s = cq.summarize_staff(staff, 'MLB')
    assert s['weighted'] == 62.5
    assert s['average'] == 57.1
    assert s['coverage'] == 100
    assert s['complete'] and s['rated_roles'] == 7


@pytest.mark.parametrize('extra', [[], [dict(job='Pitching Coach', score=100),
                                    dict(job='Pitching Coach', score=80)],
                                 [dict(job='Pitching Coach', score=None)]])
def test_missing_unrated_or_duplicate_role_is_partial(monkeypatch, extra):
    monkeypatch.setattr(cq, 'compute_composite', lambda c: c.get('score'))
    staff = [dict(job='Manager', score=50), dict(job='Hitting Coach', score=50)] + extra
    s = cq.summarize_staff(staff, 'AA')
    assert s['weighted'] == 50  # No invented zero rating for a vacant role.
    assert s['missing'] == ['Pitching Coach']
    assert s['coverage'] == 65
    assert not s['complete']


def test_same_level_peers_ties_and_incomplete_staff(monkeypatch):
    conn = sqlite3.connect(':memory:')
    conn.row_factory = sqlite3.Row
    conn.executescript('''
        CREATE TABLE teams(team_id INTEGER, name TEXT, parent_team_id INTEGER);
        CREATE TABLE personnel(coach_key TEXT, name TEXT, job TEXT, team_id INTEGER,
          level TEXT, score REAL, personality_type TEXT, personality_pos TEXT,
          personality_neg TEXT, uploaded_at TEXT);
    ''')
    conn.executemany('INSERT INTO teams VALUES (?,?,?)', [
        (6, 'Philadelphia', 0), (7, 'Other pro', 0),
        (19, 'Atlanta', 6), (26, 'Seattle', 6), (75, 'Trenton', 6),
        (92, 'Dallas', 6),
    ])
    for tid, level, score in [(6, 'MLB', 80), (7, 'MLB', 90),
                              (19, 'AAA', 60), (26, 'AAA', 60),
                              (75, 'AA', 30), (92, 'AA', 100)]:
        jobs = cq.PRO_STAFF_WEIGHTS if level == 'MLB' else cq.MINOR_STAFF_WEIGHTS
        for job in jobs:
            if tid == 92 and job == 'Pitching Coach':
                continue
            key = f'{tid}-{job}'
            # All like Normal: each club's links are n*(n-1), not org-wide.
            conn.execute('INSERT INTO personnel VALUES (?,?,?,?,?,?,?,?,?,?)',
                         (key, key, job, tid, level, score,
                          'Normal', 'Normal', 'Controlling', '2026-12-18'))
    monkeypatch.setattr(cq, 'get_db', lambda: conn)
    monkeypatch.setattr(cq, 'mlb_team_ids', lambda: [6, 7])
    monkeypatch.setattr(cq, 'compute_composite', lambda c: c['score'])
    result = cq.get_staff_strength(6)
    rows = {r['team_id']: r for r in result['org']}
    assert result['pro']['rank'] == 2 and result['pro']['peer_count'] == 2
    assert rows[19]['rank'] == rows[26]['rank'] == 1
    assert rows[19]['peer_count'] == 2
    assert rows[75]['rank'] == 1 and rows[75]['peer_count'] == 1
    assert rows[92]['rank'] is None  # Incomplete 100 score cannot win a ranking.
    assert rows[92]['peer_count'] == 1
    assert rows[19]['chemistry']['buffs'] == 6
    assert result['pro']['chemistry']['buffs'] == 42
    assert len(result['league']) == 2


def test_chemistry_remains_directed_and_never_self_counts():
    staff = [dict(coach_key='a', name='A', job='Manager', personality_type='Normal',
                  personality_pos='Controlling', personality_neg='Easygoing'),
             dict(coach_key='b', name='B', job='Hitting Coach', personality_type='Controlling',
                  personality_pos='Easygoing', personality_neg='Normal')]
    s = cq._staff_chemistry(staff)
    assert (s['buffs'], s['nerfs'], s['net']) == (1, 1, 0)
    assert s['per_coach']['a'] == dict(buffs=1, nerfs=0)
    assert s['per_coach']['b'] == dict(buffs=0, nerfs=1)
