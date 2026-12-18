"""Current-season WAR: banked production plus workload-aware remaining WAR.

Only current MLB active/IL players receive a forecast. Team banked WAR includes
all contributors, including traded/optioned players, credited to the club where
it was earned. Ordinary pitcher batting never removes a starter from the list.
Planning bands use rate-prediction errors from completed historical seasons;
they are not validated team-level percentile intervals.
"""
from __future__ import annotations

import math
import sqlite3
from collections import defaultdict

from web_league_context import (get_db, get_cfg, team_abbr_map, team_names_map,
                                 mlb_team_ids, money_divisor as _money_divisor)

_MIN_BACKTEST_N = 20
_MIN_BACKTEST_YEAR = 1948
_UNITS = {"hitter": 600.0, "SP": 200.0, "RP": 65.0}
_STABILIZERS = {"hitter": 400.0, "SP": 200.0, "RP": 60.0}
_EDGES = {"hitter": [0.5, 1.5, 3.0, 5.0], "SP": [0, 1, 2.5, 4], "RP": [0, .5, 1, 2]}
_POS = {2: "C", 3: "1B", 4: "2B", 5: "3B", 6: "SS", 7: "LF", 8: "CF", 9: "RF"}


def _tier(war, edges):
    return next((i for i, edge in enumerate(edges) if war < edge), len(edges))


def _prior_rate(seasons, group, year, tool_rate=None):
    """WAR per PA/IP, using only earlier years; old workload is not future workload."""
    work = value = 0.0
    for s in seasons:
        gap = year - s["year"]
        weight = {1: 3, 2: 2, 3: 1}.get(gap, 0)
        if weight and s["sample"] > 0:
            work += weight * s["sample"]
            value += weight * s["war"]
    historical = value / work if work else None
    if tool_rate is None:
        return historical
    confidence = min(.75, (work / 3) / (work / 3 + _STABILIZERS[group])) if work else 0
    return tool_rate * (1 - confidence) + (historical or 0) * confidence


def _forecast_rate(prior_rate, war, sample, group):
    confidence = sample / (sample + _STABILIZERS[group]) if sample > 0 else 0.0
    observed = war / sample if sample > 0 else prior_rate
    return prior_rate * (1 - confidence) + observed * confidence, confidence


def _load_stats(conn):
    """Aggregate traded stints once; retain club totals independently of current rosters."""
    histories = {"hitter": defaultdict(list), "pitcher": defaultdict(list)}
    club = {"hitter": {}, "pitcher": {}}
    for kind, table, sample in (("hitter", "mlb_batting_stats", "pa"),
                                ("pitcher", "mlb_pitching_stats", "ip")):
        extra = ",SUM(ab) ab,SUM(g) g,SUM(gs) gs" if kind == "hitter" else ",0 ab,SUM(g) g,SUM(gs) gs"
        rows = conn.execute(f"SELECT player_id,year,team_id,SUM(war) war,SUM({sample}) sample {extra} "
                            f"FROM {table} WHERE split_id=1 GROUP BY player_id,year,team_id")
        annual = {}
        for row in rows:
            r = {k: (v if v is not None else 0) for k, v in dict(row).items()}
            club[kind][(r["player_id"], r["year"], r["team_id"])] = r
            a = annual.setdefault((r["player_id"], r["year"]),
                                  {"year": r["year"], "war": 0.0, "sample": 0.0, "ab": 0, "g": 0, "gs": 0})
            for k in ("war", "sample", "ab", "g", "gs"):
                a[k] += r[k]
        for (pid, _), s in annual.items():
            s["group"] = ("SP" if s["gs"] >= max(1, s["g"] * .5) else "RP") if kind == "pitcher" else "hitter"
            histories[kind][pid].append(s)
        for seasons in histories[kind].values():
            seasons.sort(key=lambda s: s["year"], reverse=True)
    return histories, club


