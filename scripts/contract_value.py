"""
contract_value.py — Contract surplus/deficit breakdown for any player in the league.
Usage:
  python3 scripts/contract_value.py <player_id>
  python3 scripts/contract_value.py <name search>
"""

import json, os, sys
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from statsplusplus.config.league_context import get_league_dir, get_active_league_slug
from statsplusplus.config.league_config import LeagueConfig
from statsplusplus.config.league_config import dollars_per_war as _dollars_per_war_pkg
from statsplusplus.config.league_config import league_minimum as _league_minimum_pkg
from statsplusplus.data.db import get_connection
from statsplusplus.data.retained_salary import get_retention as _get_retention, effective_retention as _effective_retention
from statsplusplus.utils.positions import assign_bucket
from statsplusplus.evaluation.war import peak_war_from_score as peak_war_from_ovr, aging_mult, stat_peak_war
from statsplusplus.evaluation.arb import estimate_control as _estimate_control_pkg, arb_salary as _arb_salary, arb_salary_perpetual as _arb_salary_perp
from statsplusplus.evaluation.constants import \
    PEAK_AGE_PITCHER, PEAK_AGE_HITTER, \
    NO_TRACK_RECORD_DISCOUNT, MLB_SCARCITY
from statsplusplus.evaluation.constants import load_model_weights

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

# Resolve league context once at module level (CLI default — refreshed by
# _ensure_league_context() below when called from the long-running web
# server, where get_active_league_slug()'s global default can be stale or
# simply wrong for the request's actual active league).
_league_dir = get_league_dir(get_active_league_slug())
_cfg = LeagueConfig(base_dir=_league_dir)
_weights = load_model_weights(_league_dir)
ARB_PCT = _weights.arb_pct


def _ensure_league_context(league_dir=None):
    """Refresh module-level league context if it doesn't match league_dir.

    contract_value.py resolves its league context once at import time —
    fine for the CLI (one process, one league), but this module is also
    imported into the Flask web server, which stays alive across requests
    for *different* leagues (multi-league support, session-scoped active
    league). Without this, every trade valuation after the first uses
    whichever league happened to be active when this module was first
    imported — silently 404ing for players that don't exist in that
    league's DB, or worse, computing surplus with the wrong league's
    $/WAR, minimum salary, and model weights for players whose ID
    coincidentally also exists there.
    """
    global _league_dir, _cfg, _weights, ARB_PCT, _state_cache, _perp_arb_model_cache
    target = league_dir or get_league_dir(get_active_league_slug())
    # Always refresh when an explicit league_dir is given (web callers) —
    # not just on a change from the current target. The module-level state
    # set at import time can itself be stale (e.g. computed before other
    # startup side effects settle), and if that stale state's league
    # happens to equal the caller's target, a change-only check would
    # never clear it. Explicit callers always want a guaranteed-fresh read;
    # the CLI's implicit (league_dir=None) resolution keeps the cheaper
    # change-only check since it's a single-invocation process anyway.
    if target != _league_dir or league_dir is not None:
        _league_dir = target
        _cfg = LeagueConfig(base_dir=_league_dir)
        _weights = load_model_weights(_league_dir)
        ARB_PCT = _weights.arb_pct
        _state_cache = {}
        _perp_arb_model_cache = {}

# Local wrappers to maintain no-arg calling convention used throughout this file
def dollars_per_war():
    return _dollars_per_war_pkg(_league_dir)


def _peak_age(bucket):
    """Per-league peak age (MODEL_PARAMS override in model_weights.json,
    falling back to the PEAK_AGE_PITCHER/PEAK_AGE_HITTER defaults).
    Empirically derived per-league from real career-WAR trajectories
    (2026-09-30) — see PEAK_AGE_HITTER/PEAK_AGE_PITCHER for the shared
    unvalidated default this overrides."""
    is_pitcher = bucket in ("SP", "RP")
    key = "PEAK_AGE_PITCHER" if is_pitcher else "PEAK_AGE_HITTER"
    default = PEAK_AGE_PITCHER if is_pitcher else PEAK_AGE_HITTER
    return _weights.get_param(key, default)

