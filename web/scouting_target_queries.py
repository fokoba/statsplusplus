"""Read-only league-wide queue matching Player Development's scouting filters."""
from statsplusplus.data.db import ORG_ID_SQL
from statsplusplus.utils.positions import display_pos
from web_league_context import get_db, get_cfg


def get_scouting_targets():
    cfg, conn = get_cfg(), get_db()
    org_ids = sorted(cfg.mlb_team_ids)
    names, abbrs = cfg.team_names_map, cfg.team_abbr_map
    organizations = [dict(tid=tid, name=names.get(tid, str(tid)),
                          abbr=abbrs.get(tid, str(tid)), count=0) for tid in org_ids]
    eval_date = conn.execute('SELECT MAX(eval_date) FROM prospect_fv').fetchone()[0]
    if not org_ids or not eval_date:
        return dict(players=[], organizations=organizations, eval_date=eval_date)

    # Accuracy is the same filter as team.html: everything except H/VH.
    # Keep raw dollars through filtering/sorting, so $9,999 cannot round in.
    rows = conn.execute(f"""
        SELECT p.player_id AS pid, p.name, p.age, p.level, p.pos,
               {ORG_ID_SQL} AS org_id, t.name AS affiliate,
               pf.fv, pf.fv_str, pf.bucket, pf.risk, pf.prospect_surplus AS surplus,
               r.acc, r.snapshot_date, r.composite_score,
               COALESCE(r.true_ceiling,r.ceiling_score) AS potential
        FROM prospect_fv pf
        JOIN players p ON p.player_id=pf.player_id
        LEFT JOIN latest_ratings r ON r.player_id=p.player_id
        LEFT JOIN teams t ON t.team_id=p.team_id
        WHERE pf.eval_date=? AND {ORG_ID_SQL} IN ({','.join('?' for _ in org_ids)})
          AND p.age<=25 AND COALESCE(p.retired,0)=0
          AND pf.fv IS NOT NULL AND pf.prospect_surplus>=10000
          AND COALESCE(r.acc,'') NOT IN ('H','VH')
        ORDER BY pf.prospect_surplus DESC, pf.fv DESC, p.name, p.player_id
    """, [eval_date, *org_ids]).fetchall()
    counts = {tid: 0 for tid in org_ids}
    players = []
    for rank, row in enumerate(rows, 1):
        p = dict(row)
        counts[p['org_id']] += 1
        p.update(rank=rank, org=abbrs.get(p['org_id'], str(p['org_id'])),
                 organization=names.get(p['org_id'], str(p['org_id'])),
                 level=cfg.level_map.get(str(p['level']), str(p['level'])),
                 position=display_pos(p['bucket'], p['pos']),
                 accuracy_label={'A':'Average','L':'Low','VL':'Very Low'}.get(p['acc'], 'Unreported'))
        players.append(p)
    for org in organizations:
        org['count'] = counts[org['tid']]
    organizations.sort(key=lambda org: org['name'])
    return dict(players=players, organizations=organizations, eval_date=eval_date)