def _build_empirical_spread(histories, current_year):
    """Completed-season rate errors, normalized to a reference workload.

    No current-year outcomes or future seasons enter any historical prediction.
    Only substantial target samples contribute; reduced remaining workload
    shrinks the resulting planning band to zero at season end.
    """
    errors = defaultdict(list)
    for kind, players in histories.items():
        for seasons in players.values():
            for s in seasons:
                if not _MIN_BACKTEST_YEAR <= s["year"] < current_year:
                    continue
                group = s["group"]
                minimum = 100 if kind == "hitter" else (50 if group == "SP" else 15)
                if s["sample"] < minimum:
                    continue
                rate = _prior_rate(seasons, group, s["year"])
                if rate is None:
                    continue
                unit = _UNITS[group]
                error = (s["war"] - rate * s["sample"]) / math.sqrt(s["sample"] / unit)
                errors[(group, _tier(rate * unit, _EDGES[group]))].append(error)
    spread = {}
    for key, values in errors.items():
        if len(values) < _MIN_BACKTEST_N:
            continue
        values.sort()
        n = len(values)
        spread[key] = {"p10": min(0, values[int((n - 1) * .10)]),
                       "p90": max(0, values[int((n - 1) * .90)]), "n": n}
    return spread


def _spread_for(spread, group, tier):
    for alt in (tier, tier - 1, tier + 1, tier - 2, tier + 2, tier - 3, tier + 3):
        if (group, alt) in spread:
            return spread[(group, alt)]
    return None


def _planning_bounds(baseline, remaining_work, group, spread):
    scale = math.sqrt(max(0, remaining_work) / _UNITS[group])
    # Explicit heuristic fallback only when completed history is insufficient.
    fallback = 1.5 if group != "RP" else .7
    return (baseline + (spread["p10"] if spread else -fallback) * scale,
            baseline + (spread["p90"] if spread else fallback) * scale)


def _games_played(conn, year, game_date, tids, gps):
    result = dict(conn.execute(
        "SELECT t,COUNT(*) FROM (SELECT home_team t FROM games WHERE played=1 AND game_type=0 "
        "AND date LIKE ? AND date<=? UNION ALL SELECT away_team FROM games WHERE played=1 "
        "AND game_type=0 AND date LIKE ? AND date<=?) GROUP BY t",
        (f"{year}%", game_date, f"{year}%", game_date)))
    try:
        for r in conn.execute("SELECT team_id,w,l,t FROM standings"):
            result.setdefault(r["team_id"], (r["w"] or 0) + (r["l"] or 0) + (r["t"] or 0))
    except sqlite3.OperationalError:
        pass
    return {tid: min(max(result.get(tid, 0), 0), gps) for tid in tids}


def _available_games(player, remaining):
    if not (player.get("is_on_dl") or player.get("is_on_dl60")):
        return remaining
    days = max(player.get("injury_left") or 0, player.get("injury_dl_left") or 0)
    return max(0.0, remaining - days) if 0 < days < 1000 else 0.0


def _active_roster_rows(conn, tids):
    qs = ",".join("?" for _ in tids)
    return [dict(r) for r in conn.execute(
        f"SELECT p.*,r.composite_score,r.tool_only_score FROM players p "
        f"LEFT JOIN latest_ratings r USING(player_id) WHERE p.team_id IN ({qs}) "
        "AND p.retired=0 AND COALESCE(p.free_agent,0)=0 AND p.level='1' "
        "AND COALESCE(p.designated_for_assignment,0)=0 "
        "AND (p.is_active=1 OR p.is_on_dl=1 OR p.is_on_dl60=1)", list(tids))]


def _confidence_label(current_weight, prior_sample, remaining):
    if remaining <= 0:
        return "Final"
    if prior_sample <= 0 and current_weight <= 0:
        return "Ratings-led"
    if current_weight < .1:
        return "Early"
    return "Established" if current_weight >= .6 else "Developing" if current_weight >= .25 else "Early"


def _salary_map(conn, year):
    from statsplusplus.data.retained_salary import get_retention_map
    from statsplusplus.data.minor_pay import exact_current_salary
    retention = get_retention_map(conn)
    uploaded = {}
    try:
        uploaded = {r["player_id"]: r["amount"] for r in conn.execute(
            "SELECT player_id,amount FROM salary_estimates WHERE year=?", (year,))}
    except sqlite3.OperationalError:
        pass
    result = {}
    for row in conn.execute("SELECT * FROM contracts"):
        r = dict(row)
        raw = r.get(f"salary_{min(r.get('current_year') or 0,14)}") or 0
        salary = exact_current_salary(raw, uploaded.get(r["player_id"]))
        result[r["player_id"]] = salary * (1 - retention.get(r["player_id"], 0))
    return result


