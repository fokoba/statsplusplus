"""Run stock upstream calibration and scoring only in a disposable league.

Invoked with python -I. No custom evaluation code, calibration files or derived
grades are used. The caller supplies raw PPL data and the financial environment.
"""
from pathlib import Path
import json
import sys

BASIS = 'stock-web-v2'
DERIVED_FIELDS = frozenset((
    'composite_score', 'ceiling_score', 'tool_only_score', 'secondary_composite',
    'offensive_grade', 'baserunning_value', 'defensive_value', 'durability_score',
    'offensive_ceiling', 'true_ceiling', 'positional_percentile',
    'positional_median', 'proj_woba',
))


def clear_custom_outputs(conn):
    """Discard copied custom outputs without touching raw scouting or stats."""
    for table in ('ratings', 'ratings_history'):
        columns = {r[1] for r in conn.execute(f'PRAGMA table_info("{table}")')}
        derived = sorted(columns & DERIVED_FIELDS)
        if derived:
            conn.execute(f'UPDATE "{table}" SET ' + ','.join(f'"{c}"=NULL' for c in derived))
    for table in ('player_evaluation', 'prospect_fv', 'player_surplus'):
        kind = conn.execute('SELECT type FROM sqlite_master WHERE name=?', (table,)).fetchone()
        if kind and kind[0] == 'table':
            conn.execute(f'DELETE FROM "{table}"')
    conn.commit()


def stock_web_order(rows):
    """Match upstream web/queries.py, including displayed-dollar rounding/ties.

    Input order is the upstream web RATINGS_SQL order, not the CLI's FV order.
    """
    return sorted(rows, key=lambda r: (
        r['surplus'], r['fv'] + (0.5 if '+' in r['fv_str'] else 0)), reverse=True)


def main():
    source, league, output = (Path(p).resolve() for p in sys.argv[1:4])
    sys.path[:0] = [str(source / 'src'), str(source / 'scripts')]
    from statsplusplus.data import db, evaluation_engine, fv_calc, calibrate
    from statsplusplus.config.league_config import LeagueConfig
    from statsplusplus.config.ratings import norm
    import draft_board

    assert Path(evaluation_engine.__file__).is_relative_to(source)
    assert Path(calibrate.__file__).is_relative_to(source)
    assert Path(draft_board.__file__).is_relative_to(source)
    db.init_schema(league)
    conn = db.get_connection(league)
    clear_custom_outputs(conn)
    conn.close()

    # Bootstrap on upstream defaults so calibration never sees custom outputs.
    # Then follow stock refresh's calibrate -> evaluation -> FV sequence.
    cfg = LeagueConfig(base_dir=league)
    calibrate.get_league_dir = lambda: league
    calibrate._cfg_cache = cfg
    evaluation_engine.run(league_dir=league)
    fv_calc.run(league_dir=league)
    calibrate.calibrate()
    evaluation_engine.run(league_dir=league)
    fv_calc.run(league_dir=league)

    rows, adp, _, teams, conn = draft_board.load_board(league)
    ids = json.loads((league / 'config/draft_pool.json').read_text())['player_ids']
    assert set(ids) == {r['player_id'] for r in rows}, 'Upstream did not score the whole pool'
    canonical = {r['player_id']: r for r in rows}
    sql = fv_calc.RATINGS_SQL.replace('r.league_id AS LeagueId',
        'r.league_id AS LeagueId, r.bats AS Bats, r.throws AS Throws')
    raw_rows = conn.execute(sql + ' AND r.player_id IN (' + ','.join('?' for _ in ids) + ')', ids)
    web_rows = []
    for raw in raw_rows:
        p = dict(raw)
        pid = p['ID']
        r = canonical[pid]
        web_rows.append({
            'pid': pid,
            'surplus': round((r['prospect_surplus'] or 0) / 1e6, 3),
            'fv': r['fv'], 'fv_str': r['fv_str'],
            'ovr': norm(p['Ovr'], cfg.ratings_scale) or p.get('composite_score') or 0,
            'pot': norm(p['Pot'], cfg.ratings_scale) or p.get('true_ceiling') or p.get('ceiling_score') or 0,
        })
    ordered = stock_web_order(web_rows)
    # Web ExpRd uses display POT and web-value order for stable ties; the CLI
    # has a different ceiling fallback. Preserve the web page's own heuristic.
    pot_sorted = sorted(ordered, key=lambda r: (-r['pot'], canonical[r['pid']]['age'] or 99))
    pot_ranks = {r['pid']: i for i, r in enumerate(pot_sorted, 1)}
    players = {}
    for rank, r in enumerate(ordered, 1):
        pid = r.pop('pid')
        players[str(pid)] = dict(r, rank=rank, round=(rank-1)//teams+1,
            value_rank=adp[pid]['fv_rank'],
            value_round=(adp[pid]['fv_rank']-1)//teams+1,
            score=draft_board.draft_value(canonical[pid]),
            pot_rank=pot_ranks[pid], expected_round=(pot_ranks[pid]-1)//teams+1)
    assert sorted(p['rank'] for p in players.values()) == list(range(1,len(ids)+1))
    output.write_text(json.dumps({'basis': BASIS, 'players': players, 'teams': teams,
        'calibration': 'fresh_stock_calibration', 'game_date': cfg.game_date}))
    conn.close()


if __name__ == '__main__':
    main()