def league_minimum():
    return _league_minimum_pkg(_league_dir)

def estimate_control(conn, player_id, age, salary, bucket=None):
    return _estimate_control_pkg(conn, player_id, age, salary,
                                  min_sal=league_minimum(),
                                  perpetual_arb=_cfg.perpetual_arb,
                                  bucket=bucket)

# Override load_stat_history to pass league's DH rule
from statsplusplus.evaluation.war import load_stat_history as _load_stat_history_pkg

_stat_history_cache = {}


def load_stat_history(conn, game_date):
    """Season-stat history for WAR projection. Cached per (database file state,
    game date): contract_value() is called hundreds of times per page when the
    caller doesn't pass its own history, and rebuilding it each time took ~80 ms
    x ~70 misses (5+ s) on the team page. The key includes the DB file's mtime
    and size, so a refresh/import invalidates it automatically."""
    import os
    try:
        db_file = conn.execute("PRAGMA database_list").fetchone()[2]
        st = os.stat(db_file)
        key = (db_file, st.st_mtime_ns, st.st_size, game_date)
    except Exception:
        key = None
    if key is not None and key in _stat_history_cache:
        return _stat_history_cache[key]
    res = _load_stat_history_pkg(conn, game_date, dh_rule=_cfg.settings.get("dh_rule", "Universal DH"))
    if key is not None:
        _stat_history_cache.clear()      # keep one entry: old states are dead weight
        _stat_history_cache[key] = res
    return res

_state_cache = {}
_perp_arb_model_cache = {}


def _load_perp_arb_model():
    """Load calibrated perpetual arb salary model from model_weights.json.

    Returns the model dict (with "curve" key) or None if not calibrated.
    Cached after first load.
    """
    if "model" not in _perp_arb_model_cache:
        try:
            mw_path = _league_dir / "config" / "model_weights.json"
            if mw_path.exists():
                mw = json.load(open(mw_path))
                _perp_arb_model_cache["model"] = mw.get("ARB_SALARY_MODEL")
            else:
                _perp_arb_model_cache["model"] = None
        except Exception:
            _perp_arb_model_cache["model"] = None
    return _perp_arb_model_cache["model"]

def _get_state():
    # Re-read if the cache is empty OR missing game_date: a prior read could
    # have raced a non-atomic state.json write and cached a partial dict,
    # which would otherwise never self-heal for the life of the process.
    if not _state_cache or "game_date" not in _state_cache:
        state_path = _league_dir / "config" / "state.json"
        with open(state_path) as f:
            _state_cache.clear()
            _state_cache.update(json.load(f))
    return _state_cache

KEY_MAP = {
    "pot_fst":"PotFst","pot_snk":"PotSnk","pot_crv":"PotCrv","pot_sld":"PotSld",
    "pot_chg":"PotChg","pot_splt":"PotSplt","pot_cutt":"PotCutt","pot_circhg":"PotCirChg",
    "pot_scr":"PotScr","pot_frk":"PotFrk","pot_kncrv":"PotKncrv","pot_knbl":"PotKnbl",
    "pot_c":"PotC","pot_ss":"PotSS","pot_second_b":"Pot2B","pot_third_b":"Pot3B",
    "pot_first_b":"Pot1B","pot_lf":"PotLF","pot_cf":"PotCF","pot_rf":"PotRF",
    "stm":"Stm","ovr":"Ovr","pot":"Pot",
    "c":"C","ss":"SS","second_b":"2B","third_b":"3B","first_b":"1B",
    "lf":"LF","cf":"CF","rf":"RF",
}