def _remaining_workloads(players, histories, club, year, games, gps, league_dir, has_dh):
    """Use PHA's saved plan; infer other teams' workloads from current usage."""
    workloads = {}
    by_team = defaultdict(list)
    for p in players:
        by_team[p["team_id"]].append(p)
    plan = {}
    if league_dir.name.lower() == "ppl":
        from war_projection_queries import SEED, YEAR, load_overrides
        if year == YEAR:
            overrides = load_overrides(league_dir)
            plan = {pid: (spec, overrides.get(str(pid), {})) for pid, spec in SEED.items()}
    for tid, roster in by_team.items():
        gp = games[tid]
        remaining = max(0, gps - gp)
        if tid == 6 and plan:
            for p in roster:
                pid = p["player_id"]
                if pid not in plan:
                    continue
                spec, override = plan[pid]
                _, position, amount, _ = spec
                available = _available_games(p, remaining)
                if position in ("SP", "RP"):
                    work = float(override.get("ip", amount)) * available / gps
                else:
                    ab = float(override.get("ab", amount))
                    seasons = histories["hitter"].get(pid, [])
                    pa = sum(s["sample"] for s in seasons if year - 3 <= s["year"] <= year)
                    hist_ab = sum(s["ab"] for s in seasons if year - 3 <= s["year"] <= year)
                    ratio = min(1.5, max(1.0, pa / hist_ab)) if hist_ab else 1.1
                    work = ab * ratio * available / gps
                workloads[pid] = (work, "Saved role plan", available)
        for kind in ("hitter", "pitcher"):
            pool = [p for p in roster if (p["role"] in (11,12,13)) == (kind == "pitcher")]
            pool = [p for p in pool if p["player_id"] not in workloads]
            if not pool:
                continue
            observed_team = sum(s["sample"] for (_, y, t), s in club[kind].items() if y == year and t == tid)
            if kind == "hitter":
                # Remove ordinary pitcher batting from the hitter opportunity budget.
                pitcher_ids = {pid for pid, ss in histories["pitcher"].items()
                               if any(s["year"] == year and s["sample"] > 0 for s in ss)}
                observed_team -= sum(s["sample"] for (pid,y,t),s in club[kind].items()
                                     if y==year and t==tid and pid in pitcher_ids)
            per_game = observed_team / gp if gp else (9 if kind == "pitcher" else 37)
            per_game = min(10.5 if kind == "pitcher" else 44, max(7 if kind == "pitcher" else 25, per_game))
            budget = per_game * remaining
            # Expanded PHA rosters must not get an entire second team's
            # workload on top of the existing saved plan.
            if tid == 6 and plan:
                budget = max(0, budget - sum(workloads[p["player_id"]][0] for p in roster
                    if p["player_id"] in workloads and
                    (p["role"] in (11,12,13)) == (kind == "pitcher")))
            weights = []
            for p in pool:
                pid = p["player_id"]
                cur = club[kind].get((pid,year,tid), {})
                all_cur = next((s for s in histories[kind].get(pid,[]) if s["year"]==year), {})
                prior = next((s for s in histories[kind].get(pid,[]) if s["year"]<year), {})
                # All-club current usage helps newly traded players. No-sample
                # callups get a modest reserve share, never a full old workload.
                weight = cur.get("sample") or all_cur.get("sample") or max(2, prior.get("sample",0) * .10 * max(gp/gps,.1))
                weights.append(weight)
            total = sum(weights) or 1
            for p, weight in zip(pool, weights):
                available = _available_games(p, remaining)
                # Lost IL opportunities go to the available active players.
                availability = available / remaining if remaining else 0
                workloads[p["player_id"]] = (budget * weight / total * availability, "Inferred current usage", available)
            lost = budget - sum(workloads[p["player_id"]][0] for p in pool)
            healthy = [p for p in pool if _available_games(p, remaining) == remaining]
            denom = sum(weights[pool.index(p)] for p in healthy) or 1
            for p in healthy:
                pid = p["player_id"]; work, source, available = workloads[pid]
                workloads[pid] = (work + lost * weights[pool.index(p)] / denom, source, available)
    return workloads


