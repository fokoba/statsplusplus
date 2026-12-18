"""Live Standard versus Projected-Role surplus for the current PHA plan.

Membership and workload come from the planner, not the old pre-cutdown spot
check. Both valuations use the same live contract-engine salary and retention
schedule. Later role WAR follows the engine's aging trajectory while workload
and handedness remain constant; it is a scenario, not guaranteed control/pay.
"""
from __future__ import annotations

from pathlib import Path


def _workload(row: dict) -> str:
    if row.get("ip") is not None:
        return f"{row['ip']:g} IP"
    return f"{row['ab']:g} AB · {round(row.get('vr_share') or 0)}% vR"


def _engine(pids, league_dir):
    import contract_value as cv
    from statsplusplus.config.league_config import LeagueConfig, games_per_season
    from statsplusplus.data.db import get_connection
    from statsplusplus.evaluation.war import load_stat_history
    from statsplusplus.evaluation.constants import MLB_SCARCITY
    cv._ensure_league_context(league_dir)
    cfg = LeagueConfig(base_dir=league_dir)
    conn = get_connection(league_dir)
    try:
        game_date = cv._get_state()["game_date"]
        hist = load_stat_history(conn, game_date, dh_rule=cfg.settings.get("dh_rule", "Universal DH"),
                                 games_per_season=games_per_season(league_dir))
        out = {}
        for pid in pids:
            result = cv.contract_value(pid, _conn=conn, _hist=hist, league_dir=league_dir)
            if result and result.get("breakdown"):
                out[pid] = (result["breakdown"], MLB_SCARCITY.get(result["bucket"], 1.0))
        return out, cv.dollars_per_war(), game_date
    finally:
        conn.close()


def build(team_id: int, planner_rows: list[dict], league_dir) -> dict | None:
    from statsplusplus.evaluation.constants import MLB_SCARCITY
    league_dir = Path(league_dir)
    if team_id != 6 or league_dir.name.lower() != "ppl" or not planner_rows:
        return None
    plan = {row["pid"]: row for row in planner_rows}
    engine, dpw, game_date = _engine(list(plan), league_dir)
    game_year = int(game_date[:4])
    rows, missing = [], []
    for pid, p in plan.items():
        eng = engine.get(pid)
        if not eng:
            missing.append(pid)
            continue
        breakdown, _standard_scarcity = eng
        current = [b for b in breakdown if game_year <= int(b["year"]) < game_year + 3]
        if not current:
            missing.append(pid)
            continue
        # Role value reflects the actual position, including 1B rather than
        # a player's best theoretical infield assignment in Standard.
        position = p["position"]
        scarcity = MLB_SCARCITY.get("COF" if position in ("LF", "RF") else position, 1.0)
        w0 = current[0]["war_base"]
        years = []
        for b in current:
            gross, net = b.get("salary_full") or 0, b.get("salary_net") or 0
            ratio = b["war_base"] / w0 if w0 > 0 else 1.0
            role_war = p["total"] * ratio
            role_market = max(role_war, 0) * dpw * scarcity
            years.append({"year": b["year"], "basis": "Live contract / arbitration estimate",
                          "gross": gross, "retained_pct": 100 * (1-net/gross) if gross else 0,
                          "net": net, "std_war": b["war_base"],
                          "std_surplus": round(b["market_value"]-net),
                          "role_war": round(role_war,2), "role_surplus": round(role_market-net)})
        rows.append({"pid":pid,"name":p["name"],"role":p["role"],"workload":_workload(p),
                     "scenario_note":None,"live":True,"years":years,
                     "horizons":{
                         "y1":{"std":years[0]["std_surplus"],"role":years[0]["role_surplus"]},
                         "y2":{"std":years[1]["std_surplus"],"role":years[1]["role_surplus"]} if len(years)>1 else None,
                         "y3":{"std":sum(y["std_surplus"] for y in years),
                               "role":sum(y["role_surplus"] for y in years)}}})
    rows.sort(key=lambda r:-r["horizons"]["y1"]["role"])
    return {"meta":{"snapshot":game_date,"team_id":team_id,"years":list(range(game_year,game_year+3)),
                    "notes":"Live current roster, roles, contracts and retention; future salaries/control follow the contract engine."},
            "rows":rows,"missing":missing}


def for_player(pid: int, team_id: int | None = None) -> dict | None:
    from web_league_context import get_cfg
    from war_projection_queries import SEED, TEAM_ID, build_projection, load_overrides
    if pid not in SEED or team_id not in (None, TEAM_ID):
        return None
    league_dir = get_cfg().league_dir
    if league_dir.name.lower() != "ppl":
        return None
    proj = build_projection(TEAM_ID, load_overrides(league_dir))
    return next((r for r in (proj.get("role_surplus") or {}).get("rows",[]) if r["pid"]==pid),None)