def _resolve(conn, query):
    try:
        pid = int(query)
        row = conn.execute("SELECT player_id, name, age FROM players WHERE player_id=?", (pid,)).fetchone()
    except ValueError:
        row = conn.execute(
            "SELECT player_id, name, age FROM players WHERE name LIKE ? AND level=1 LIMIT 1",
            (f"%{query}%",)
        ).fetchone()
    if not row:
        return None

    pid, name, age = row["player_id"], row["name"], row["age"]
    r = conn.execute(
        "SELECT * FROM ratings WHERE player_id=? ORDER BY snapshot_date DESC LIMIT 1", (pid,)
    ).fetchone()
    if not r:
        return None

    rat = dict(r)
    for db_key, api_key in KEY_MAP.items():
        if db_key in rat:
            rat[api_key] = rat[db_key]

    # Prefer composite_score/ceiling_score over OVR/POT when available
    ovr = rat.get("composite_score") or rat.get("ovr") or 0
    pot = rat.get("true_ceiling") or rat.get("ceiling_score") or rat.get("pot") or 0

    p = conn.execute("SELECT role, pos FROM players WHERE player_id=?", (pid,)).fetchone()
    rat["_role"] = "starter"  if p and str(p["role"]) == "11" else \
                   "reliever" if p and str(p["role"]) in ("12","13") else "position_player"
    rat["Pos"] = str(p["pos"]) if p else "0"

    bucket = assign_bucket(rat, use_pot=False)
    return pid, name, age, ovr, pot, bucket