def get_projected_war(team_id=None):
    from statsplusplus.evaluation.war import peak_war_from_score
    from statsplusplus.evaluation.constants import load_model_weights
    from statsplusplus.config.league_config import dollars_per_war, games_per_season
    import queries

    conn, cfg = get_db(), get_cfg()
    state = queries.get_state(); game_date = state["game_date"]; year = int(game_date[:4])
    tids = mlb_team_ids(); gps = games_per_season(cfg.league_dir)
    if not tids:
        return {"players": [], "team_banked": {}, "dollars_per_war": 0, "money_divisor": _money_divisor(),
                "backtest_buckets": [], "n_excluded_small_sample": 0, "n_excluded_no_track_record": 0}
    histories, club = _load_stats(conn)
    games = _games_played(conn, year, game_date, tids, gps)
    spread = _build_empirical_spread(histories, year)
    roster = _active_roster_rows(conn, tids)
    has_dh = cfg.has_dh
    workloads = _remaining_workloads(roster, histories, club, year, games, gps, cfg.league_dir, has_dh)
    salaries = _salary_map(conn, year)
    weights = load_model_weights(cfg.league_dir)
    names, abbrs = team_names_map(), team_abbr_map(); dpw = dollars_per_war(cfg.league_dir)
    team_banked = defaultdict(float)
    contributors = defaultdict(set)
    for kind in club:
        for (pid,y,tid), s in club[kind].items():
            if y==year and tid in tids:
                team_banked[tid] += s["war"]
                contributors[tid].add(pid)
    players_out = []
    for p in roster:
        pid, tid = p["player_id"], p["team_id"]
        if team_id and tid != team_id:
            continue
        pitcher = p["role"] in (11,12,13)
        kind = "pitcher" if pitcher else "hitter"
        group = "SP" if p["role"] == 11 else "RP" if pitcher else "hitter"
        bucket = group if pitcher else _POS.get(p["pos"], "DH")
        seasons = histories[kind].get(pid, [])
        current = next((s for s in seasons if s["year"]==year), {})
        cur_war, sample = current.get("war",0), current.get("sample",0)
        prior = [s for s in seasons if s["year"]<year]
        score = p.get("tool_only_score") or p.get("composite_score")
        tool = peak_war_from_score(score, bucket, weights) / _UNITS[group] if score is not None else 0.0
        rate = _prior_rate(seasons, group, year, tool)
        rate, confidence = _forecast_rate(rate, cur_war, sample, group)
        work, workload_source, available = workloads.get(pid, (0.0, "No remaining assignment", 0))
        future = rate * work
        # Include pitcher batting as a separate component, not a two-way veto.
        other_kind = "hitter" if pitcher else "pitcher"
        other_current = next((s for s in histories[other_kind].get(pid, []) if s["year"] == year), {})
        secondary_current = other_current.get("war", 0)
        secondary_future = 0.0
        if pitcher and (not has_dh or other_current.get("sample", 0) >= 20):
            bat_seasons = histories["hitter"].get(pid, [])
            bat_cur = next((s for s in bat_seasons if s["year"]==year), {})
            secondary_current = bat_cur.get("war",0)
            recent_bat = [s for s in bat_seasons if year-3 <= s["year"] <= year]
            recent_pit = [s for s in seasons if year-3 <= s["year"] <= year]
            bat_sample = sum(s["sample"] for s in recent_bat)
            pit_sample = sum(s["sample"] for s in recent_pit)
            batting_ratio = bat_sample / pit_sample if pit_sample else (.35 if group=="SP" else .05)
            bat_rate = _prior_rate(bat_seasons,"hitter",year,0.0)
            bat_rate, _ = _forecast_rate(bat_rate,secondary_current,bat_cur.get("sample",0),"hitter")
            secondary_future = bat_rate * work * batting_ratio
        banked = cur_war + secondary_current
        future += secondary_future
        baseline = banked + future
        tier = _tier(rate * _UNITS[group], _EDGES[group])
        empirical = _spread_for(spread,group,tier)
        floor, ceiling = _planning_bounds(baseline, work, group, empirical)
        # Secondary batting uncertainty is small but must not disappear.
        if pitcher and secondary_future:
            extra = .25 * math.sqrt(work / _UNITS[group])
            floor -= extra; ceiling += extra
        remaining = max(0,gps-games[tid])
        prior_sample = sum(s["sample"] for s in prior if year-s["year"] <= 3)
        status = "IL" if p.get("is_on_dl") or p.get("is_on_dl60") else "Active"
        notes = "" if prior_sample else "No recent MLB track record; ratings-led prior."
        if sample < (100 if not pitcher else 30):
            notes += " Small current-season sample; strongly regressed."
        if status == "IL":
            notes += " IL availability is estimated from days remaining; unknown return dates receive no additional workload."
        salary = salaries.get(pid,0)
        team_current = club[kind].get((pid,year,tid),{}).get("war",0)
        team_current += club[other_kind].get((pid,year,tid),{}).get("war",0)
        value = baseline * dpw
        players_out.append({
            "pid":pid,"name":p["name"],"team_id":tid,"team_abbr":abbrs.get(tid,"?"),
            "team_name":names.get(tid,f"Team {tid}"),"bucket":bucket,"group":"pitcher" if pitcher else "hitter",
            "age":p["age"],"status":status,"notes":notes.strip(),
            "season_pct":round(games[tid]/gps*100,1),"confidence":_confidence_label(confidence,prior_sample,remaining),
            "current_war":round(banked,2),"team_current_war":team_current,
            "current_sample":round(sample,1),"sample_unit":"IP" if pitcher else "PA",
            "prior_war":round(prior[0]["war"],2) if prior else None,"prior_year":prior[0]["year"] if prior else None,
            "remaining_workload":round(work,1),"workload_source":workload_source,
            "available_games":round(available,1),"remaining_war":future,
            "baseline_war":round(baseline,2),"floor_war":round(floor,2),"ceiling_war":round(ceiling,2),
            "baseline_value":round(value),"floor_value":round(floor*dpw),"ceiling_value":round(ceiling*dpw),
            "salary":round(salary),"surplus":round(value-salary),
            "observed_dpw":round(salary/baseline) if baseline>0 else None,"spread_n":empirical["n"] if empirical else 0,
        })
    players_out.sort(key=lambda p:(-p["baseline_war"],p["name"]))
    return {"players":players_out,"team_banked":dict(team_banked),
            "team_contributors":{tid:len(ids) for tid,ids in contributors.items()},
            "team_games":games,"games_per_season":gps,"game_date":game_date,
            "dollars_per_war":dpw,"money_divisor":_money_divisor(),
            "n_excluded_small_sample":0,"n_excluded_no_track_record":0,
            "backtest_buckets":[dict(group=g,tier=t,**s) for (g,t),s in sorted(spread.items())],
            "calibration":{"first_target_year":_MIN_BACKTEST_YEAR,"last_target_year":year-1,
                           "method":"Completed-season rate-error planning bands; independent team aggregation, not validated team percentiles."}}


