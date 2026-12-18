"""Moneyball page — league-wide spend-efficiency comparison.

Answers three questions with real per-player contract_value() breakdowns
(not approximations): how does my team's $/WAR compare to every other team
in the league, what fraction of my contracts are actually generating
positive surplus vs. dragging value down, and where's that concentrated
(which specific deals are carrying/costing the team).

Computing contract_value() for every MLB player in the league is fast
(~0.6ms/player, ~1s for a full league) since it's pure ratings/stat-history
math with no per-player network or heavy I/O, so this runs live on every
page load rather than needing a cached/precomputed table.
"""

import os, sys
from collections import defaultdict
from statsplusplus.data.retained_salary import get_retention_map as _get_retention_map
from statsplusplus.data.retained_salary import get_retainer_map as _get_retainer_map
from statsplusplus.data.minor_pay import minor_min_pay_map as _minor_min_pay_map, exact_current_salary as _exact_current_salary

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(BASE, "scripts"))
from web_league_context import (get_db, get_cfg, team_abbr_map, team_names_map,
                                 mlb_team_ids, my_team_id, money_divisor as _money_divisor)


# A roster holds more players than it can play. contract_value() rates each one
# as if he gets a full role, so a team's WAR counts only its likely regulars in
# full. With the PHA roster this lands within ~2 WAR of the hand-built role plan.
_REGULAR_HITTERS = 8
_ROTATION_SIZE = 4
_BENCH_WEIGHT = 0.20
_SWINGMAN_WEIGHT = 0.25


def _usage_weights(players):
    """{pid: weight} from [(pid, bucket, war), ...] for one team's MLB roster."""
    weights = {}
    hitters = sorted((p for p in players if p[1] not in ("SP", "RP")), key=lambda p: -p[2])
    starters = sorted((p for p in players if p[1] == "SP"), key=lambda p: -p[2])
    for i, p in enumerate(hitters):
        weights[p[0]] = 1.0 if i < _REGULAR_HITTERS else _BENCH_WEIGHT
    for i, p in enumerate(starters):
        weights[p[0]] = 1.0 if i < _ROTATION_SIZE else _SWINGMAN_WEIGHT
    return weights