def contract_value(player_id, retention_pct=0.0, _conn=None, _hist=None, league_dir=None,
                    pace_war_override=None):
    """
    Programmatic interface for trade_calculator. Returns surplus dict or None.
    retention_pct: fraction of salary the sending team retains.

    For 1yr contracts, estimates remaining team control (pre-arb + arb years)
    and projects salary schedule accordingly.

    Optional _conn/_hist for batch mode (avoids repeated DB/stat loading).
    _hist = (bat_hist, pit_hist, two_way) tuple from load_stat_history().
    league_dir: explicit league to value against — pass this from any
    caller that runs inside the web server, where the module-level default
    can be stale (see _ensure_league_context).

    pace_war_override (2026-09-30): substitutes this value for the normal
    stat_peak_war() output — i.e. "if this player's current hot/cold pace
    were his true established talent level going forward" — and lets the
    rest of the engine (ratings/stat blend, aging curve, years-to-peak,
    per-year breakdown) run unchanged on top of it. Used by the "on pace
    for a historic season" surplus recalc (see war_pace.py /
    player_queries.py) — deliberately feeds the whole remaining
    contract/control window, not just the current season, since that's
    what a sustained new talent level would actually be worth.
    """
    _ensure_league_context(league_dir)
    conn = _conn or get_connection(_league_dir)
    result = _resolve(conn, str(player_id))
    if not result:
        return None

    pid, name, age, ovr, pot, bucket = result
    state = _get_state()
    game_date = state["game_date"]
    game_year = int(game_date[:4])
    from statsplusplus.data.player_stage import pending_draft_assignment_ids
    if pending_draft_assignment_ids(conn, game_year, player_id=pid):
        if _conn is None:
            conn.close()
        return None
    # Salary another team already covers on this contract (OOTP "Retained Salary")
    # follows the player wherever he goes, so it applies on top of any
    # hypothetical retention a trade is being valued with.
    standing_retention = _get_retention(conn, pid)
    retention_pct = _effective_retention(standing_retention, retention_pct)
    c = conn.execute("SELECT * FROM contracts WHERE player_id=?", (pid,)).fetchone()
    # A released player keeps a contracts ROW (all zeros — years=0 etc.),
    # it isn't deleted, so "if not c" alone never catches this. Confirmed
    # bug: Bryan Yariv/Zack Miller both had a real (all-zero) contracts
    # row after release, so `c` was truthy and `years_total = c["years"]`
    # came out 0 — remaining = 0, the for-loop below never ran, and
    # surplus was silently stuck at 0 despite them clearly being
    # above-replacement players (Add Candidates showed $0 surplus; the
    # player page's Valuation tab was blank).
    if not c or not c["years"]:
        # Either case — no row, or a real-but-empty one — is only worth
        # valuing if this is a genuine free agent (released, unsigned);
        # anything else (retired, amateur) has no real contract for a
        # legitimate reason and should stay None. Assume the "aggressive
        # one-year prove-it offer" scenario (a fresh league-minimum 1yr
        # deal) and let the existing years_total==1 control-estimation
        # path below project forward from there — the same logic already
        # used for a real 1yr contract.
        p_status = conn.execute(
            "SELECT free_agent, retired, team_id FROM players WHERE player_id=?", (pid,)
        ).fetchone()
        is_free_agent = bool(p_status and p_status["free_agent"] == 1
                              and p_status["retired"] == 0 and p_status["team_id"] == 0)
        if not is_free_agent:
            return None
        c = {
            "years": 1, "current_year": 0, "salary_0": league_minimum(),
            "no_trade": 0, "last_year_team_option": 0, "last_year_player_option": 0,
        }

    if _hist:
        bat_hist, pit_hist = _hist[0], _hist[1]
        two_way = _hist[2] if len(_hist) > 2 else set()
    else:
        bat_hist, pit_hist, two_way = load_stat_history(conn, game_date)
    stat_war = pace_war_override if pace_war_override is not None else \
        stat_peak_war(pid, bucket, bat_hist, pit_hist, two_way=two_way)
    ratings_war = peak_war_from_ovr(ovr, bucket)
    no_track_record = stat_war is None
    if stat_war is None:
        pw = ratings_war * NO_TRACK_RECORD_DISCOUNT
    elif ratings_war > stat_war and age < _peak_age(bucket):
        peak_age = _peak_age(bucket)
        rtg_w = min(0.5, max(0, (peak_age - age) / (peak_age - 21)))
        pw = rtg_w * ratings_war + (1 - rtg_w) * stat_war
    elif ratings_war < stat_war and age > _peak_age(bucket):
        decline_start = _peak_age(bucket)
        age_w = min(1.0, (age - decline_start) / 5)
        gap_ratio = (stat_war - ratings_war) / stat_war if stat_war > 0 else 0
        rtg_w = min(0.75, age_w * gap_ratio)
        pw = rtg_w * ratings_war + (1 - rtg_w) * stat_war
    else:
        pw = stat_war

    dpw     = dollars_per_war()
    min_sal = league_minimum()
    from statsplusplus.evaluation.constants import MLB_SCARCITY
    scarcity = MLB_SCARCITY.get(bucket, 1.0)

    years_total  = c["years"]
    current_year = c["current_year"] or 0
    remaining    = years_total - current_year

    # Check for pending contract extension
    try:
        ext = conn.execute("SELECT * FROM contract_extensions WHERE player_id=?", (pid,)).fetchone()
    except Exception:
        ext = None
    ext_start = None  # index in breakdown where extension kicks in

    # For 1yr contracts, estimate full team control period
    ctrl_type = "contract"
    pre_arb_left = 0
    if ext and ext["years"] > 0:
        # Extension exists — use current contract remaining + extension years
        ext_start = remaining
        remaining += ext["years"]
        ctrl_type = "extension"
    elif years_total == 1:
        est_ctrl, est_sals, est_pre_arb = estimate_control(conn, pid, age, c["salary_0"] or 0, bucket=bucket)
        if est_ctrl and est_ctrl > 1:
            remaining = est_ctrl
            pre_arb_left = est_pre_arb or 0
            ctrl_type = "estimated"

    peak_age        = _peak_age(bucket)
    use_incremental = stat_war is not None and age > peak_age
    base_mult       = aging_mult(age, bucket) if use_incremental else 1.0

    # Development ramp: for players below peak age with Pot > Ovr,
    # project Ovr growth toward Pot over remaining years to peak.
    dev_ramp = (not use_incremental and pot > ovr and age < peak_age)
    years_to_peak = max(1, peak_age - age)

    SENSITIVITY = {"pessimistic": 0.85, "base": 1.00, "optimistic": 1.15}
    totals   = {s: 0.0 for s in SENSITIVITY}
    breakdown = []

    # Real per-year figures from an uploaded "Team Salary" export (see
    # custom_upload.import_team_salary) override the formula estimate below
    # wherever they cover a given calendar year — most valuable for
    # arbitration years, where the game's own number replaces our guess.
    uploaded_salary = {}
    try:
        for row in conn.execute(
                "SELECT year, amount FROM salary_estimates WHERE player_id=?", (pid,)):
            uploaded_salary[row["year"]] = row["amount"]
    except Exception:
        pass

    # For perpetual arb: track cumulative career WAR (used by salary model)
    _career_war_accum = 0.0
    try:
        if _cfg.perpetual_arb:
            # Sum prior career WAR from stats
            _cw_bat = conn.execute(
                "SELECT COALESCE(SUM(war), 0) FROM mlb_batting_stats WHERE player_id=? AND split_id=1",
                (pid,)).fetchone()[0]
            _cw_pit = conn.execute(
                "SELECT COALESCE(SUM((war + COALESCE(ra9war, war))/2.0), 0) FROM mlb_pitching_stats WHERE player_id=? AND split_id=1",
                (pid,)).fetchone()[0]
            _career_war_accum = (_cw_bat or 0) + (_cw_pit or 0)
    except Exception:
        pass

    for i in range(remaining):
        a = age + i

        if use_incremental:
            curr_mult = aging_mult(a, bucket)
            war_base  = pw * (curr_mult / base_mult) if base_mult > 0 else 0
        elif dev_ramp and i > 0:
            # Linearly ramp Ovr toward Pot, capping at peak age
            progress = min(i / years_to_peak, 1.0)
            proj_ovr = ovr + (pot - ovr) * progress
            ratings_war = peak_war_from_ovr(proj_ovr, bucket) * aging_mult(a, bucket)
            # Blend stat history with ratings projection — decays at 0.5^year
            if stat_war is not None:
                stat_weight = 0.5 ** i
                war_base = stat_weight * stat_war + (1 - stat_weight) * ratings_war
            else:
                # No track record: discount ratings projection
                war_base = ratings_war * 0.5
        else:
            war_base = pw * aging_mult(a, bucket)
        # Floor WAR at 0 — a team can always release/DFA a player
        war_base = max(war_base, 0.0)

        # Determine salary for this year
        if ctrl_type == "estimated" and i > 0:
            # Year 0 uses actual contract salary; future years are projected
            if _cfg.perpetual_arb:
                # Perpetual arb: salary based on career WAR accumulation + ceiling
                # Salary can decrease if WAR declines. No pre-arb concept.
                _perp_model = _load_perp_arb_model()
                _career_war_accum += war_base
                sal_full = _arb_salary_perp(a, war_base, dpw, min_sal,
                                            career_war=_career_war_accum, model=_perp_model)
            elif i < pre_arb_left:
                sal_full = min_sal
            else:
                arb_yr = i - pre_arb_left + 1  # 1-indexed
                prior = breakdown[-1]["salary_full"] if breakdown else min_sal
                sal_full = _arb_salary(ovr, bucket, arb_yr, prior, min_sal)
            # Non-tender / diminishing surplus gate:
            # FA leagues: truncate when salary > 2× market value (non-tender)
            # Perpetual arb: truncate when surplus per year drops below 30% of
            #   year-1 surplus (diminishing returns — remaining years add little
            #   value). Only fires after year 2 to avoid early truncation for
            #   players still developing.
            mkt_val = war_base * dpw * scarcity
            if _cfg.perpetual_arb:
                yr_surplus = mkt_val - sal_full
                if (i >= 3 and breakdown and breakdown[0].get("surplus", 0) > 0
                        and yr_surplus < breakdown[0]["surplus"] * 0.30):
                    break
            else:
                if i >= pre_arb_left and sal_full > max(mkt_val * 2, min_sal):
                    break
        elif ext_start is not None and i >= ext_start:
            ext_idx = i - ext_start
            sal_full = ext[f"salary_{ext_idx}"] if ext_idx < 15 else min_sal
            sal_full = sal_full or min_sal
        else:
            idx = current_year + i
            sal_full = c[f"salary_{idx}"] if idx < 15 else min_sal
            sal_full = sal_full or min_sal

        if (game_year + i) in uploaded_salary:
            sal_full = uploaded_salary[game_year + i]

        sal_net = sal_full * (1 - retention_pct)

        mkt = war_base * dpw * scarcity
        for scenario, mult in SENSITIVITY.items():
            totals[scenario] += war_base * mult * dpw * scarcity - sal_net

        breakdown.append({
            "year": game_year + i, "age": a,
            "war_base": round(war_base, 2),
            "market_value": round(mkt),
            "salary_full": sal_full,
            "salary_net": round(sal_net),
            "surplus": round(mkt - sal_net),
        })

    actual_years = len(breakdown)
    flags = []
    if standing_retention:           flags.append(f"{standing_retention * 100:.0f}% of salary retained by prior team")
    if c["no_trade"]:                flags.append("NTC")
    if c["last_year_team_option"]:   flags.append(f"team option yr {years_total}")
    if c["last_year_player_option"]: flags.append(f"player option yr {years_total}")
    if ctrl_type == "estimated":     flags.append(f"~{actual_years}yr control (estimated)")
    if ctrl_type == "extension":     flags.append(f"+{ext['years']}yr extension")

    return {
        "player_id": pid, "name": name, "bucket": bucket, "age": age, "ovr": ovr,
        "years_left": actual_years, "retention_pct": retention_pct, "flags": flags,
        "breakdown": breakdown,
        "total_surplus": {s: round(v) for s, v in totals.items()},
    }


