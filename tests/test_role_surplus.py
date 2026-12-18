"""Role surplus follows today's plan and contract inputs, not the old snapshot."""
import pytest

import role_surplus


def test_current_plan_membership_contracts_and_position(monkeypatch):
    def engine(pids, league_dir):
        assert pids == [23937, 24700]
        return {
            23937: ([dict(year=1956, war_base=1, market_value=18800,
                          salary_full=10000, salary_net=10000)], .94),
            24700: ([dict(year=1956, war_base=4, market_value=82400,
                          salary_full=30000, salary_net=0),
                     dict(year=1957, war_base=2, market_value=41200,
                          salary_full=32000, salary_net=8000)], 1.03),
        }, 20000, '1956-06-25'

    monkeypatch.setattr(role_surplus, '_engine', engine)
    result = role_surplus.build(6, [
        dict(pid=23937, name='Mike Jackson', position='RP', role='Long relief',
             ip=0, total=0),
        dict(pid=24700, name='Nate Miller', position='1B', role='Everyday 1B',
             ab=550, vr_share=66, total=3),
    ], 'data/ppl')
    rows = {r['pid']: r for r in result['rows']}
    assert set(rows) == {23937, 24700}
    assert result['meta']['snapshot'] == '1956-06-25'
    assert result['missing'] == []
    assert rows[23937]['workload'] == '0 IP'
    assert rows[23937]['horizons']['y2'] is None
    miller = rows[24700]
    assert miller['years'][0]['retained_pct'] == 100
    assert miller['years'][0]['net'] == 0
    assert miller['horizons']['y1'] == {'std': 82400, 'role': 54600}
    assert miller['years'][1]['role_war'] == 1.5
    assert miller['years'][1]['retained_pct'] == 75
    assert miller['years'][1]['role_surplus'] == 19300
    assert len(miller['years']) == 2  # Don't invent another control/salary year.


def test_missing_live_valuation_is_reported_without_stale_fallback(monkeypatch):
    monkeypatch.setattr(role_surplus, '_engine',
                        lambda *args: ({}, 20000, '1956-06-25'))
    result = role_surplus.build(6, [dict(pid=23937)], 'data/ppl')
    assert result['rows'] == []
    assert result['missing'] == [23937]


@pytest.mark.parametrize('team,league,rows', [
    (5, 'data/ppl', [dict(pid=1)]),
    (6, 'data/emlb', [dict(pid=1)]),
    (6, 'data/ppl', []),
])
def test_only_current_pha_plan_is_supported(team, league, rows):
    assert role_surplus.build(team, rows, league) is None