def get_moneyball(team_id=None):
    """League-wide $/WAR + contract-efficiency comparison, from one team's
    point of view (defaults to the user's own team).

    Returns:
        {
          "team_id": int, "teams": [ {team_id, name, abbr, payroll, war,
              dollars_per_war, surplus_yr1, pos_count, neg_count, n,
              pos_pct, pos_dollars, neg_dollars, rank}, ... ] sorted by
              dollars_per_war ascending (most efficient first),
          "league_avg_dpw": float | None,
          "my_team": the entry from `teams` matching team_id (or None),
          "n_teams_ranked": int (teams with war > 0, i.e. a real $/WAR),
          "contracts": [ {pid, name, bucket, age, salary, war, surplus,
              market_value}, ... ] for team_id's own roster, sorted by
              surplus descending,
        }
    """
    import queries as _q
    from contract_value import contract_value as _cv
    from statsplusplus.evaluation.war import load_stat_history
    from statsplusplus.config.league_config import games_per_season

    conn = get_db()
    tid = team_id or my_team_id()
    league_dir = get_cfg().league_dir
    state = _q.get_state()
    hist = load_stat_history(conn, state["game_date"], games_per_season=games_per_season(league_dir))
    mtd = _money_divisor()

    tids = mlb_team_ids()
    if not tids:
        return {"team_id": tid, "teams": [], "league_avg_dpw": None,
                "my_team": None, "n_teams_ranked": 0, "contracts": []}

    qs = ",".join("?" * len(tids))
    rows = conn.execute(
        f"""SELECT p.player_id, p.name, p.team_id FROM players p
            JOIN contracts c ON c.player_id = p.player_id
            WHERE p.level='1' AND p.is_active=1 AND p.team_id IN ({qs}) AND c.is_major=1""",
        list(tids),
    ).fetchall()

    by_team = defaultdict(list)
    for r in rows:
        by_team[r["team_id"]].append((r["player_id"], r["name"]))

    names = team_names_map()
    abbrs = team_abbr_map()

    # Real payroll (matches the top-bar Payroll tile and Contracts tab exactly):
    # org-wide is_major contracts' current-year salary, with any uploaded
    # "Team Salary" export override applied — NOT contract_value()'s
    # salary_full, which is a per-player *model* figure re-derived from
    # ratings/stats and can drift from the actual synced contract, and NOT
    # limited to the active MLB roster (a rehabbing/optioned player on a
    # real major-league deal still counts against payroll).
    from team_queries import _contract_year
    game_year = _contract_year(conn, get_cfg().year)
    uploaded_by_pid = {}
    try:
        for r in conn.execute("SELECT player_id, year, amount FROM salary_estimates"):
            uploaded_by_pid.setdefault(r["player_id"], {})[r["year"]] = r["amount"]
    except Exception:
        pass
    retained_by_pid = _get_retention_map(conn)
    from statsplusplus.config.league_config import league_minimum as _lm
    minor_pay = _minor_min_pay_map(conn, _lm(get_cfg().league_dir))
    real_payroll = defaultdict(float)
    paid_by_pid = {}
    _org_rows = conn.execute("""
        SELECT c.*, COALESCE(NULLIF(p.organization_id,0), NULLIF(p.parent_team_id,0), p.team_id) AS org_id
        FROM contracts c JOIN players p ON c.player_id = p.player_id
        WHERE c.is_major=1
    """).fetchall()
    retainer = _get_retainer_map(conn)
    for r in _org_rows:
        if r["org_id"] not in tids:
            continue
        _up = uploaded_by_pid.get(r["player_id"], {}).get(game_year)
        _raw = r[f"salary_{min(r['current_year'] or 0, 14)}"] or 0
        sal = minor_pay.get(r["player_id"], _exact_current_salary(_raw, _up) if _up is not None else _raw)
        paid = (sal or 0) * (1 - retained_by_pid.get(r["player_id"], 0.0))
        paid_by_pid[r["player_id"]] = paid
        real_payroll[r["org_id"]] += paid
        _payer = retainer.get(r["player_id"])
        if _payer in tids:
            real_payroll[_payer] += (sal or 0) - paid

    # The Athletics' hand-built plan knows each player's real workload.
    plan_war = {}
    if league_dir.name.lower() == "ppl" and tid == 6:
        from war_projection_queries import build_projection, load_overrides
        plan = build_projection(tid, load_overrides(league_dir))
        plan_war = {r["pid"]: r["total"] for r in plan.get("rows", [])}

    team_stats = {}
    my_contracts = []
    total_payroll_lg = 0.0
    total_war_lg = 0.0

    for t in tids:
        players = by_team.get(t, [])
        payroll = war = surplus_yr1 = pos_dollars = neg_dollars = 0.0
        pos_count = neg_count = 0
        rated = []
        for pid, name in players:
            cv = _cv(pid, _conn=conn, _hist=hist, league_dir=league_dir)
            if cv and cv.get("breakdown"):
                rated.append((pid, name, cv))
        weights = _usage_weights([(pid, cv.get("bucket"), cv["breakdown"][0]["war_base"] or 0.0)
                                  for pid, _, cv in rated])
        use_plan = t == tid and plan_war
        for pid, name, cv in rated:
            bd0 = cv["breakdown"][0]
            sal = paid_by_pid.get(pid, bd0.get("salary_net", bd0["salary_full"]) or 0)
            full_war = bd0["war_base"] or 0.0
            w = (plan_war.get(pid, 0.0) if use_plan else full_war * weights.get(pid, 1.0))
            market = bd0.get("market_value", 0) or 0
            if full_war > 0:
                market *= w / full_war
            s = market - sal
            payroll += sal
            war += w
            surplus_yr1 += s
            if s > 0:
                pos_dollars += sal
                pos_count += 1
            else:
                neg_dollars += sal
                neg_count += 1
            if t == tid:
                my_contracts.append({
                    "pid": pid, "name": name, "bucket": cv.get("bucket"),
                    "age": cv.get("age"), "salary": sal, "war": round(w, 1),
                    "surplus": s, "market_value": market,
                })

        n = pos_count + neg_count
        team_payroll = real_payroll.get(t, payroll)
        team_stats[t] = {
            "team_id": t, "name": names.get(t, f"Team {t}"), "abbr": abbrs.get(t, "?"),
            "payroll": team_payroll, "war": war,
            "dollars_per_war": (team_payroll / war) if war > 0 else None,
            "surplus_yr1": surplus_yr1,
            "pos_count": pos_count, "neg_count": neg_count, "n": n,
            "pos_pct": round(pos_count / n * 100, 1) if n else 0.0,
            "pos_dollars": pos_dollars, "neg_dollars": neg_dollars,
        }
        total_payroll_lg += team_payroll
        total_war_lg += war

    ranked = sorted(
        (t for t in team_stats.values() if t["dollars_per_war"] is not None),
        key=lambda x: x["dollars_per_war"],
    )
    unranked = [t for t in team_stats.values() if t["dollars_per_war"] is None]
    for i, t in enumerate(ranked):
        t["rank"] = i + 1
    for t in unranked:
        t["rank"] = None
    teams_out = ranked + unranked

    my_contracts.sort(key=lambda c: -c["surplus"])

    return {
        "team_id": tid,
        "teams": teams_out,
        "league_avg_dpw": (total_payroll_lg / total_war_lg) if total_war_lg > 0 else None,
        "my_team": team_stats.get(tid),
        "n_teams_ranked": len(ranked),
        "contracts": my_contracts,
        "money_divisor": mtd,
    }