def contract_surplus_horizons(player_id, game_year, _conn=None, _hist=None, league_dir=None):
    """Current-year, next-year, and 3-year (years 1-3 ahead) surplus for an
    MLB contract player — same real per-year breakdown contract_value()
    already builds (real salary where known, projected arb/perpetual-arb
    cost where estimated), just sliced by calendar year instead of shown as
    the full multi-year table. Mirrors _surplus_horizons() in
    player_queries.py, which does the identical slice for the player page.

    Returns (current, next, three_year), or (None, None, None) if this
    player has no contract breakdown at all.
    """
    result = contract_value(player_id, _conn=_conn, _hist=_hist, league_dir=league_dir)
    if not result or not result.get("breakdown"):
        return None, None, None
    by_year = {b["year"]: b["surplus"] for b in result["breakdown"]}
    current = by_year.get(game_year)
    nxt = by_year.get(game_year + 1)
    three_yr_years = [y for y in (game_year + 1, game_year + 2, game_year + 3) if y in by_year]
    three_yr = sum(by_year[y] for y in three_yr_years) if three_yr_years else None
    return current, nxt, three_yr


def get_player_info(player_id):
    """Legacy shim for trade_calculator compatibility."""
    conn = get_connection(_league_dir)
    return _resolve(conn, str(player_id))