def build_team_projection_table(pw_data, standings=None, names=None, abbrs=None):
    """All WAR banked by each club plus its current roster's remaining forecast."""
    standings, names, abbrs = standings or {}, names or {}, abbrs or {}
    agg = {}
    for p in pw_data.get("players",[]):
        a = agg.setdefault(p["team_id"],dict(n=0,cur=0.0,base=0.0,dn=0.0,up=0.0,val=0.0,sal=0.0,sur=0.0,remaining=0.0))
        a["n"]+=1; a["cur"]+=p["current_war"];a["base"]+=p["baseline_war"]
        a["remaining"]+=p.get("remaining_war",p["baseline_war"]-p["current_war"])
        a["dn"]+=(p["baseline_war"]-p["floor_war"])**2
        a["up"]+=(p["ceiling_war"]-p["baseline_war"])**2
        a["val"]+=p["baseline_value"];a["sal"]+=p["salary"];a["sur"]+=p["surplus"]
    out=[]
    for tid,a in agg.items():
        banked=pw_data.get("team_banked",{}).get(tid,a["cur"])
        baseline=banked+a["remaining"] if "team_banked" in pw_data else a["base"]
        value=baseline*pw_data["dollars_per_war"] if "dollars_per_war" in pw_data else a["val"]
        w,l=standings.get(tid,(None,None));gp=(w or 0)+(l or 0)
        out.append(dict(team_id=tid,name=names.get(tid,f"Team {tid}"),abbr=abbrs.get(tid,"?"),
            w=w,l=l,pct=round(w/gp,3) if gp else None,n=a["n"],
            contributors=pw_data.get("team_contributors",{}).get(tid,a["n"]),
            current_war=round(banked,1),remaining_war=round(a["remaining"],1),baseline_war=round(baseline,1),
            floor_war=round(baseline-math.sqrt(a["dn"]),1),ceiling_war=round(baseline+math.sqrt(a["up"]),1),
            baseline_value=round(value),salary=round(a["sal"]),surplus=round(value-a["sal"]),
            observed_dpw=round(a["sal"]/baseline) if baseline>0 else None))
    out.sort(key=lambda r:-r["baseline_war"])
    for i,r in enumerate(out,1):r["rank"]=i
    return out


def get_team_projection_table(pw_data=None):
    data=pw_data if pw_data is not None else get_projected_war()
    conn=get_db()
    standings={r["team_id"]:(r["w"],r["l"]) for r in conn.execute("SELECT team_id,w,l FROM standings")}
    return build_team_projection_table(data,standings,team_names_map(),team_abbr_map())