def contract_breakdown(query):
    conn = get_connection(_league_dir)
    result = _resolve(conn, query)
    if not result:
        print(f"Player not found: {query}")
        return

    pid, name, age, ovr, pot, bucket = result

    c = conn.execute("SELECT * FROM contracts WHERE player_id=?", (pid,)).fetchone()
    if not c:
        print(f"{name} has no active contract.")
        return

    state     = _get_state()
    game_date = state["game_date"]
    game_year = int(game_date[:4])

    bat_hist, pit_hist, two_way = load_stat_history(conn, game_date)
    stat_war = stat_peak_war(pid, bucket, bat_hist, pit_hist, two_way=two_way)
    ovr_war  = peak_war_from_ovr(ovr, bucket)
    pw       = stat_war if stat_war is not None else ovr_war
    source   = "stat-weighted" if stat_war is not None else "Ovr-based"
    if pid in two_way:
        source += " (two-way)"

    dpw     = dollars_per_war()
    min_sal = league_minimum()
    from statsplusplus.evaluation.constants import MLB_SCARCITY
    scarcity = MLB_SCARCITY.get(bucket, 1.0)

    years_total  = c["years"]
    current_year = c["current_year"] or 0
    remaining    = years_total - current_year

    peak_age        = _peak_age(bucket)
    use_incremental = stat_war is not None and age > peak_age
    base_mult       = aging_mult(age, bucket) if use_incremental else 1.0

    flags = []
    if c["no_trade"]:                flags.append("NTC")
    if c["last_year_team_option"]:   flags.append(f"team option yr {years_total}")
    if c["last_year_player_option"]: flags.append(f"player option yr {years_total}")

    stored = conn.execute(
        "SELECT surplus FROM player_surplus WHERE player_id=? AND eval_date=?",
        (pid, game_date)
    ).fetchone()

    div_flag = ""
    if stat_war is not None and abs(stat_war - ovr_war) > 1.5:
        dir_ = "above" if stat_war > ovr_war else "below"
        div_flag = f"  ⚠  Stat WAR ({stat_war:.1f}) is {dir_} Ovr-based estimate ({ovr_war:.1f}) — review manually\n"

    print(f"\n{name} | {bucket} | Age {age} | Ovr {ovr} Pot {pot}")
    print(f"Peak WAR: {pw:.2f}/yr ({source}) | $/WAR: ${dpw/1e6:.2f}M" +
          (f" × {scarcity:.2f} scarcity" if scarcity != 1.0 else ""))
    if div_flag:
        print(div_flag, end="")
    if flags:
        print(f"Contract flags: {', '.join(flags)}")
    print(f"{years_total}yr contract, year {current_year} of {years_total} — {remaining} years remaining\n")

    print(f"{'Year':<6} {'Age':<5} {'Salary':>10} {'Proj WAR':>9} {'Value':>10} {'Surplus':>10}")
    print("-" * 56)

    total_sal = total_val = total_sur = 0
    for i in range(remaining):
        idx = current_year + i
        if idx >= 15:
            break
        sal = c[f"salary_{idx}"] or min_sal
        yr  = game_year + i
        a   = age + i

        if use_incremental:
            curr_mult = aging_mult(a, bucket)
            war = pw * (curr_mult / base_mult) if base_mult > 0 else 0
        else:
            war = pw * aging_mult(a, bucket)

        val = war * dpw * scarcity
        sur = val - sal
        total_sal += sal; total_val += val; total_sur += sur

        opt = " <- player opt" if (c["last_year_player_option"] and i == remaining - 1) else \
              " <- team opt"   if (c["last_year_team_option"]   and i == remaining - 1) else ""
        print(f"{yr:<6} {a:<5} {sal/1e6:>9.1f}M {war:>8.1f}  {val/1e6:>9.1f}M {sur/1e6:>+10.1f}M{opt}")

    print("-" * 56)
    print(f"{'TOTAL':<11} {total_sal/1e6:>9.1f}M {'':>9} {total_val/1e6:>9.1f}M {total_sur/1e6:>+10.1f}M")
    if stored:
        print(f"\nStored surplus (fv_calc): ${stored['surplus']/1e6:.1f}M")


if __name__ == "__main__":
    if len(sys.argv) < 2:
        print("Usage: python3 scripts/contract_value.py <player_id or name>")
        sys.exit(1)
    contract_breakdown(" ".join(sys.argv[1:]))
