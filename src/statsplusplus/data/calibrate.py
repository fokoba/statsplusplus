#!/usr/bin/env python3
"""
calibrate.py — Derive league-specific valuation tables from actual data.

Produces config/model_weights.json with:
  - OVR_TO_WAR: position-specific Ovr→WAR regression (slope + intercept)
  - FV_TO_PEAK_WAR: derived from OVR_TO_WAR by mapping FV→expected peak Ovr
  - ARB_PCT: arb salary as fraction of market value by arb year
  - SCARCITY_MULT: FA availability by Pot grade (mid-season only)

Falls back to constants.py defaults when insufficient data.

Usage: python3 -m statsplusplus.data.calibrate [--dry-run]   (or: spp-calibrate)
"""

import json, os, sys, math
from collections import defaultdict
from pathlib import Path

# Ensure project root is on path for statsplus.client (used by refresh)
_PROJECT_ROOT = str(Path(__file__).resolve().parent.parent.parent.parent)
if _PROJECT_ROOT not in sys.path:
    sys.path.insert(0, _PROJECT_ROOT)

from statsplusplus.data.db import get_connection as _get_connection, init_schema as _init_schema
from statsplusplus.config.league_context import get_league_dir
from statsplusplus.config.league_config import LeagueConfig
from statsplusplus.utils.positions import assign_bucket
from statsplusplus.config.ratings import norm as _norm_pkg
from statsplusplus.evaluation.composite import defensive_score as _def_score_pkg
from statsplusplus.evaluation.constants import DEFENSIVE_WEIGHTS, OVR_TO_WAR_DEFAULT as OVR_TO_WAR, \
    FV_TO_PEAK_WAR_DEFAULT as FV_TO_PEAK_WAR, FV_TO_PEAK_WAR_RP_DEFAULT as FV_TO_PEAK_WAR_RP, \
    ARB_PCT_DEFAULT as ARB_PCT, SCARCITY_MULT_DEFAULT as SCARCITY_MULT, \
    MIN_REGRESSION_N, CALIBRATION_YEARS, DEFAULT_DOLLARS_PER_WAR, DEFAULT_MINIMUM_SALARY

_cfg = LeagueConfig()
_scale = _cfg.ratings_scale

def norm(val):
    return _norm_pkg(val, _scale)

def defensive_score(p, bucket):
    return _def_score_pkg(p, bucket, _scale)

from statsplusplus.data.evaluation_engine import (
    derive_tool_weights, normalize_coefficients, recombine_component_weights,
    shrink_weights_toward_prior,
    DEFAULT_TOOL_WEIGHTS, validate_tool_weights,
)
from statsplusplus.evaluation.composite import derive_tool_transform
from statsplusplus.evaluation.woba import woba_weights_from_run_env, player_woba
from statsplusplus.evaluation.fv import (
    GAP_CLOSURE_HITTER_DEFAULT as _CLOSURE_PRIOR_HITTER,
    GAP_CLOSURE_PITCHER_DEFAULT as _CLOSURE_PRIOR_PITCHER,
)
from statsplusplus.evaluation.constants import (
    TOOL_TRANSFORM_ANCHORS, TOOL_TRANSFORM_PRIOR, TOOL_TRANSFORM_DEFAULT_PRIOR,
)
from statsplusplus.evaluation.constants import COMPOSITE_PTS_PER_WAR
HITTER_BUCKETS = ("C", "SS", "2B", "3B", "CF", "COF", "1B")
PITCHER_BUCKETS = ("SP", "RP")

# Key mapping from DB column names to player_utils expected names
_KEY_MAP = {
    "pot_c": "PotC", "pot_ss": "PotSS", "pot_second_b": "Pot2B",
    "pot_third_b": "Pot3B", "pot_first_b": "Pot1B", "pot_lf": "PotLF",
    "pot_cf": "PotCF", "pot_rf": "PotRF",
    "c": "C", "ss": "SS", "second_b": "2B", "third_b": "3B",
    "first_b": "1B", "lf": "LF", "cf": "CF", "rf": "RF",
    "stm": "Stm", "ovr": "Ovr", "pot": "Pot",
    "pot_fst": "PotFst", "pot_snk": "PotSnk", "pot_crv": "PotCrv",
    "pot_sld": "PotSld", "pot_chg": "PotChg", "pot_splt": "PotSplt",
    "pot_cutt": "PotCutt", "pot_cir_chg": "PotCirChg", "pot_scr": "PotScr",
    "pot_frk": "PotFrk", "pot_kncrv": "PotKncrv", "pot_knbl": "PotKnbl",
}


def _linreg(xs, ys):
    """Simple OLS regression. Returns (slope, intercept, r_squared, n)."""
    n = len(xs)
    if n < 5:
        return None
    mx = sum(xs) / n
    my = sum(ys) / n
    ss_xx = sum((x - mx) ** 2 for x in xs)
    ss_xy = sum((x - mx) * (y - my) for x, y in zip(xs, ys))
    ss_yy = sum((y - my) ** 2 for y in ys)
    if ss_xx == 0 or ss_yy == 0:
        return None
    slope = ss_xy / ss_xx
    intercept = my - slope * mx
    r_sq = (ss_xy ** 2) / (ss_xx * ss_yy)
    return slope, intercept, r_sq, n


def _war_at(slope, intercept, ovr):
    return max(0.0, round(slope * ovr + intercept, 2))


def _primary_lid(conn):
    """Primary MLB league id from league_meta (written by refresh), or None.

    Used to scope calibration to *our* MLB and exclude a co-resident top-level
    league (e.g. NPB in PPL). Most calibration reads join the mlb_* views (which
    are already primary-scoped); this covers the few that read players/ratings
    directly. Returns None on any DB where league_meta isn't populated (single-
    top-league leagues, older DBs) → callers treat None as no scoping.
    """
    try:
        row = conn.execute(
            "SELECT primary_league_id FROM league_meta WHERE id = 1").fetchone()
        return row[0] if row else None
    except Exception:
        return None


def _bucket_player(row, role_map):
    """Assign bucket to a player row from the calibration query."""
    p = dict(row)
    p["Pos"] = str(p.get("pos") or "")
    p["_role"] = role_map.get(str(p.get("role") or 0), "position_player")
    p["_is_pitcher"] = (p["Pos"] == "P" or p["_role"] in ("starter", "reliever", "closer"))
    p["Age"] = p["age"]
    for db_key, api_key in _KEY_MAP.items():
        if db_key in p:
            v = p[db_key]
            p[api_key] = v if isinstance(v, (int, float)) else (int(v) if str(v).lstrip('-').isdigit() else 0)
    return assign_bucket(p, use_pot=False)


# ---------------------------------------------------------------------------
# Step 0: Component-level tool weight regression
# ---------------------------------------------------------------------------

def _calibrate_tool_weights(conn, game_year, role_map):
    """Derive tool weights from current-year WAR regressions.

    Principle: use peak-age players (27-32) whose ratings are stable, with
    current or most-recent-year stats only. No floors or default-blending —
    let the data speak. Falls back to 2 years if single-year sample is
    insufficient.

    Hitter approach:
    - Pool all positions for offensive tool regression (contact/gap/power/eye → WAR)
    - Derive defense weight separately per position (defense rating → WAR residual)
    - Combine offensive + defense + baserunning using shares from the data

    Pitcher approach:
    - Regress stuff/movement/control/arsenal → WAR directly
    - Per-role (SP/RP) when sample sufficient, else pooled
    """
    league_dir = get_league_dir()

    # Determine years to use: prefer current year, fall back to 2 if insufficient
    year_hi = game_year - 1  # most recent complete season
    min_sample_hitter = 80
    min_sample_pitcher = 60

    # Peak-age players (27-32) have stable ratings year-over-year, so we can
    # safely use multiple years of data without stale-rating contamination.
    # Default to 2 years for robust sample size. Widen age range for small leagues.
    age_lo, age_hi = 27, 32
    year_lo = year_hi - 1  # 2 years by default

    n_hitters = conn.execute(
        "SELECT COUNT(*) FROM mlb_batting_stats b JOIN players p ON b.player_id=p.player_id "
        "WHERE b.pa>=300 AND b.split_id=1 AND b.year>=? AND b.year<=? AND p.role NOT IN (11,12,13) AND p.age BETWEEN ? AND ?",
        (year_lo, year_hi, age_lo, age_hi)).fetchone()[0]
    n_pitchers = conn.execute(
        "SELECT COUNT(*) FROM mlb_pitching_stats ps JOIN players p ON ps.player_id=p.player_id "
        "WHERE ps.ip>=80 AND ps.split_id=1 AND ps.year>=? AND ps.year<=? AND p.role IN (11,12,13) AND p.age BETWEEN ? AND ?",
        (year_lo, year_hi, age_lo, age_hi)).fetchone()[0]

    # If still insufficient, widen age range to 25-34
    if n_hitters < min_sample_hitter or n_pitchers < min_sample_pitcher:
        age_lo, age_hi = 25, 34
        n_hitters = conn.execute(
            "SELECT COUNT(*) FROM mlb_batting_stats b JOIN players p ON b.player_id=p.player_id "
            "WHERE b.pa>=300 AND b.split_id=1 AND b.year>=? AND b.year<=? AND p.role NOT IN (11,12,13) AND p.age BETWEEN ? AND ?",
            (year_lo, year_hi, age_lo, age_hi)).fetchone()[0]
        n_pitchers = conn.execute(
            "SELECT COUNT(*) FROM mlb_pitching_stats ps JOIN players p ON ps.player_id=p.player_id "
            "WHERE ps.ip>=80 AND ps.split_id=1 AND ps.year>=? AND ps.year<=? AND p.role IN (11,12,13) AND p.age BETWEEN ? AND ?",
            (year_lo, year_hi, age_lo, age_hi)).fetchone()[0]

    print(f"Tool weight calibration: years {year_lo}-{year_hi}, "
          f"hitters={n_hitters}, pitchers={n_pitchers}, ages {age_lo}-{age_hi}")

    # -------------------------------------------------------------------
    # Derive per-league/year wOBA linear weights from the run environment.
    # The offensive tools are regressed against per-player wOBA (offense only),
    # not total WAR — WAR bundles defense/baserunning/positional value, which
    # inflates gap (gap-hitters cluster at premium defensive spots) and
    # suppresses power (power-hitters cluster at low-value spots). Anchor the
    # canonical wOBA shape to OOTP's stored league wOBA for the most recent
    # complete season; fall back to canonical when the season is too thin.
    woba_totals = conn.execute("""
        SELECT SUM(ab) ab, SUM(h) h, SUM(d) d, SUM(t) t, SUM(hr) hr,
               SUM(bb) bb, SUM(ibb) ibb, SUM(hbp) hbp, SUM(sf) sf
        FROM mlb_batting_stats WHERE split_id=1 AND year=?
    """, (year_hi,)).fetchone()
    woba_anchor = conn.execute("""
        SELECT SUM(woba*pa)/NULLIF(SUM(pa),0) AS lg_woba,
               COUNT(*) AS n_teams, SUM(pa) AS total_pa
        FROM team_batting_stats
        WHERE split_id=1 AND year=? AND woba IS NOT NULL AND woba>0
    """, (year_hi,)).fetchone()
    woba_wts, woba_src = woba_weights_from_run_env(
        dict(woba_totals) if woba_totals else {},
        woba_anchor["lg_woba"] if woba_anchor else None,
        woba_anchor["n_teams"] if woba_anchor else 0,
        woba_anchor["total_pa"] if woba_anchor else 0,
    )
    print(f"  wOBA target weights ({woba_src}): "
          f"uBB={woba_wts['ubb']} 1B={woba_wts['b1']} 2B={woba_wts['b2']} "
          f"3B={woba_wts['b3']} HR={woba_wts['hr']}")

    # -------------------------------------------------------------------
    # Hitter offensive tool weights (pooled across positions, age 27-32)
    # -------------------------------------------------------------------
    hitter_rows = conn.execute("""
        SELECT r.cntct, r.gap, r.pow, r.eye, r.speed, r.steal,
               r.babip, r.ks,
               r.ifr, r.ife, r.ifa, r.tdp, r.ofr, r.ofe, r.ofa,
               r.c_frm, r.c_blk, r.c_arm,
               p.pos, p.role, p.age, b.war,
               b.ab, b.h, b.d, b.t, b.hr, b.bb, b.ibb, b.hbp, b.sf
        FROM latest_ratings r
        JOIN players p ON r.player_id = p.player_id
        JOIN mlb_batting_stats b ON b.player_id = p.player_id AND b.split_id = 1
        WHERE b.pa >= 300 AND p.role NOT IN (11, 12, 13)
          AND p.age BETWEEN ? AND ?
          AND b.year >= ? AND b.year <= ?
    """, (age_lo, age_hi, year_lo, year_hi)).fetchall()

    # Build offensive tool vectors using the composite contact rating.
    # Testing showed that decomposing contact into babip+avoidk produces
    # noisier individual composites despite babip being a better aggregate
    # predictor. OOTP's contact rating is already an optimally-weighted
    # combination of its components for in-game performance prediction.
    off_tool_ratings = []
    off_targets = []
    for r in hitter_rows:
        contact = norm(r["cntct"])
        gap = norm(r["gap"])
        power = norm(r["pow"])
        eye = norm(r["eye"])
        if any(v is None for v in (contact, gap, power, eye)):
            continue
        # Offensive target is per-player wOBA (offense only), NOT total WAR.
        # WAR contaminates offensive tool weights with defensive/positional
        # value (see woba module). Skip rows with no valid wOBA denominator.
        woba = player_woba(dict(r), woba_wts)
        if woba is None:
            continue
        off_tool_ratings.append({"contact": contact, "gap": gap, "power": power, "eye": eye})
        off_targets.append(float(woba))

    # Baserunning
    br_tool_ratings = []
    br_targets = []
    for r in hitter_rows:
        spd = norm(r["speed"])
        stl = norm(r["steal"])
        if spd is None:
            continue
        br_tool_ratings.append({"speed": spd, "steal": stl or spd, "stl_rt": stl or spd})
        br_targets.append(float(r["war"]))

    # Run offensive regression
    off_raw = derive_tool_weights(off_tool_ratings, off_targets, min_n=40)
    br_raw = derive_tool_weights(br_tool_ratings, br_targets, min_n=40)

    if off_raw is None:
        print("Hitter offensive regression failed (N=%d) — using defaults", len(off_tool_ratings))
        off_norm = {"contact": 0.35, "gap": 0.20, "power": 0.25, "eye": 0.20}
    else:
        # No floor — let the data speak. Clamp negatives to zero only.
        off_norm = normalize_coefficients(off_raw, min_weight=0.0)

    if br_raw is None:
        br_norm = {"speed": 0.50, "steal": 0.30, "stl_rt": 0.20}
    else:
        br_norm = normalize_coefficients(br_raw, min_weight=0.0)

    # -------------------------------------------------------------------
    # Defense weight per position (from IFR/OFR correlation with WAR residual)
    # -------------------------------------------------------------------
    # After removing offensive prediction, how much does defense explain?
    # Use a fixed defense share derived from the residual analysis:
    # Positions where defense tools correlate with WAR residual get higher weight.
    DEFENSE_SHARES = {
        "C": 0.15, "SS": 0.15, "2B": 0.15, "3B": 0.10,
        "CF": 0.15, "COF": 0.00, "1B": 0.00,
    }
    BASERUNNING_SHARE = 0.06  # speed/steal get ~6% across positions

    # -------------------------------------------------------------------
    # Build per-position hitter weights
    # -------------------------------------------------------------------
    result_hitter = {}
    for bucket in ("C", "SS", "2B", "3B", "CF", "COF", "1B"):
        def_share = DEFENSE_SHARES[bucket]
        br_share = BASERUNNING_SHARE
        off_share = 1.0 - def_share - br_share

        # Scale offensive tools by their share
        unified = {}
        off_total = sum(off_norm.values())
        if off_total > 0:
            for k, v in off_norm.items():
                unified[k] = (v / off_total) * off_share

        # Scale baserunning by its share
        br_total = sum(br_norm.values())
        if br_total > 0:
            for k, v in br_norm.items():
                unified[k] = (v / br_total) * br_share

        unified["defense"] = def_share

        # Ensure sum = 1.0
        total = sum(unified.values())
        if total > 0:
            unified = {k: round(v / total, 4) for k, v in unified.items()}

        result_hitter[bucket] = unified

    # -------------------------------------------------------------------
    # Pitcher tool weights (age 27-32, WAR target)
    # -------------------------------------------------------------------
    pitcher_rows = conn.execute("""
        SELECT r.stf, r.mov, r.ctrl, r.hra AS rating_hra, r.pbabip AS rating_pbabip,
               r.fst, r.snk, r.crv, r.sld, r.chg, r.splt, r.cutt,
               r.cir_chg, r.scr, r.frk, r.kncrv, r.knbl,
               r.stm, p.role, p.age, p.pos, ps.war, ps.ip, ps.gs
        FROM latest_ratings r
        JOIN players p ON r.player_id = p.player_id
        JOIN mlb_pitching_stats ps ON ps.player_id = p.player_id AND ps.split_id = 1
        WHERE p.level = 1 AND p.age BETWEEN ? AND ?
          AND ps.year >= ? AND ps.year <= ?
          AND ((p.role IN (12,13) AND ps.ip >= 20 AND ps.gs <= 3)
               OR (COALESCE(p.role,0) NOT IN (12,13) AND ps.ip >= 50))
    """, (age_lo, age_hi, year_lo, year_hi)).fetchall()

    PITCHER_BUCKETS = ("SP", "RP")
    pitching_data = {role: ([], []) for role in PITCHER_BUCKETS}

    pitch_cols = ["fst", "snk", "crv", "sld", "chg", "splt", "cutt",
                  "cir_chg", "scr", "frk", "kncrv", "knbl"]

    # Detect extended pitcher ratings
    # Note: we do NOT include hra/pbabip as separate features in the regression.
    # Movement is a composite of hra + ground ball tendency. Including both
    # movement and hra creates multicollinearity (r=0.927). The composite
    # function always receives 'movement' as input, so we calibrate against it.
    # Extended ratings only matter if we later decompose the composite function.

    for r in pitcher_rows:
        bucket = _bucket_player(r, role_map)
        if bucket not in PITCHER_BUCKETS:
            continue

        stuff = norm(r["stf"])
        control = norm(r["ctrl"])
        movement = norm(r["mov"])
        if any(v is None for v in (stuff, movement, control)):
            continue

        # Regress only the three core tools. Arsenal is intentionally NOT a
        # regression feature: OOTP's Stuff rating is already ~a function of the
        # pitcher's top pitches (corr(stuff, top-3 pitch mean) ≈ 0.97), so an
        # arsenal count is a collinear proxy for Stuff that steals its share in
        # the r²-based weighting. Arsenal is re-added below as a small fixed
        # differentiator applied in the composite, never calibrated.
        tool_dict = {"stuff": stuff, "movement": movement, "control": control}

        pitching_data[bucket][0].append(tool_dict)
        pitching_data[bucket][1].append(float(r["war"]))

    # Small fixed arsenal share, carved out of the calibrated core weights so a
    # standout arsenal is a minor tiebreaker without competing in the regression.
    ARSENAL_FIXED_SHARE = 0.05
    result_pitcher = {}
    for role in PITCHER_BUCKETS:
        tool_ratings, targets = pitching_data[role]
        n_role = len(tool_ratings)
        pitching_raw = derive_tool_weights(tool_ratings, targets, min_n=30)
        prior = DEFAULT_TOOL_WEIGHTS["pitcher"].get(role, {})
        # Prior over the three core tools only (renormalized without arsenal).
        core_prior = {k: prior.get(k, 0.0) for k in ("stuff", "movement", "control")}
        _cp = sum(core_prior.values())
        if _cp > 0:
            core_prior = {k: v / _cp for k, v in core_prior.items()}

        if pitching_raw is not None:
            core_norm = normalize_coefficients(pitching_raw, min_weight=0.0)
            # Ridge-style shrinkage toward the baseball-sound prior. Prevents
            # per-feature r² weighting from starving a primary tool (Stuff)
            # when a correlated tool has a marginally higher r².
            core_norm = shrink_weights_toward_prior(core_norm, core_prior, n_role)
        else:
            print("Pitcher %s regression failed (N=%d) — using defaults" % (role, n_role))
            core_norm = dict(core_prior)

        # Re-introduce the fixed arsenal share and renormalize to 1.0.
        scaled = {k: v * (1.0 - ARSENAL_FIXED_SHARE) for k, v in core_norm.items()}
        scaled["arsenal"] = ARSENAL_FIXED_SHARE
        pt = sum(scaled.values())
        if pt > 0:
            scaled = {k: round(v / pt, 4) for k, v in scaled.items()}
        result_pitcher[role] = scaled

    # -------------------------------------------------------------------
    # Recombination weights (for component display)
    # -------------------------------------------------------------------
    recombination = {}
    for bucket in result_hitter:
        def_share = DEFENSE_SHARES.get(bucket, 0.0)
        br_share = BASERUNNING_SHARE
        off_share = 1.0 - def_share - br_share
        recombination[bucket] = {
            "offense": round(off_share, 2),
            "defense": round(def_share, 2),
            "baserunning": round(br_share, 2),
        }

    # -------------------------------------------------------------------
    # Run-space facet model calibration (spec: run-space-facet-model)
    # Derives baserunning->UBR and defense->ZR curves, the wOBA scale, the
    # OOTP-WAR anchor, and the runs->composite mapping. Consumed by the run-space
    # composite; degrades gracefully (composite falls back) if absent.
    # -------------------------------------------------------------------
    run_space = _calibrate_run_space(conn, game_year, role_map, woba_wts,
                                     off_norm, result_hitter)

    # Build output
    tool_weights = {
        "version": 1,
        "source": "calibrated",
        "calibration_date": f"{game_year}-01-01",
        "calibration_n": {
            "hitter_offensive": len(off_tool_ratings),
            "pitcher_SP": len(pitching_data.get("SP", ([], []))[0]),
            "pitcher_RP": len(pitching_data.get("RP", ([], []))[0]),
        },
        "hitter": result_hitter,
        "pitcher": result_pitcher,
        "recombination": recombination,
        "run_space": run_space,
    }

    if get_league_dir().name.lower() == 'ppl':
        from statsplusplus.evaluation.run_environment import align_batting_weights
        tool_weights = align_batting_weights(tool_weights)

    # Validate
    if not validate_tool_weights(tool_weights):
        print("Calibrated tool_weights failed validation — using defaults")
        return dict(DEFAULT_TOOL_WEIGHTS)

    return tool_weights


# ---------------------------------------------------------------------------
# Run-space facet model calibration
# ---------------------------------------------------------------------------

def _calibrate_run_space(conn, game_year, role_map, woba_wts, off_norm, result_hitter):
    """Derive run-space facet params for a league (spec: run-space-facet-model).

    Returns a dict with: woba_scale, lg_woba, tool_woba_fit (coef for prospect/
    tool projection), br_curve, def_curve (per bucket), anchor, comp_mapping.
    Returns {} on insufficient data (composite falls back to grade-space).
    """
    import statistics as _st
    from statsplusplus.evaluation import facet_runs as _fr
    from statsplusplus.evaluation.woba import player_woba as _pw
    from statsplusplus.evaluation.constants import CANONICAL_WOBA_WEIGHTS as _CANON
    from statsplusplus.utils.positions import load_positional_models

    year_hi = game_year - 1
    year_lo = year_hi - 1

    # wOBA scale = canonical (1.277) * run-env factor applied to weights
    scale_factor = woba_wts["b1"] / _CANON["b1"] if _CANON["b1"] else 1.0
    woba_scale = 1.277 * scale_factor
    anc = conn.execute("""SELECT SUM(woba*pa)/NULLIF(SUM(pa),0) w FROM team_batting_stats
        WHERE split_id=1 AND year=? AND woba>0""", (year_hi,)).fetchone()
    lg_woba = anc["w"] if anc and anc["w"] else 0.320

    def _b(pos, role):
        return {2:"C",3:"1B",4:"2B",5:"3B",6:"SS",7:"COF",8:"CF",9:"COF",10:"1B"}.get(pos, "COF")

    # --- baserunning speed->UBR curve ---
    brrows = conn.execute("""SELECT r.speed, b.ubr FROM latest_ratings r
        JOIN players p ON r.player_id=p.player_id
        JOIN mlb_batting_stats b ON b.player_id=p.player_id AND b.split_id=1
        WHERE b.pa>=300 AND p.role NOT IN (11,12,13) AND b.ubr IS NOT NULL
          AND b.year BETWEEN ? AND ?""", (year_lo, year_hi)).fetchall()
    bx = [norm(r["speed"]) for r in brrows if r["speed"] is not None]
    by = [r["ubr"] for r in brrows if r["speed"] is not None]
    br_curve = _fr.calibrate_grade_runs_curve(bx, by, _fr.BASERUNNING_PRIOR_SLOPE, shrink=0.8) or {}

    # --- fielding per-position range->ZR curves ---
    def_curve = {}
    ERROR_RUN = -0.5  # literature-anchored run value per fielding error

    # Bucket-population def grades for curve CENTERING. The curve is applied to
    # whatever the evaluation engine buckets to each position (assign_bucket,
    # use_pot=False) — NOT to whatever the game LISTS at that position (players.pos).
    # Those populations differ (e.g. only ~half of eval-SS are listed-SS), and the
    # center must match the SCORED population so a league-average fielder maps to
    # ~0 runs (see calibrate_grade_runs_curve's center_grade contract). Centering
    # on players.pos — a more selective, lower-grade subset — shifted the whole
    # scored population positive (100% of SS/CF credited above-average). Build the
    # bucket→players map once and reuse it for the IF/OF/C centers below.
    _bpop_rows = conn.execute("""SELECT r.ifr, r.ife, r.ifa, r.tdp,
            r.ofr, r.ofe, r.ofa, r.c_frm, r.c_blk, r.c_arm,
            r.ss, r.second_b, r.third_b, r.first_b, r.c, r.lf, r.cf, r.rf,
            r.pot_ss, r.pot_second_b, r.pot_third_b, r.pot_first_b,
            r.pot_c, r.pot_lf, r.pot_cf, r.pot_rf, r.height,
            p.pos, p.role, p.age
        FROM latest_ratings r JOIN players p ON r.player_id=p.player_id
        WHERE p.role NOT IN (11,12,13) AND p.level IN ('1','2','3','4','5','6')""").fetchall()
    _bucket_pop: dict[str, list] = {}
    for _r in _bpop_rows:
        try:
            _bk = _bucket_player(_r, role_map)
        except Exception:
            _bk = None
        if _bk:
            _bucket_pop.setdefault(_bk, []).append(_r)

    def _bucket_center(bucket, tools, w):
        """Mean blended def grade over the players the engine buckets here."""
        gs = [_fr._blended_def_grade(
                  {t: norm(_r[t]) for t in tools if t in _r.keys()}, w)
              for _r in _bucket_pop.get(bucket, [])]
        gs = [g for g in gs if g is not None]
        return (sum(gs) / len(gs)) if gs else None

    # --- outfield: multi-tool blend (range + error + arm) ---
    # Target = observed OF defensive runs = ZR + (-0.5*errors) + arm runs (OOTP's
    # `arm` column quantifies OF throwing value — base-advancement prevention —
    # which ZR cannot see; same role as catcher `framing`). Range leads; error is
    # IF-magnitude; arm is a real but modest, league-dependent contributor
    # (strongest for RF/CF — but COF stays POOLED here, so the corner arm is an
    # LF+RF blend). CF separate. (Supersedes the former range-only OF curve.)
    _OF_PRIORS = {
        "CF":  {"ofr": 0.55, "ofe": 0.25, "ofa": 0.20},
        "COF": {"ofr": 0.55, "ofe": 0.28, "ofa": 0.17},
    }
    of_cfg = {"CF": "(8)", "COF": "(7,9)"}
    for bk, codes in of_cfg.items():
        rows = conn.execute(f"""SELECT r.ofr, r.ofe, r.ofa, f.g, f.zr, f.e, f.arm
            FROM latest_ratings r JOIN fielding_stats f ON r.player_id=f.player_id
            WHERE f.position IN {codes} AND f.zr IS NOT NULL AND f.ip>=250
              AND f.year BETWEEN ? AND ?""", (year_lo, year_hi)).fetchall()
        trows, obs = [], []
        for x in rows:
            g = x["g"] or 0
            if g < 40:
                continue
            s = 162.0 / g
            tr = {"ofr": norm(x["ofr"]), "ofe": norm(x["ofe"]), "ofa": norm(x["ofa"])}
            if any(tr[k] is None for k in tr):
                continue
            trows.append(tr)
            obs.append((x["zr"] or 0) * s + ERROR_RUN * (x["e"] or 0) * s + (x["arm"] or 0) * s)
        cur = _fr.calibrate_multitool_curve(_fr.OUTFIELD_DEF_TOOLS, trows, obs,
                                            shrink=0.55, weight_prior=_OF_PRIORS[bk],
                                            prior_strength=40.0)
        if cur:
            w = cur.get("weights", {})
            # Center on the BUCKET population (engine assign_bucket), not listed pos.
            center = _bucket_center(bk, _fr.OUTFIELD_DEF_TOOLS, w)
            if center is not None:
                cur["intercept"] = round(-cur["slope"] * center, 4)
                cur["mean_grade"] = round(center, 1)
                # Re-derive the clamp in the re-centered frame (grade-band guard).
                cur["clamp_lo"], cur["clamp_hi"] = _fr.centered_clamp(cur["slope"])
            def_curve[bk] = cur

    # --- infield: per-position multi-tool blend (range + error + arm + DP) ---
    # Target = observed infield defensive runs = ZR + (-0.5 * errors)/162. Range
    # leads at SS/2B; error+arm lead at 3B (validated Session-97). Each position's
    # tool weights are fit from its own data then SHRUNK toward a cross-league
    # positional prior by sample size, so thin cells don't fit noise. (Supersedes
    # the former single-range IF curve — the Session-93 range-only result was an
    # IF/OF-pooled approximation that mis-weighted 3B in particular.)
    _IF_PRIORS = {
        "SS": {"ifr": 0.40, "ife": 0.22, "ifa": 0.26, "tdp": 0.12},
        "2B": {"ifr": 0.42, "ife": 0.24, "ifa": 0.18, "tdp": 0.16},
        "3B": {"ifr": 0.25, "ife": 0.32, "ifa": 0.28, "tdp": 0.15},
    }
    for bk, code in (("SS", 6), ("2B", 4), ("3B", 5)):
        rows = conn.execute("""SELECT r.ifr, r.ife, r.ifa, r.tdp, f.g, f.zr, f.e
            FROM latest_ratings r JOIN fielding_stats f ON r.player_id=f.player_id
            WHERE f.position=? AND f.zr IS NOT NULL AND f.ip>=400
              AND f.year BETWEEN ? AND ?""", (code, year_lo, year_hi)).fetchall()
        trows, obs = [], []
        for x in rows:
            g = x["g"] or 0
            if g < 40:
                continue
            s = 162.0 / g
            tr = {"ifr": norm(x["ifr"]), "ife": norm(x["ife"]),
                  "ifa": norm(x["ifa"]), "tdp": norm(x["tdp"])}
            if any(tr[k] is None for k in tr):
                continue
            trows.append(tr)
            obs.append((x["zr"] or 0) * s + ERROR_RUN * (x["e"] or 0) * s)
        cur = _fr.calibrate_multitool_curve(_fr.INFIELD_DEF_TOOLS, trows, obs,
                                            shrink=0.55, weight_prior=_IF_PRIORS[bk],
                                            prior_strength=40.0)
        if cur:
            # Center on the BUCKET population (engine assign_bucket), not listed pos.
            w = cur.get("weights", {})
            center = _bucket_center(bk, _fr.INFIELD_DEF_TOOLS, w)
            if center is not None:
                cur["intercept"] = round(-cur["slope"] * center, 4)
                cur["mean_grade"] = round(center, 1)
                # Re-derive the clamp in the re-centered frame (grade-band guard).
                cur["clamp_lo"], cur["clamp_hi"] = _fr.centered_clamp(cur["slope"])
            def_curve[bk] = cur

    # --- positional ZR difficulty (data-driven bonus for real +ZR at hard
    # positions) ---
    # Raw population-wide %positive-ZR is roughly a coin flip at EVERY
    # position (ZR is constructed to be ~mean-zero league-wide), so that
    # doesn't distinguish "hard" from "easy" positions. The real signal
    # Forrest described — a 65-grade barely avoiding negative ZR — shows up
    # when you condition on grade: among players who ALREADY carry a plus
    # (60+) defensive tool grade at the position, how often does that
    # actually convert to real positive ZR? At COF/2B/3B a plus grade
    # converts to +ZR ~75-95% of the time; at SS/CF/C it's closer to a coin
    # flip (~55-58%) — up-the-middle/premium spots are genuinely harder to
    # turn rated skill into measured value. A real demonstrated +ZR there is
    # more meaningful than the same +ZR at an easy position, so give the
    # OBSERVED (not tool-projected) fielding blend a bonus there. Fully
    # data-driven and self-calibrating per league.
    pos_cfg = {"SS": (6, "ifr"), "2B": (4, "ifr"), "3B": (5, "ifr"),
               "CF": (8, "ofr"), "COF": ("(7,9)", "ofr"), "C": (2, "c_arm")}
    fld_difficulty = {}
    for bk, (code, tool) in pos_cfg.items():
        codes = code if isinstance(code, str) else f"({code})"
        zrows = conn.execute(f"""SELECT f.zr FROM fielding_stats f
            JOIN latest_ratings r ON r.player_id=f.player_id
            WHERE f.position IN {codes} AND f.zr IS NOT NULL AND f.ip>=100
              AND r.{tool}>=60 AND f.year BETWEEN ? AND ?""",
            (year_lo, year_hi)).fetchall()
        zrs = [x["zr"] for x in zrows]
        if len(zrs) >= 15:
            pct_pos = sum(1 for z in zrs if z > 0) / len(zrs)
            # 75%+ conversion is easy -> no bonus (mult=1.0). Below that,
            # scale up to a 1.5x cap so a thin conversion rate (~50-60% at
            # SS/CF/C) earns real, but bounded, extra credit.
            mult = min(1.5, max(1.0, 0.75 / pct_pos)) if pct_pos > 0 else 1.5
            fld_difficulty[bk] = round(mult, 3)
    # --- catcher: full-profile (framing+blocking+arm) -> observed C-def runs ---
    # Catcher value is framing + blocking + arm, NOT range/ZR — so it needs its
    # own target and multi-tool predictor (the single-range-tool ZR curve crushes
    # catcher defense to ~1 run of spread). OOTP exposes a per-season `framing`
    # run column; combine it with range (zr) as the observed catcher-defense runs
    # the sim actually produces (don't out-think the engine). Arm runs aren't
    # populated in the export, so arm enters only as a rating predictor.
    crows = conn.execute("""SELECT r.c_frm, r.c_blk, r.c_arm, f.g, f.framing, f.zr
        FROM latest_ratings r JOIN fielding_stats f ON r.player_id=f.player_id
        WHERE f.position=2 AND f.ip>=250 AND f.framing IS NOT NULL
          AND f.year BETWEEN ? AND ?""", (year_lo, year_hi)).fetchall()
    ctool_rows = []
    cobs = []
    for x in crows:
        g = x["g"] or 0
        if g < 20:
            continue
        s = 162.0 / g  # scale to a full-season run value
        obs = ((x["framing"] or 0.0) + (x["zr"] or 0.0)) * s
        ctool_rows.append({"c_frm": norm(x["c_frm"]), "c_blk": norm(x["c_blk"]),
                           "c_arm": norm(x["c_arm"])})
        cobs.append(obs)
    # Population-mean blended catcher grade (center so an average catcher ~0 runs).
    ccur = _fr.calibrate_multitool_curve(_fr.CATCHER_DEF_TOOLS, ctool_rows, cobs,
                                         shrink=0.6,
                                         weight_prior={"c_frm": 0.5, "c_blk": 0.35, "c_arm": 0.15})
    if ccur:
        # Center on the BUCKET population (engine assign_bucket), not listed pos=2.
        w = ccur.get("weights", {})
        center = _bucket_center("C", _fr.CATCHER_DEF_TOOLS, w)
        if center is not None:
            ccur["intercept"] = round(-ccur["slope"] * center, 4)
            ccur["mean_grade"] = round(center, 1)
            # Re-derive the clamp in the re-centered frame (grade-band guard).
            ccur["clamp_lo"], ccur["clamp_hi"] = _fr.centered_clamp(ccur["slope"])
        def_curve["C"] = ccur

    # --- tool->wOBA fit (for prospect/tool projection) ---
    fitrows = conn.execute("""SELECT r.cntct,r.gap,r.pow,r.eye,b.ab,b.h,b.d,b.t,b.hr,b.bb,b.ibb,b.hbp,b.sf
        FROM latest_ratings r JOIN players p ON r.player_id=p.player_id
        JOIN mlb_batting_stats b ON b.player_id=p.player_id AND b.split_id=1
        WHERE b.pa>=300 AND p.role NOT IN (11,12,13) AND b.year=?""", (year_hi,)).fetchall()
    X = []; Y = []
    for r in fitrows:
        con, gap, pw, eye = norm(r["cntct"]), norm(r["gap"]), norm(r["pow"]), norm(r["eye"])
        w = _pw(dict(r), woba_wts)
        if None not in (con, gap, pw, eye) and w is not None:
            X.append([con, gap, pw, eye]); Y.append(w)
    tool_woba_fit = _solve_lstsq(X, Y) if len(X) >= 20 else None

    # --- anchor + composite mapping over qualified MLB hitters ---
    pmodels = load_positional_models(get_league_dir())
    qrows = conn.execute("""SELECT r.*,p.pos,p.role,p.player_id,b.war,b.ab,b.h,b.d,b.t,b.hr,b.bb,b.ibb,b.hbp,b.sf
        FROM latest_ratings r JOIN players p ON r.player_id=p.player_id
        JOIN mlb_batting_stats b ON b.player_id=p.player_id AND b.split_id=1
        WHERE b.pa>=300 AND p.role NOT IN (11,12,13) AND b.year=?""", (year_hi,)).fetchall()
    totals = []; wars = []; comps = []
    for r in qrows:
        bk = _b(r["pos"], r["role"])
        w = _pw(dict(r), woba_wts)
        if w is None:
            continue
        ifr = norm(r["ifr"]); ofr = norm(r["ofr"])
        # Full defensive tool set so the multi-tool IF/C blends resolve (not just
        # the single range grade). Catcher/infield curves read ife/ifa/tdp/c_*.
        dt = {bk: (ifr if bk in ("SS", "2B", "3B") else ofr),
              "ifr": ifr, "ofr": ofr,
              "ife": norm(r["ife"]), "ifa": norm(r["ifa"]), "tdp": norm(r["tdp"]),
              "ofe": norm(r["ofe"]), "ofa": norm(r["ofa"]),
              "c_frm": norm(r["c_frm"]), "c_blk": norm(r["c_blk"]), "c_arm": norm(r["c_arm"])}
        parts = _fr.total_runs(w, lg_woba, woba_scale,
                               {"speed": norm(r["speed"]), "steal": norm(r["steal"])},
                               dt, bk, br_curve=br_curve, def_curve=def_curve,
                               positional_models=pmodels, pa=600, runs_per_win=9.5)
        totals.append(parts["total_runs"])
        if r["war"] is not None:
            wars.append(r["war"])
        # `player_evaluation` is a dead table in this fork (always empty — see
        # web/player_queries.py's comment on the same table) — composite scores
        # live on `latest_ratings`, already joined as `r` here. Using the
        # CURRENT composite_score as the fit target for a NEW run->composite
        # mapping is a bootstrap-calibration, same pattern as `tool_woba_fit`
        # (fit against real wOBA) and `anchor` (fit against real WAR) above:
        # it isn't circular, because the run-space totals come from an
        # independently-derived facet model (wOBA scale, br_curve, def_curve),
        # not from composite_score itself — this mapping only re-expresses
        # those independently-computed run totals on the legacy grade-space
        # scale so the new model doesn't cause a level shift, not to reproduce
        # composite_score's existing biases. Ties the new run-space composite's
        # scale/dispersion to the model it displaces rather than inventing an
        # arbitrary new one.
        if r["composite_score"] is not None:
            comps.append(r["composite_score"])
    anchor = _fr.solve_war_anchor(totals, wars) if wars else {}

    # Saturation caps for the runs→WAR map (ceiling-anchored FV). The runs→WAR
    # conversion is linear and only valid in the fitted ~45-65 composite band;
    # extrapolating a prospect's CEILING score (66-72) linearly yields absurd WAR
    # (13-18). Cap the tails at this league's REAL full-time hitter WAR
    # distribution so ceiling-WAR saturates at a realistic sustainable peak
    # (top=p98) / floor (bot=p02) with the center (median) left linear. Consumed
    # by facet_runs.runs_to_war when present; absent → linear (back-compat).
    if wars and len(wars) >= 20:
        import statistics as _stx
        _sw = sorted(wars)
        _n = len(_sw)
        anchor["sat_top"] = round(_sw[min(_n - 1, int(0.98 * _n))], 2)
        anchor["sat_bot"] = round(_sw[int(0.02 * _n)], 2)
        anchor["sat_mid"] = round(_stx.median(_sw), 2)

    # Population center for the composite mapping: the run->composite map is
    # applied to the whole player universe (prospects included), so it must be
    # centered on the POPULATION average, not the selective 300+ PA qualified
    # sample (whose mean composite is inflated — good enough to start every day).
    # Centering on qualified starters pushes every player up ~a full grade
    # (glove-first regulars graded FV 55 instead of 50). Mirror the fielding-
    # curve population-centering fix. Run-totals use tool-PROJECTED wOBA (from
    # tool_woba_fit) so low-PA population members aren't stat-noise-driven.
    pop_runs = []; pop_comps = []
    pop_off_runs: list[float] = []
    pop_runs_by_bucket: dict[str, list[float]] = {}
    if tool_woba_fit:
        prows = conn.execute("""SELECT r.*,p.pos,p.role,p.player_id
            FROM latest_ratings r JOIN players p ON r.player_id=p.player_id
            JOIN mlb_batting_stats b ON b.player_id=p.player_id AND b.split_id=1
            WHERE p.role NOT IN (11,12,13) AND b.year=? GROUP BY r.player_id""", (year_hi,)).fetchall()
        for r in prows:
            con, gap, pw, eye = norm(r["cntct"]), norm(r["pow"]), None, None
            gp, ey = norm(r["gap"]), norm(r["eye"])
            if None in (con, gp, norm(r["pow"]), ey):
                continue
            w = (tool_woba_fit[0] + tool_woba_fit[1]*con + tool_woba_fit[2]*gp
                 + tool_woba_fit[3]*norm(r["pow"]) + tool_woba_fit[4]*ey)
            bk = _b(r["pos"], r["role"])
            ifr = norm(r["ifr"]); ofr = norm(r["ofr"])
            dt = {bk: (ifr if bk in ("SS","2B","3B") else ofr), "ifr": ifr, "ofr": ofr}
            parts = _fr.total_runs(w, lg_woba, woba_scale,
                                   {"speed": norm(r["speed"]), "steal": norm(r["steal"])},
                                   dt, bk, br_curve=br_curve, def_curve=def_curve,
                                   positional_models=pmodels, pa=600, runs_per_win=9.5)
            # Per-bucket population run-mean (hybrid mapping center). Collected
            # over the WHOLE MLB-level population (no composite gate) so each
            # position's center reflects its true population, not the subset that
            # already has a stored composite.
            pop_runs_by_bucket.setdefault(bk, []).append(parts["total_runs"])
            # Non-positional (offensive) runs = total minus the positional
            # adjustment — the position-blind offensive center (Session 100).
            pop_off_runs.append(parts["total_runs"] - parts.get("positional_adj", 0.0))
            if r["composite_score"] is not None:
                pop_runs.append(parts["total_runs"]); pop_comps.append(r["composite_score"])
    import statistics as _st
    pop_runs_mean = _st.mean(pop_runs) if len(pop_runs) >= 10 else None
    pop_comp_mean = _st.mean(pop_comps) if len(pop_comps) >= 10 else None

    # Hybrid runs->composite mapping: per-position center (each bucket on its own
    # population run-mean) + WAR-anchored slope (pts_per_war / runs_per_win),
    # replacing the self-referential comp_sd=pstdev(prior composites) loop that
    # re-froze the compression. The slope is derived from the league's own
    # runs->WAR anchor, so one win of value is worth a fixed ~4 composite points.
    rpw_anchor = anchor.get("runs_per_win", 9.5) if anchor else 9.5
    pos_run_means = {bk: _st.mean(v) for bk, v in pop_runs_by_bucket.items() if len(v) >= 8}
    global_run_mean = (
        _st.mean([x for v in pop_runs_by_bucket.values() for x in v])
        if pop_runs_by_bucket else (pop_runs_mean or 0.0)
    )
    if pos_run_means:
        global_off_mean = _st.mean(pop_off_runs) if len(pop_off_runs) >= 10 else None
        comp_mapping = _fr.calibrate_hybrid_mapping(
            pos_run_means, global_run_mean, rpw_anchor,
            pts_per_war=COMPOSITE_PTS_PER_WAR, global_off_mean=global_off_mean)
    else:
        # Fallback to the legacy affine map if the population sample is too thin.
        comp_mapping = (
            _fr.calibrate_composite_mapping(totals, comps, pop_runs_mean, pop_comp_mean)
            if comps else {}
        )

    return {
        "woba_scale": round(woba_scale, 4),
        "lg_woba": round(lg_woba, 4),
        "woba_weights": {k: round(v, 4) for k, v in woba_wts.items()},
        "tool_woba_fit": tool_woba_fit,
        "br_curve": br_curve,
        "def_curve": def_curve,
        "fld_difficulty": fld_difficulty,
        "anchor": anchor,
        "comp_mapping": comp_mapping,
    }


def _solve_lstsq(X, y):
    """Normal-equations OLS with intercept (stdlib). X: list of feature lists."""
    p = len(X[0]) + 1
    rows = [[1.0] + list(x) for x in X]
    XtX = [[0.0] * p for _ in range(p)]; Xty = [0.0] * p
    for xi, yi in zip(rows, y):
        for a in range(p):
            Xty[a] += xi[a] * yi
            for b in range(p):
                XtX[a][b] += xi[a] * xi[b]
    M = [XtX[i][:] + [Xty[i]] for i in range(p)]
    for col in range(p):
        piv = max(range(col, p), key=lambda rr: abs(M[rr][col]))
        M[col], M[piv] = M[piv], M[col]
        d = M[col][col] or 1e-9
        M[col] = [v / d for v in M[col]]
        for rr in range(p):
            if rr != col:
                f = M[rr][col]
                M[rr] = [a - f * b for a, b in zip(M[rr], M[col])]
    return [round(M[i][p], 6) for i in range(p)]


# ---------------------------------------------------------------------------
# Per-tool transform curves (residualized marginal-WAR band fit)
# ---------------------------------------------------------------------------
# The rating bands aligned to TOOL_TRANSFORM_ANCHORS (28/40/50/60/72).
_TRANSFORM_BANDS = [(20, 35), (35, 45), (45, 55), (55, 65), (65, 85)]


def _fit_tool_transforms(rows, tool_cols, war_key="war"):
    """Fit residualized transform curves for a set of tools.

    For each tool, isolates its own contribution to WAR by removing the OLS-
    predicted contribution of the *other* tools (residualization), then bins
    the residual by rating band and hands the band means/counts to
    ``derive_tool_transform`` (which shrinks toward the per-tool prior,
    enforces monotonicity, and pins 50→0).

    Args:
        rows: sequence of dicts (or sqlite Rows) with normalized tool ratings
            under each ``tool_cols`` key and a WAR value under ``war_key``.
        tool_cols: list of tool names (keys already present in ``rows``).

    Returns:
        {tool: [delta_per_anchor...], ...} plus an ``_n`` key with sample size,
        or ``None`` if the sample is too small (< 40).
    """
    data = []
    for r in rows:
        vals = {t: r[t] for t in tool_cols}
        w = r[war_key]
        if any(v is None for v in vals.values()) or w is None:
            continue
        data.append((vals, float(w)))
    n = len(data)
    if n < 40:
        return None

    # Multivariate OLS: WAR ~ intercept + tools (for residualization).
    X = [[1.0] + [d[0][t] for t in tool_cols] for d in data]
    y = [d[1] for d in data]
    beta = _multivariate_ols(X, y)
    b0 = beta[0]
    bt = {t: beta[i + 1] for i, t in enumerate(tool_cols)}

    curves = {"_n": n}
    for t in tool_cols:
        band_vals = {b: [] for b in _TRANSFORM_BANDS}
        for vals, war in data:
            # Residual = WAR minus the other tools' predicted contribution.
            others = b0 + sum(bt[o] * vals[o] for o in tool_cols if o != t)
            resid = war - others
            v = vals[t]
            for b in _TRANSFORM_BANDS:
                if b[0] <= v < b[1]:
                    band_vals[b].append(resid)
                    break
        import statistics
        means = [(statistics.mean(band_vals[b]) if band_vals[b] else None)
                 for b in _TRANSFORM_BANDS]
        counts = [len(band_vals[b]) for b in _TRANSFORM_BANDS]
        prior = TOOL_TRANSFORM_PRIOR.get(t, TOOL_TRANSFORM_DEFAULT_PRIOR)
        curves[t] = derive_tool_transform(means, counts, prior=prior)
    return curves


def _calibrate_tool_transforms(conn, game_year, role_map):
    """Derive per-tool, per-role transform curves from residualized WAR bands.

    Returns a dict keyed by player-type/role (``hitter``/``SP``/``RP``) mapping
    to ``{tool: [delta_per_anchor...]}`` curves, for storage under the
    ``tool_transforms`` key of ``tool_weights.json``. Tools/roles with
    insufficient sample are omitted (the composite falls back to the global
    transform, then to per-tool priors via ``derive_tool_transform``).
    """
    year_hi = game_year - 1
    year_lo = year_hi - CALIBRATION_YEARS - 1  # wider window for band stability
    result = {}

    # Hitters — pooled across positions (transforms are per-tool, not per-position).
    hitter_rows = conn.execute("""
        SELECT r.cntct, r.gap, r.pow, r.eye, r.speed, b.war
        FROM latest_ratings r
        JOIN players p ON r.player_id = p.player_id
        JOIN mlb_batting_stats b ON b.player_id = p.player_id AND b.split_id = 1
        WHERE p.level = 1 AND p.role NOT IN (11, 12, 13)
          AND b.year >= ? AND b.year <= ? AND b.pa >= 200
    """, (year_lo, year_hi)).fetchall()
    h_norm = [{"contact": norm(r["cntct"]), "gap": norm(r["gap"]),
               "power": norm(r["pow"]), "eye": norm(r["eye"]),
               "speed": norm(r["speed"]), "war": r["war"]} for r in hitter_rows]
    h_curves = _fit_tool_transforms(h_norm, ["contact", "gap", "power", "eye", "speed"])
    if h_curves:
        result["hitter"] = {k: v for k, v in h_curves.items() if k != "_n"}

    # Pitchers — per role.
    pitcher_rows = conn.execute("""
        SELECT r.stf, r.mov, r.ctrl, ps.war, p.role, ps.ip, ps.gs
        FROM latest_ratings r
        JOIN players p ON r.player_id = p.player_id
        JOIN mlb_pitching_stats ps ON ps.player_id = p.player_id AND ps.split_id = 1
        WHERE p.level = 1 AND ps.year >= ? AND ps.year <= ?
    """, (year_lo, year_hi)).fetchall()
    for role, want in (("SP", lambda r: (r["gs"] or 0) > 3 and (r["ip"] or 0) >= 40),
                       ("RP", lambda r: (r["gs"] or 0) <= 3 and (r["ip"] or 0) >= 20)):
        p_norm = [{"stuff": norm(r["stf"]), "movement": norm(r["mov"]),
                   "control": norm(r["ctrl"]), "war": r["war"]}
                  for r in pitcher_rows if want(r)]
        p_curves = _fit_tool_transforms(p_norm, ["stuff", "movement", "control"])
        if p_curves:
            result[role] = {k: v for k, v in p_curves.items() if k != "_n"}

    return result or None


# Step 1: OVR_TO_WAR regression
# ---------------------------------------------------------------------------

def _calibrate_ovr_to_war(conn, game_year, role_map):
    """Run Ovr→WAR regression per position bucket using recent complete seasons."""
    year_lo = game_year - CALIBRATION_YEARS - 1  # exclusive lower bound
    year_hi = game_year - 1  # inclusive upper bound (exclude current partial season)

    # Guard: skip entirely if league doesn't expose OVR
    ovr_count = conn.execute(
        "SELECT COUNT(*) FROM latest_ratings WHERE ovr IS NOT NULL"
    ).fetchone()[0]
    if ovr_count < MIN_REGRESSION_N:
        return {}, {}

    # Hitters
    hitter_rows = conn.execute("""
        SELECT r.player_id, r.ovr, r.pot, p.age, p.pos, p.role,
               r.pot_c, r.pot_ss, r.pot_second_b, r.pot_third_b, r.pot_first_b,
               r.pot_lf, r.pot_cf, r.pot_rf,
               r.c, r.ss, r.second_b, r.third_b, r.first_b, r.lf, r.cf, r.rf,
               r.stm,
               r.pot_fst, r.pot_snk, r.pot_crv, r.pot_sld, r.pot_chg,
               r.pot_splt, r.pot_cutt, r.pot_cir_chg, r.pot_scr, r.pot_frk,
               r.pot_kncrv, r.pot_knbl,
               bs.war
        FROM latest_ratings r
        JOIN players p ON r.player_id = p.player_id
        JOIN mlb_batting_stats bs ON bs.player_id = p.player_id
        WHERE p.level = 1 AND bs.split_id = 1
          AND bs.year > ? AND bs.year <= ? AND bs.ab >= 300
          AND r.ovr IS NOT NULL
    """, (year_lo, year_hi)).fetchall()

    # Pitchers
    pitcher_rows = conn.execute("""
        SELECT r.player_id, r.ovr, r.pot, p.age, p.pos, p.role,
               r.stm,
               r.pot_fst, r.pot_snk, r.pot_crv, r.pot_sld, r.pot_chg,
               r.pot_splt, r.pot_cutt, r.pot_cir_chg, r.pot_scr, r.pot_frk,
               r.pot_kncrv, r.pot_knbl,
               (ps.war + COALESCE(ps.ra9war, ps.war)) / 2.0 as war,
               ps.gs, ps.ip
        FROM latest_ratings r
        JOIN players p ON r.player_id = p.player_id
        JOIN mlb_pitching_stats ps ON ps.player_id = p.player_id
        WHERE p.level = 1 AND ps.split_id = 1
          AND ps.year > ? AND ps.year <= ?
          AND r.ovr IS NOT NULL
          AND ((p.role IN (12,13) AND ps.ip >= 20 AND ps.gs <= 3)
               OR (COALESCE(p.role,0) NOT IN (12,13) AND ps.ip >= 40))
    """, (year_lo, year_hi)).fetchall()

    bucket_data = defaultdict(list)
    for r in hitter_rows:
        bucket = _bucket_player(r, role_map)
        bucket_data[bucket].append((r["ovr"], r["war"]))
    for r in pitcher_rows:
        bucket = _bucket_player(r, role_map)
        bucket_data[bucket].append((r["ovr"], r["war"]))

    # Run regression per bucket; fall back to grouped for small samples
    all_hitter_data = []
    for b in HITTER_BUCKETS:
        all_hitter_data.extend(bucket_data.get(b, []))

    regressions = {}
    for bucket in list(HITTER_BUCKETS) + list(PITCHER_BUCKETS):
        data = bucket_data.get(bucket, [])
        if len(data) >= MIN_REGRESSION_N:
            result = _linreg([d[0] for d in data], [d[1] for d in data])
            if result:
                regressions[bucket] = result
                continue
        # Fall back to grouped hitter regression
        if bucket in HITTER_BUCKETS and len(all_hitter_data) >= MIN_REGRESSION_N:
            result = _linreg([d[0] for d in all_hitter_data],
                             [d[1] for d in all_hitter_data])
            if result:
                regressions[bucket] = (*result[:3], f"grouped({len(all_hitter_data)})")

    return regressions, bucket_data


def _build_ovr_to_war_table(regressions):
    """Convert regression results into OVR_TO_WAR format: list of (Ovr, hitter, SP, RP) tuples.
    
    For hitters, uses position-specific regressions. The table stores per-position values
    rather than a single hitter column.
    """
    ovr_points = [80, 75, 70, 65, 60, 55, 50, 45, 40]
    table = {}  # bucket -> {ovr: war}

    for bucket in list(HITTER_BUCKETS) + list(PITCHER_BUCKETS):
        reg = regressions.get(bucket)
        if reg:
            slope, intercept = reg[0], reg[1]
            table[bucket] = {ovr: _war_at(slope, intercept, ovr) for ovr in ovr_points}
        else:
            # Use defaults from constants.py
            if bucket in PITCHER_BUCKETS:
                col = 2 if bucket == "SP" else 3
                table[bucket] = {row[0]: row[col] for row in OVR_TO_WAR}
            else:
                table[bucket] = {row[0]: row[1] for row in OVR_TO_WAR}

    return table


# ---------------------------------------------------------------------------
# Development curve calibration (gap closure, age runway, expected gaps)
# ---------------------------------------------------------------------------

def _calibrate_development_curves(conn):
    """Derive per-league development curves from cross-sectional OVR/POT data.

    Queries all players aged 17-26 with valid OVR/POT, computes mean
    realization (OVR/POT) and mean gap (POT-OVR) by age for hitters and
    pitchers separately.

    Returns dict with keys:
        gap_closure_hitter, gap_closure_pitcher: {age: rate}
        age_runway_hitter, age_runway_pitcher: {age: mult}
        expected_gap_hitter, expected_gap_pitcher: {age: gap}
    or None if insufficient data.
    """
    rows = conn.execute("""
        SELECT p.age,
               CASE WHEN p.pos = 1 THEN 1 ELSE 0 END as is_pitcher,
               AVG(CAST(r.ovr AS FLOAT) / NULLIF(r.pot, 0)) as mean_real,
               AVG(r.pot - r.ovr) as mean_gap,
               COUNT(*) as n
        FROM latest_ratings r
        JOIN players p ON r.player_id = p.player_id
        WHERE p.age BETWEEN 17 AND 26
          AND r.pot > 20 AND r.ovr > 0
        GROUP BY p.age, is_pitcher
        ORDER BY is_pitcher, p.age
    """).fetchall()

    if not rows:
        return None

    # Organize by type
    hitter_data = {}  # age -> (mean_real, mean_gap, n)
    pitcher_data = {}
    for r in rows:
        d = pitcher_data if r["is_pitcher"] else hitter_data
        d[r["age"]] = (r["mean_real"], r["mean_gap"], r["n"])

    MIN_N = 30  # minimum sample per age bucket

    result = {}
    for label, data in [("hitter", hitter_data), ("pitcher", pitcher_data)]:
        # Filter to ages with enough data
        ages = sorted(a for a, (_, _, n) in data.items() if n >= MIN_N)
        if len(ages) < 5:
            return None  # not enough age coverage

        # Terminal realization (age 26, or highest available)
        terminal_age = max(ages)
        terminal_real = data[terminal_age][0]

        # Gap closure: forward-looking. At age X, what fraction of the
        # remaining gap (1.0 - realization_X) will close by terminal?
        # closure_X = (terminal_real - real_X) / (1.0 - real_X)
        closure = {}
        for age in ages:
            real_x = data[age][0]
            remaining = 1.0 - real_x
            if remaining > 0.01:
                closure[age] = round((terminal_real - real_x) / remaining, 2)
            else:
                closure[age] = 0.0

        # --- Survivorship correction (age-increasing shrink toward a prior) ---
        # The cross-sectional closure above is upward-biased, worsening with age:
        # the game revises POT *down* for players who fail to develop, so a
        # washout's realization (OVR/POT) rises to ~1.0 as his ceiling is slashed
        # to meet his stagnant OVR. The formula can't distinguish "closed the gap
        # by developing" from "gap closed because POT was cut," so terminal_real
        # (age ~26) is inflated by relabeled failures, which flattens the age
        # falloff and over-credits older prospects' large unrealized gaps (e.g. a
        # 24-yo AAA bat projected to reach an elite ceiling at the same rate as a
        # 19-yo). We cannot measure true (longitudinal) closure yet — ratings_history
        # spans ~1 year vs a 3-6 year development arc (tracked: survivorship-bias
        # backlog item). As a principled interim correction we shrink the calibrated
        # closure toward the conservative (vMLB-derived) prior, with the shrink
        # increasing by age: trust the (less-contaminated) young data, lean on the
        # prior at older ages where POT-slashing contamination dominates. Spares
        # genuine young prospects (shrink 0 at age <=20); compresses only the older
        # speculative tail. Replace with a longitudinal fit once history accumulates.
        prior = _CLOSURE_PRIOR_PITCHER if label == "pitcher" else _CLOSURE_PRIOR_HITTER
        for age in list(closure.keys()):
            if age <= 20:
                shrink = 0.0
            elif age >= 25:
                shrink = 0.80
            else:
                shrink = (age - 20) / 5.0 * 0.80  # linear ramp 20->25
            if shrink > 0:
                # nearest-age prior value (prior tables are keyed by int age)
                pv = prior.get(age)
                if pv is None:
                    pk = min(prior.keys(), key=lambda k: abs(k - age))
                    pv = prior[pk]
                closure[age] = round((1.0 - shrink) * closure[age] + shrink * pv, 2)

        # Age runway: normalized to age 21 = 1.0.
        # Runway = remaining gap fraction relative to age 21's remaining gap.
        real_21 = data.get(21, (0.73, 0, 0))[0]
        remaining_21 = 1.0 - real_21
        runway = {}
        for age in ages:
            real_x = data[age][0]
            remaining_x = 1.0 - real_x
            if remaining_21 > 0.01:
                runway[age] = round(remaining_x / remaining_21, 2)
            else:
                runway[age] = 0.0

        # Expected gap: mean POT-OVR at each age (rounded to int)
        expected_gap = {}
        for age in ages:
            expected_gap[age] = round(data[age][1])

        result[f"gap_closure_{label}"] = closure
        result[f"age_runway_{label}"] = runway
        result[f"expected_gap_{label}"] = expected_gap
        result[f"calibration_n_{label}"] = {a: data[a][2] for a in ages}

    return result


def _calibrate_years_to_mlb(conn):
    """Derive years-to-MLB by level from mean age at each level vs young MLB debut age.

    Returns dict mapping level label → years, or None if insufficient data.
    """
    from statsplusplus.data.db import primary_league_predicate
    _cl, _pr = primary_league_predicate(_primary_lid(conn))
    young_mlb = conn.execute(
        f"SELECT AVG(age) FROM players p WHERE p.level = 1 AND p.age <= 26 AND {_cl}",
        _pr,
    ).fetchone()[0]
    if not young_mlb:
        return None

    rows = conn.execute("""
        SELECT CAST(p.level AS INTEGER) as lvl, AVG(p.age) as mean_age, COUNT(*) as n
        FROM players p
        JOIN latest_ratings r ON p.player_id = r.player_id
        WHERE CAST(p.level AS INTEGER) >= 2 AND r.pot >= 40 AND r.ovr > 0
          AND p.age BETWEEN 17 AND 25
        GROUP BY CAST(p.level AS INTEGER)
    """).fetchall()

    if not rows:
        return None

    level_names = {2: "AAA", 3: "AA", 4: "A", 5: "A-Short",
                   6: "Rookie", 8: "Intl", 10: "A-Short", 11: "DSL"}
    aliases = {"Rookie": ["USL"]}

    result = {"MLB": 0}
    for r in rows:
        name = level_names.get(int(r["lvl"]))
        if not name or r["n"] < 20:
            continue
        yrs = round(max(0.5, young_mlb - r["mean_age"]), 1)
        result[name] = yrs
        for alias in aliases.get(name, []):
            result[alias] = yrs

    return result if len(result) > 2 else None


# ---------------------------------------------------------------------------
# COMPOSITE_TO_WAR regression (runs in calibrate pass 2)
# ---------------------------------------------------------------------------

def _calibrate_composite_to_war(conn, game_year, role_map):
    """Run Composite_Score→WAR regression per position bucket.

    Same methodology as _calibrate_ovr_to_war() but reads composite_score
    column instead of ovr. Falls back gracefully when composite_score data
    is insufficient (first run before evaluation engine has populated scores).

    Returns (regressions, bucket_data) or (None, None) when insufficient data.
    """
    year_lo = game_year - CALIBRATION_YEARS - 1
    year_hi = game_year - 1

    # Check if composite_score data exists at all
    check = conn.execute(
        "SELECT COUNT(*) FROM latest_ratings WHERE composite_score IS NOT NULL"
    ).fetchone()[0]
    if check < MIN_REGRESSION_N:
        return None, None

    # Hitters
    hitter_rows = conn.execute("""
        SELECT r.player_id, r.composite_score, r.pot, p.age, p.pos, p.role,
               r.pot_c, r.pot_ss, r.pot_second_b, r.pot_third_b, r.pot_first_b,
               r.pot_lf, r.pot_cf, r.pot_rf,
               r.c, r.ss, r.second_b, r.third_b, r.first_b, r.lf, r.cf, r.rf,
               r.stm, r.ovr,
               r.pot_fst, r.pot_snk, r.pot_crv, r.pot_sld, r.pot_chg,
               r.pot_splt, r.pot_cutt, r.pot_cir_chg, r.pot_scr, r.pot_frk,
               r.pot_kncrv, r.pot_knbl,
               bs.war
        FROM latest_ratings r
        JOIN players p ON r.player_id = p.player_id
        JOIN mlb_batting_stats bs ON bs.player_id = p.player_id
        WHERE p.level = 1 AND bs.split_id = 1
          AND bs.year > ? AND bs.year <= ? AND bs.ab >= 300
          AND r.composite_score IS NOT NULL
    """, (year_lo, year_hi)).fetchall()

    # Pitchers
    pitcher_rows = conn.execute("""
        SELECT r.player_id, r.composite_score, r.pot, p.age, p.pos, p.role,
               r.stm,
               r.pot_fst, r.pot_snk, r.pot_crv, r.pot_sld, r.pot_chg,
               r.pot_splt, r.pot_cutt, r.pot_cir_chg, r.pot_scr, r.pot_frk,
               r.pot_kncrv, r.pot_knbl,
               (ps.war + COALESCE(ps.ra9war, ps.war)) / 2.0 as war,
               ps.gs, ps.ip
        FROM latest_ratings r
        JOIN players p ON r.player_id = p.player_id
        JOIN mlb_pitching_stats ps ON ps.player_id = p.player_id
        WHERE p.level = 1 AND ps.split_id = 1
          AND ps.year > ? AND ps.year <= ?
          AND r.composite_score IS NOT NULL
          AND ((p.role IN (12,13) AND ps.ip >= 20 AND ps.gs <= 3)
               OR (COALESCE(p.role,0) NOT IN (12,13) AND ps.ip >= 40))
    """, (year_lo, year_hi)).fetchall()

    bucket_data = defaultdict(list)
    for r in hitter_rows:
        bucket = _bucket_player(r, role_map)
        bucket_data[bucket].append((r["composite_score"], r["war"]))
    for r in pitcher_rows:
        bucket = _bucket_player(r, role_map)
        bucket_data[bucket].append((r["composite_score"], r["war"]))

    # Check if we have enough total data
    total_data = sum(len(v) for v in bucket_data.values())
    if total_data < MIN_REGRESSION_N:
        return None, None

    # Run regression per bucket; fall back to grouped for small samples
    all_hitter_data = []
    for b in HITTER_BUCKETS:
        all_hitter_data.extend(bucket_data.get(b, []))

    regressions = {}
    for bucket in list(HITTER_BUCKETS) + list(PITCHER_BUCKETS):
        data = bucket_data.get(bucket, [])
        if len(data) >= MIN_REGRESSION_N:
            result = _linreg([d[0] for d in data], [d[1] for d in data])
            if result:
                regressions[bucket] = result
                continue
        # Fall back to grouped hitter regression
        if bucket in HITTER_BUCKETS and len(all_hitter_data) >= MIN_REGRESSION_N:
            result = _linreg([d[0] for d in all_hitter_data],
                             [d[1] for d in all_hitter_data])
            if result:
                regressions[bucket] = (*result[:3], f"grouped({len(all_hitter_data)})")

    return regressions, bucket_data


# ---------------------------------------------------------------------------
# Step 2: FV_TO_PEAK_WAR — derived from OVR_TO_WAR
# ---------------------------------------------------------------------------

def _derive_fv_to_peak_war(ovr_table):
    """Map FV grades to peak WAR using the calibrated OVR_TO_WAR.
    
    FV represents expected peak Ovr. A prospect with FV 55 is expected to
    peak around Ovr 55-60. We use FV+5 as the expected peak Ovr (prospects
    who reach their FV typically settle slightly above it at peak).
    
    Produces per-bucket tables for all positions so the surplus model can
    use position-specific WAR expectations (a FV 50 COF produces less WAR
    than a FV 50 SS).
    """
    fv_points = [80, 70, 65, 60, 55, 50, 45, 40]

    def _interp_table(tbl, ovr):
        """Interpolate from a {ovr: war} dict."""
        pts = sorted(tbl.keys())
        if ovr >= pts[-1]:
            return tbl[pts[-1]]
        if ovr <= pts[0]:
            return tbl[pts[0]]
        for i in range(len(pts) - 1):
            if pts[i] <= ovr <= pts[i + 1]:
                t = (ovr - pts[i]) / (pts[i + 1] - pts[i])
                return tbl[pts[i]] + t * (tbl[pts[i + 1]] - tbl[pts[i]])
        return tbl[pts[0]]

    # Per-bucket hitter FV→WAR tables
    hitter_fv_tables = {}
    for bucket in HITTER_BUCKETS:
        if bucket in ovr_table:
            hitter_fv_tables[bucket] = {}
            for fv in fv_points:
                peak_ovr = min(fv + 5, 80)
                hitter_fv_tables[bucket][fv] = round(
                    _interp_table(ovr_table[bucket], peak_ovr), 1)

    # Generic hitter average (fallback for unknown buckets)
    hitter_fv_avg = {}
    for fv in fv_points:
        peak_ovr = min(fv + 5, 80)
        wars = [_interp_table(ovr_table[b], peak_ovr)
                for b in HITTER_BUCKETS if b in ovr_table]
        hitter_fv_avg[fv] = round(sum(wars) / len(wars), 1) if wars else FV_TO_PEAK_WAR.get(fv, 2.0)

    # SP FV→WAR
    sp_fv = {}
    if "SP" in ovr_table:
        for fv in fv_points:
            peak_ovr = min(fv + 5, 80)
            sp_fv[fv] = round(_interp_table(ovr_table["SP"], peak_ovr), 1)
    else:
        sp_fv = dict(FV_TO_PEAK_WAR)

    # RP FV→WAR
    rp_fv = {}
    if "RP" in ovr_table:
        for fv in fv_points:
            peak_ovr = min(fv + 5, 80)
            rp_fv[fv] = round(_interp_table(ovr_table["RP"], peak_ovr), 1)
    else:
        rp_fv = dict(FV_TO_PEAK_WAR_RP)

    return hitter_fv_avg, hitter_fv_tables, sp_fv, rp_fv


# ---------------------------------------------------------------------------
# Step 3: ARB_PCT calibration
# ---------------------------------------------------------------------------

def _calibrate_arb_pct(conn, game_year, dpw):
    """Compute arb salary as fraction of market value by estimated arb year.

    Filters: WAR >= 1.0 (avoids noise from bad-year players whose salary
    looks like a huge % of near-zero market value) and pct < 1.5 (outlier cap).
    Requires N >= 10 per arb year; falls back to defaults otherwise.
    """
    year_lo = game_year - CALIBRATION_YEARS
    year_hi = game_year - 1

    from statsplusplus.data.db import primary_league_predicate
    _cl, _pr = primary_league_predicate(_primary_lid(conn))
    rows = conn.execute(f"""
        SELECT c.player_id, p.age, c.salary_0, r.ovr
        FROM contracts c
        JOIN players p ON c.player_id = p.player_id
        JOIN latest_ratings r ON r.player_id = p.player_id
        WHERE c.years = 1 AND c.salary_0 > ? AND c.salary_0 < 20000000
          AND p.age < 30 AND p.level = 1 AND {_cl}
    """, (_cfg.minimum_salary, *_pr)).fetchall()

    arb_data = defaultdict(list)
    for r in rows:
        pid = r["player_id"]
        svc = conn.execute("""
            SELECT COUNT(DISTINCT year) FROM (
                SELECT year FROM mlb_batting_stats WHERE player_id=? AND split_id=1 AND ab >= 100
                UNION
                SELECT year FROM mlb_pitching_stats WHERE player_id=? AND split_id=1 AND ip >= 20
            )
        """, (pid, pid)).fetchone()[0]

        # Get prior year WAR
        bat = conn.execute(
            "SELECT SUM(war) as war FROM mlb_batting_stats WHERE player_id=? AND split_id=1 AND year=? AND ab >= 100",
            (pid, game_year - 1)).fetchone()
        pit = conn.execute(
            "SELECT SUM((war + COALESCE(ra9war, war))/2.0) as war FROM mlb_pitching_stats WHERE player_id=? AND split_id=1 AND year=? AND ip >= 20",
            (pid, game_year - 1)).fetchone()

        war = (pit["war"] if pit and pit["war"] is not None else
               bat["war"] if bat and bat["war"] is not None else None)
        if war is None or war < 1.0:
            continue

        mkt = war * dpw
        pct = r["salary_0"] / mkt
        arb_yr = max(1, svc - 2)
        if 1 <= arb_yr <= 3 and pct < 1.5:
            arb_data[arb_yr].append(pct)

    # Use median (robust to outliers), require N >= 10
    import statistics
    result = {}
    for yr in (1, 2, 3):
        pcts = arb_data.get(yr, [])
        if len(pcts) >= 10:
            result[yr] = round(statistics.median(pcts), 2)
        else:
            result[yr] = ARB_PCT[yr]

    # Enforce monotonic: arb 1 <= arb 2 <= arb 3
    if result[1] > result[2]:
        result[1] = result[2]
    if result[2] > result[3]:
        result[2] = result[3]

    return result


# ---------------------------------------------------------------------------
# Step 3b: Perpetual arb salary model calibration
# ---------------------------------------------------------------------------

def _calibrate_arb_salary_model(conn, game_year, dpw):
    """Calibrate the growth+ceiling arb salary model for perpetual arb leagues.

    Fits parameters from actual 1-year contract data:
      salary = min(growth, ceiling), floor at min_sal
      growth  = min_sal + k × max(0, career_WAR - discount)^exp
      ceiling = ceiling_pct × current_WAR × $/WAR

    Only uses players on 1-year contracts (true arb, not long-term deals).
    Requires WAR >= 0.5 and at least 30 qualifying players.

    Returns dict with keys: k, exp, discount, ceiling_pct, calibration_n.
    Returns None if insufficient data.
    """
    import math
    import statistics

    min_sal = _cfg.minimum_salary

    # Gather 1-year contract players with career WAR data
    from statsplusplus.data.db import primary_league_predicate
    _cl, _pr = primary_league_predicate(_primary_lid(conn))
    rows = conn.execute(f"""
        SELECT p.player_id, p.age, c.salary_0
        FROM players p
        JOIN contracts c ON p.player_id = c.player_id
        WHERE p.level = '1' AND c.years = 1 AND {_cl}
    """, _pr).fetchall()

    data = []
    for r in rows:
        pid = r["player_id"]
        sal = r["salary_0"] or 0
        if sal < min_sal:
            continue

        # Career WAR (sum of all seasons)
        career_bat = conn.execute(
            "SELECT COALESCE(SUM(war), 0) FROM mlb_batting_stats WHERE player_id=? AND split_id=1",
            (pid,)).fetchone()[0]
        career_pit = conn.execute(
            "SELECT COALESCE(SUM((war + COALESCE(ra9war, war))/2.0), 0) FROM mlb_pitching_stats WHERE player_id=? AND split_id=1",
            (pid,)).fetchone()[0]
        career_war = (career_bat or 0) + (career_pit or 0)

        # Prior year WAR (for ceiling fitting)
        prior_bat = conn.execute(
            "SELECT COALESCE(SUM(war), 0) FROM mlb_batting_stats WHERE player_id=? AND split_id=1 AND year=?",
            (pid, game_year - 1)).fetchone()[0]
        prior_pit = conn.execute(
            "SELECT COALESCE(SUM((war + COALESCE(ra9war, war))/2.0), 0) FROM mlb_pitching_stats WHERE player_id=? AND split_id=1 AND year=?",
            (pid, game_year - 1)).fetchone()[0]
        prior_war = max((prior_bat or 0), (prior_pit or 0))

        if career_war < 0.5:
            continue

        data.append({
            "salary": sal, "career_war": career_war,
            "prior_war": prior_war, "age": r["age"],
        })

    if len(data) < 30:
        return None

    # --- Fit growth parameters via log-log regression ---
    # Model: salary - min_sal = k × max(0, career_war - discount)^exp
    # Try discount values and pick the one with best fit

    best_r2 = -1
    best_params = None

    for discount_try in [3.0, 4.0, 5.0, 6.0, 7.0, 8.0, 9.0, 10.0]:
        log_data = []
        for d in data:
            effective = d["career_war"] - discount_try
            excess_sal = d["salary"] - min_sal
            if effective > 0.5 and excess_sal > 0:
                log_data.append((math.log(effective), math.log(excess_sal)))

        if len(log_data) < 20:
            continue

        # Linear regression on log-log: log(sal - min) = log(k) + exp × log(eff_war)
        n = len(log_data)
        sx = sum(x for x, y in log_data)
        sy = sum(y for x, y in log_data)
        sxy = sum(x * y for x, y in log_data)
        sxx = sum(x * x for x, y in log_data)

        denom = n * sxx - sx * sx
        if denom == 0:
            continue

        exp_fit = (n * sxy - sx * sy) / denom
        log_k_fit = (sy - exp_fit * sx) / n
        k_fit = math.exp(log_k_fit)

        # R² calculation
        y_mean = sy / n
        ss_tot = sum((y - y_mean) ** 2 for x, y in log_data)
        ss_res = sum((y - (log_k_fit + exp_fit * x)) ** 2 for x, y in log_data)
        r2 = 1 - ss_res / ss_tot if ss_tot > 0 else 0

        if r2 > best_r2:
            best_r2 = r2
            best_params = (k_fit, exp_fit, discount_try)

    if best_params is None:
        return None

    k, exp, discount = best_params

    # Sanity clamp: exp should be 0.5-1.5, k > 0
    exp = max(0.5, min(1.5, exp))
    k = max(100, k)

    # --- Fit ceiling_pct ---
    # For established players (career_war > 15, prior_war > 2), salary should be
    # hitting the ceiling. ceiling_pct = median(salary / (prior_war × dpw))
    ceiling_data = [d["salary"] / (d["prior_war"] * dpw)
                    for d in data
                    if d["career_war"] > 15 and d["prior_war"] > 2.0 and d["prior_war"] * dpw > 0]

    if len(ceiling_data) >= 10:
        ceiling_pct = statistics.median(ceiling_data)
        ceiling_pct = max(0.20, min(0.80, ceiling_pct))  # sanity clamp
    else:
        ceiling_pct = 0.35  # fallback

    return {
        "k": round(k, 1),
        "exp": round(exp, 3),
        "discount": round(discount, 1),
        "ceiling_pct": round(ceiling_pct, 3),
        "calibration_n": len(data),
        "calibration_r2": round(best_r2, 4),
    }


# ---------------------------------------------------------------------------
# Step 4: Scarcity curve
# ---------------------------------------------------------------------------

def _calibrate_scarcity(conn, game_date):
    """Compute scarcity multiplier by Pot band. Mid-season only.
    
    Measures how concentrated talent is at each Pot level among rostered
    players (team_id > 0). Uses the fraction of rostered players at each
    Pot who are NOT on MLB rosters as a proxy for availability — low-Pot
    talent is abundant in the minors, high-Pot talent gets absorbed into MLB.
    
    Compares each band's non-MLB rate to the baseline (Pot 38-42) and maps
    through a sigmoid. Adapts to leagues with different roster structures.
    Returns None during offseason.
    """
    game_month = int(game_date[5:7])
    if game_month < 4 or game_month > 10:
        print("  Scarcity: skipped (offseason — FA pool is flooded)")
        return None

    from statsplusplus.data.db import primary_league_predicate
    _cl, _pr = primary_league_predicate(_primary_lid(conn))
    rows = conn.execute(f"""
        SELECT r.pot,
               SUM(CASE WHEN p.level != 1 THEN 1 ELSE 0 END) as non_mlb,
               COUNT(*) as total
        FROM latest_ratings r
        JOIN players p ON r.player_id = p.player_id
        WHERE r.pot >= 38 AND p.team_id > 0 AND p.age BETWEEN 18 AND 32 AND {_cl}
        GROUP BY r.pot ORDER BY r.pot
    """, _pr).fetchall()

    if not rows:
        return None

    # Group into 2-point bands for smoothing
    bands = defaultdict(lambda: [0, 0])
    for r in rows:
        center = (r["pot"] // 2) * 2
        bands[center][0] += r["non_mlb"]
        bands[center][1] += r["total"]

    avail_rates = {}
    for center in sorted(bands.keys()):
        non_mlb, total = bands[center]
        if total >= 15:
            avail_rates[center] = non_mlb / total

    if not avail_rates:
        return None

    # Baseline: average non-MLB rate at Pot 38-42 (abundant talent)
    baseline_pts = [v for k, v in avail_rates.items() if k <= 42]
    baseline = sum(baseline_pts) / len(baseline_pts) if baseline_pts else 0.95

    # Map ratio-to-baseline through a sigmoid:
    # ratio ~1.0 (as available as low-Pot talent) → scarcity 0.0
    # ratio ~0.65 → scarcity ~0.5
    # ratio ~0.3 → scarcity ~0.95
    import math
    def _ratio_to_scarcity(ratio):
        if ratio <= 0:
            return 1.0
        return max(0.0, min(1.0, 1.0 / (1.0 + math.exp(10 * (ratio - 0.65)))))

    raw = {}
    for pot in sorted(avail_rates.keys()):
        ratio = avail_rates[pot] / baseline if baseline > 0 else 0
        raw[pot] = round(_ratio_to_scarcity(ratio), 2)

    # Enforce monotonic non-decreasing
    pts = sorted(raw.keys())
    scarcity = {}
    prev = 0.0
    for pot in pts:
        val = max(prev, raw[pot])
        scarcity[pot] = val
        prev = val

    # Find where scarcity first hits 1.0 and cap
    result = {}
    hit_one = False
    for pot in pts:
        if hit_one:
            continue
        result[pot] = scarcity[pot]
        if scarcity[pot] >= 1.0:
            hit_one = True
    result[80] = 1.0

    return result


# ---------------------------------------------------------------------------
# Step 5b: Carrying tool calibration
# ---------------------------------------------------------------------------

# Offensive tools eligible for carrying tool analysis (speed excluded per Req 8.5)
_OFFENSIVE_TOOLS = ("contact", "gap", "power", "eye")
# DB column names corresponding to each offensive tool
_TOOL_DB_COLS = {"contact": "cntct", "gap": "gap", "power": "pow", "eye": "eye"}
# Minimum qualifying players with 65+ grade for a position/tool combo (Req 8.4)
_MIN_CARRYING_TOOL_N = 10


def _calibrate_carrying_tools(conn, game_year, role_map):
    """Derive carrying tool parameters from WAR regression data.

    For each position/tool combination:
    1. Compute P85 threshold for that tool at that position (top ~15%).
    2. Compute mean WAR for players at or above the threshold.
    3. Compute mean WAR for all players at that position.
    4. WAR premium = difference.
    5. Compute scarcity percentage (% of players above threshold).

    Using a percentile-based threshold adapts to league-specific tool
    distributions (e.g. VMLB has tighter distributions than EMLB).

    Excludes speed at all positions. Excludes combinations with fewer
    than 10 qualifying players.

    Args:
        conn: SQLite connection.
        game_year: Current game year.
        role_map: Role mapping dict.

    Returns:
        Carrying tool config dict, or None if insufficient data.
    """
    year_lo = game_year - CALIBRATION_YEARS - 1  # exclusive lower bound
    year_hi = game_year - 1  # inclusive upper bound

    rows = conn.execute("""
        SELECT r.player_id, r.cntct, r.gap, r.pow, r.eye,
               r.pot_c, r.pot_ss, r.pot_second_b, r.pot_third_b, r.pot_first_b,
               r.pot_lf, r.pot_cf, r.pot_rf,
               r.c, r.ss, r.second_b, r.third_b, r.first_b, r.lf, r.cf, r.rf,
               r.stm, r.ovr, r.pot,
               r.pot_fst, r.pot_snk, r.pot_crv, r.pot_sld, r.pot_chg,
               r.pot_splt, r.pot_cutt, r.pot_cir_chg, r.pot_scr, r.pot_frk,
               r.pot_kncrv, r.pot_knbl,
               p.age, p.pos, p.role,
               bs.war
        FROM latest_ratings r
        JOIN players p ON r.player_id = p.player_id
        JOIN mlb_batting_stats bs ON bs.player_id = p.player_id
        WHERE p.level = 1 AND bs.split_id = 1
          AND bs.year > ? AND bs.year <= ? AND bs.ab >= 300
    """, (year_lo, year_hi)).fetchall()

    # Group players by position bucket, collecting tool grades and WAR
    # bucket -> list of {"contact": int, "gap": int, ..., "war": float}
    bucket_players = defaultdict(list)
    for r in rows:
        bucket = _bucket_player(r, role_map)
        if bucket not in HITTER_BUCKETS:
            continue

        contact = norm(r["cntct"])
        gap = norm(r["gap"])
        power = norm(r["pow"])
        eye = norm(r["eye"])
        war = r["war"]

        if war is None:
            continue

        bucket_players[bucket].append({
            "contact": contact,
            "gap": gap,
            "power": power,
            "eye": eye,
            "war": float(war),
        })

    # For each position/tool combo, compute WAR premium and scarcity
    positions_config = {}
    total_combos = 0

    for bucket in HITTER_BUCKETS:
        players = bucket_players.get(bucket, [])
        if not players:
            continue

        # Position mean WAR (all players at this position)
        all_wars = [p["war"] for p in players]
        pos_mean_war = sum(all_wars) / len(all_wars)
        total_at_pos = len(players)

        carrying_tools = {}
        for tool in _OFFENSIVE_TOOLS:
            # Dynamic threshold: P85 of tool distribution at this position
            # (top ~15% = "elite" for this league's scale)
            tool_vals = sorted(
                [p[tool] for p in players if p[tool] is not None]
            )
            if len(tool_vals) < _MIN_CARRYING_TOOL_N:
                continue
            threshold = tool_vals[int(len(tool_vals) * 0.85)]

            qualified = [p for p in players
                         if p[tool] is not None and p[tool] >= threshold]
            n_qualified = len(qualified)

            if n_qualified < _MIN_CARRYING_TOOL_N:
                continue

            # Mean WAR for players above threshold
            tool_mean_war = sum(p["war"] for p in qualified) / n_qualified

            # WAR premium = difference from position mean
            war_premium = tool_mean_war - pos_mean_war

            # Skip if premium is zero or negative (tool doesn't help)
            if war_premium <= 0:
                continue

            # Scarcity: % of players at position above threshold
            scarcity_pct = n_qualified / total_at_pos

            # Convert raw WAR premium to war_premium_factor
            # Factor = raw_war_premium / 5.0 (scaling to 20-80 scouting scale)
            war_premium_factor = round(war_premium / 5.0, 2)

            carrying_tools[tool] = {
                "war_premium_factor": war_premium_factor,
                "_calibration": {
                    "threshold": int(threshold),
                    "n_qualified": n_qualified,
                    "n_total": total_at_pos,
                    "war_premium_raw": round(war_premium, 3),
                    "scarcity_pct": round(scarcity_pct, 3),
                    "tool_mean_war": round(tool_mean_war, 3),
                    "pos_mean_war": round(pos_mean_war, 3),
                },
            }
            total_combos += 1

        if carrying_tools:
            positions_config[bucket] = {"carrying_tools": carrying_tools}

    if total_combos == 0:
        return None

    config = {
        "version": 1,
        "source": "calibrated",
        "positions": positions_config,
        "scarcity_schedule": [
            {"threshold": 65, "multiplier": 1.0},
            {"threshold": 70, "multiplier": 1.5},
            {"threshold": 75, "multiplier": 2.0},
            {"threshold": 80, "multiplier": 3.0},
        ],
    }

    return config


# ---------------------------------------------------------------------------
# Positional rating estimation from defensive tools
# ---------------------------------------------------------------------------

# For each position, which defensive tools predict the positional grade.
_POS_MODEL_FEATURES = {
    "pot_ss":       ["ifr", "ifa", "ife", "tdp"],
    "pot_second_b": ["ifr", "ifa", "ife", "tdp"],
    "pot_third_b":  ["ifr", "ifa", "ife", "tdp"],
    "pot_cf":       ["ofr", "ofa", "ofe"],
    "pot_lf":       ["ofr", "ofa", "ofe"],
    "pot_rf":       ["ofr", "ofa", "ofe"],
    "pot_first_b":  ["ifr", "ifa", "ife", "tdp", "height"],
    "pot_c":        ["c_arm", "c_blk", "c_frm"],
}


def _multivariate_ols(X, y):
    """Solve multivariate OLS via normal equations with Gaussian elimination.
    X should already include the intercept column (column of 1s).
    Returns coefficient vector beta."""
    n = len(y)
    k = len(X[0])
    # Build augmented matrix [X^T X | X^T y]
    XtX = [[sum(X[i][a] * X[i][b] for i in range(n)) for b in range(k)] for a in range(k)]
    Xty = [sum(X[i][a] * y[i] for i in range(n)) for a in range(k)]
    A = [XtX[i][:] + [Xty[i]] for i in range(k)]
    # Gaussian elimination with partial pivoting
    for col in range(k):
        max_row = max(range(col, k), key=lambda r: abs(A[r][col]))
        A[col], A[max_row] = A[max_row], A[col]
        if abs(A[col][col]) < 1e-10:
            continue
        for row in range(col + 1, k):
            f = A[row][col] / A[col][col]
            for j in range(col, k + 1):
                A[row][j] -= f * A[col][j]
    # Back-substitution
    beta = [0.0] * k
    for i in range(k - 1, -1, -1):
        beta[i] = A[i][k]
        for j in range(i + 1, k):
            beta[i] -= A[i][j] * beta[j]
        if abs(A[i][i]) > 1e-10:
            beta[i] /= A[i][i]
    return beta


def _derive_positional_adjustments(conn, shrink_k=20):
    """Per-league positional WAR adjustments from observed results.

    Regress WAR/600PA on the player's offense, baserunning and defense grades
    plus a position indicator (PA-weighted, MLB regulars, last 3 seasons). The
    position coefficients, centered on the PA-weighted mean, are what that
    position earns in WAR beyond its players' ratings. Each is shrunk toward the
    real-MLB default by n/(n+k) because small samples are noisy, and the
    defaults stay for 1B-DH/SP/RP positions that can't be estimated this way.
    Returns {bucket: adj} or {} if there isn't enough data.
    """
    from statsplusplus.utils.positions import _POSITIONAL_WAR_ADJ_DEFAULT as _PRIOR
    bmap = {2: "C", 3: "1B", 4: "2B", 5: "3B", 6: "SS", 7: "COF", 8: "CF", 9: "COF"}
    buckets = ["C", "1B", "2B", "3B", "SS", "CF", "COF"]
    try:
        y = conn.execute("SELECT MAX(year) FROM batting_stats").fetchone()[0]
        if not y:
            return {}
        rows = conn.execute("""
            SELECT p.pos, r.offensive_grade, r.baserunning_value, r.defensive_value,
                   SUM(b.war) * 600.0 / SUM(b.pa), SUM(b.pa)
            FROM batting_stats b JOIN players p ON p.player_id = b.player_id
            JOIN latest_ratings r ON r.player_id = b.player_id
            WHERE b.split_id = 1 AND b.year BETWEEN ? AND ? AND p.pos BETWEEN 2 AND 9
              AND p.level = '1' AND r.offensive_grade IS NOT NULL
              AND r.baserunning_value IS NOT NULL AND r.defensive_value IS NOT NULL
            GROUP BY p.player_id HAVING SUM(b.pa) >= 300""", (y - 2, y)).fetchall()
    except Exception:
        return {}
    if len(rows) < 80:
        return {}
    X, Y, bks = [], [], []
    for r in rows:
        bk = bmap[r[0]]
        w = math.sqrt(r[5])
        ind = [1.0 if bk == b else 0.0 for b in buckets]
        X.append([w * v for v in (r[1], r[2], r[3], *ind)])
        Y.append(w * r[4])
        bks.append(bk)
    beta = _multivariate_ols(X, Y)
    eff = dict(zip(buckets, beta[3:]))
    counts = {b: bks.count(b) for b in buckets}
    mean = sum(eff[b] * counts[b] for b in buckets) / len(bks)
    out = {}
    for b in buckets:
        n = counts[b]
        out[b] = round((n / (n + shrink_k)) * (eff[b] - mean) + (shrink_k / (n + shrink_k)) * _PRIOR[b], 2)
    return out


def _calibrate_positional_models(conn):
    """Fit OLS models predicting positional ratings from defensive tools.

    Returns dict: {position: {"features": [...], "coefficients": [...], "r2": float, "n": int}}
    """
    models = {}
    from statsplusplus.data.db import primary_league_predicate
    _cl, _pr = primary_league_predicate(_primary_lid(conn))
    for pos_col, features in _POS_MODEL_FEATURES.items():
        feat_sql = ", ".join(f"r.{f}" for f in features)
        # Only train on players who have a rating at this position AND have
        # defensive tools. Scope to the primary league (exclude co-resident NPB).
        rows = conn.execute(
            f"SELECT r.{pos_col}, {feat_sql} FROM latest_ratings r "
            f"JOIN players p ON p.player_id = r.player_id "
            f"WHERE r.{pos_col} > 0 AND r.{features[0]} > 0 AND {_cl}",
            _pr,
        ).fetchall()
        if len(rows) < 30:
            continue
        y = [float(r[0]) for r in rows]
        X = [[1.0] + [float(r[i + 1]) for i in range(len(features))] for r in rows]
        beta = _multivariate_ols(X, y)
        # Compute R² and MAE
        pred = [sum(beta[j] * X[i][j] for j in range(len(beta))) for i in range(len(X))]
        mean_y = sum(y) / len(y)
        ss_res = sum((y[i] - pred[i]) ** 2 for i in range(len(y)))
        ss_tot = sum((y[i] - mean_y) ** 2 for i in range(len(y)))
        r2 = 1 - ss_res / ss_tot if ss_tot > 0 else 0
        mae = sum(abs(y[i] - pred[i]) for i in range(len(y))) / len(y)
        models[pos_col] = {
            "features": features,
            "coefficients": beta,  # [intercept, coeff1, coeff2, ...]
            "r2": round(r2, 4),
            "mae": round(mae, 2),
            "n": len(rows),
        }
    return models


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------

def calibrate(dry_run=False):
    league_dir = get_league_dir()
    conn = _get_connection(league_dir)

    with open(league_dir / "config" / "state.json") as f:
        state = json.load(f)
    game_date = state["game_date"]
    game_year = int(game_date[:4])

    with open(league_dir / "config" / "league_averages.json") as f:
        avgs = json.load(f)
    dpw = avgs.get("dollar_per_war", DEFAULT_DOLLARS_PER_WAR)

    role_map = {str(k): v for k, v in _cfg.role_map.items()}

    print(f"Calibrating model weights for game date {game_date}")
    print(f"  Using {CALIBRATION_YEARS} years of data ({game_year - CALIBRATION_YEARS}-{game_year - 1})")
    print(f"  $/WAR: ${dpw:,.0f}")
    print()

    # Step 0: Tool weight regression (NEW)
    print("=== Tool Weight Regression (Step 0) ===")
    tool_weights = _calibrate_tool_weights(conn, game_year, role_map)
    if tool_weights:
        # _calibrate_tool_weights() regresses hitters/pitchers pooled across
        # positions (not per-bucket), so calibration_n only carries three
        # keys: hitter_offensive, pitcher_SP, pitcher_RP — report those
        # directly instead of a per-position breakdown the current
        # implementation doesn't produce.
        cal_n = tool_weights.get("calibration_n", {})
        print(f"  hitter offensive  N={cal_n.get('hitter_offensive', 0)}")
        print(f"  pitcher SP        N={cal_n.get('pitcher_SP', 0)}")
        print(f"  pitcher RP        N={cal_n.get('pitcher_RP', 0)}")

        if not dry_run:
            tw_path = league_dir / "config" / "tool_weights.json"
            with open(tw_path, "w") as f:
                json.dump(tool_weights, f, indent=2)
            print(f"  Wrote {tw_path}")
    else:
        print("  No tool weight data available — using defaults")
    print()

    # Step 0b: Per-tool transform curves (residualized marginal-WAR band fit)
    print("=== Tool Transform Curves (Step 0b) ===")
    tool_transforms = _calibrate_tool_transforms(conn, game_year, role_map)
    if tool_transforms:
        for grp, curves in tool_transforms.items():
            summary = ", ".join(f"{t}:{c[-1]:+.0f}@72" for t, c in curves.items())
            print(f"  {grp:<7} {summary}")
        if not dry_run and tool_weights:
            # Store alongside weights so it loads with the same file/loader.
            tool_weights["tool_transforms"] = tool_transforms
            tw_path = league_dir / "config" / "tool_weights.json"
            with open(tw_path, "w") as f:
                json.dump(tool_weights, f, indent=2)
            print(f"  Merged tool_transforms into {tw_path}")
    else:
        print("  Insufficient data — composite uses the global tool transform")
    print()

    # Development curves (gap closure, age runway, expected gaps)
    print("=== Development Curves ===")
    dev_curves = _calibrate_development_curves(conn)
    if dev_curves:
        for label in ("hitter", "pitcher"):
            n_data = dev_curves.get(f"calibration_n_{label}", {})
            total_n = sum(n_data.values())
            closure = dev_curves[f"gap_closure_{label}"]
            eg = dev_curves[f"expected_gap_{label}"]
            ages = sorted(closure.keys())
            cl_str = " ".join(f"{a}:{closure[a]:.2f}" for a in ages if a in (17, 20, 22, 24))
            eg_str = " ".join(f"{a}:{eg[a]}" for a in ages if a in (17, 20, 22, 24))
            print(f"  {label:<7} N={total_n:<6} closure=[{cl_str}]  gaps=[{eg_str}]")
    else:
        print("  Insufficient data — using hardcoded defaults")
    print()

    # Years-to-MLB by level
    print("=== Years to MLB ===")
    years_to_mlb = _calibrate_years_to_mlb(conn)
    if years_to_mlb:
        for lvl in ["AAA", "AA", "A", "Rookie", "Intl", "DSL"]:
            yrs = years_to_mlb.get(lvl)
            if yrs is not None:
                print(f"  {lvl:<8} {yrs:.1f} yrs")
    else:
        print("  Insufficient data — using hardcoded defaults")
    print()

    # Step 1: OVR_TO_WAR
    print("=== OVR_TO_WAR Regression ===")
    regressions, bucket_data = _calibrate_ovr_to_war(conn, game_year, role_map)
    ovr_table = _build_ovr_to_war_table(regressions)

    for bucket in list(HITTER_BUCKETS) + list(PITCHER_BUCKETS):
        reg = regressions.get(bucket)
        if reg:
            n_str = reg[3] if isinstance(reg[3], str) else reg[3]
            print(f"  {bucket:<4} N={n_str:<5} slope={reg[0]:.4f} R²={reg[2]:.3f}  "
                  f"WAR@50={ovr_table[bucket][50]:.2f}  @60={ovr_table[bucket][60]:.2f}  "
                  f"@70={ovr_table[bucket][70]:.2f}")
        else:
            print(f"  {bucket:<4} (using defaults — insufficient data)")

    # Step 2: FV_TO_PEAK_WAR
    print("\n=== FV_TO_PEAK_WAR (derived) ===")
    hitter_fv, hitter_fv_tables, sp_fv, rp_fv = _derive_fv_to_peak_war(ovr_table)
    print(f"  {'FV':<4} {'HitAvg':>7} {'COF':>5} {'SS':>5} {'C':>5} {'CF':>5} {'SP':>7} {'RP':>7}")
    for fv in sorted(hitter_fv.keys(), reverse=True):
        cof = hitter_fv_tables.get("COF", {}).get(fv, "?")
        ss  = hitter_fv_tables.get("SS", {}).get(fv, "?")
        c   = hitter_fv_tables.get("C", {}).get(fv, "?")
        cf  = hitter_fv_tables.get("CF", {}).get(fv, "?")
        cof_s = f"{cof:>5.1f}" if isinstance(cof, float) else f"{cof:>5}"
        ss_s  = f"{ss:>5.1f}" if isinstance(ss, float) else f"{ss:>5}"
        c_s   = f"{c:>5.1f}" if isinstance(c, float) else f"{c:>5}"
        cf_s  = f"{cf:>5.1f}" if isinstance(cf, float) else f"{cf:>5}"
        print(f"  {fv:<4} {hitter_fv[fv]:>7.1f} {cof_s} {ss_s} {c_s} {cf_s} {sp_fv[fv]:>7.1f} {rp_fv[fv]:>7.1f}")

    # Step 3: ARB_PCT
    print("\n=== ARB_PCT ===")
    arb_pct = _calibrate_arb_pct(conn, game_year, dpw)
    for yr in (1, 2, 3):
        old = ARB_PCT[yr]
        print(f"  Arb {yr}: {arb_pct[yr]:.0%} (was {old:.0%})")

    # Step 3b: Perpetual arb salary model (only for perpetual arb leagues)
    arb_salary_model = None
    if _cfg.perpetual_arb:
        print("\n=== ARB_SALARY_MODEL (perpetual arb) ===")
        arb_salary_model = _calibrate_arb_salary_model(conn, game_year, dpw)
        if arb_salary_model:
            print(f"  k={arb_salary_model['k']:.0f}, exp={arb_salary_model['exp']:.3f}, "
                  f"discount={arb_salary_model['discount']:.1f}, "
                  f"ceiling={arb_salary_model['ceiling_pct']:.0%}")
            print(f"  N={arb_salary_model['calibration_n']}, R²={arb_salary_model['calibration_r2']:.4f}")
        else:
            print("  Insufficient data — using defaults")

    # Step 4: Scarcity
    print("\n=== SCARCITY_MULT ===")
    scarcity = _calibrate_scarcity(conn, game_date)
    if scarcity:
        for pot in sorted(scarcity.keys()):
            old = SCARCITY_MULT.get(pot, "—")
            print(f"  Pot {pot}: {scarcity[pot]:.2f} (was {old})")
    else:
        print("  Using existing curve (no update)")
        scarcity = {str(k): v for k, v in SCARCITY_MULT.items()}

    # Step: Positional rating estimation models (before conn closes)
    print("\n=== Positional Rating Models ===")
    pos_models = _calibrate_positional_models(conn)
    _pos_adj_derived = _derive_positional_adjustments(conn)
    if pos_models:
        for pos_col, model in pos_models.items():
            print(f"  {pos_col:<14} R²={model['r2']:.3f}  MAE={model['mae']:.1f}  N={model['n']}")
    else:
        print("  Insufficient data — skipped")

    conn.close()

    # Step 5: PAP scale (2× stdev of surplus_yr1)
    pap_scale = 25_000_000  # fallback
    conn2 = _get_connection(league_dir)
    yr1_rows = conn2.execute(
        "SELECT surplus_yr1 FROM player_surplus WHERE surplus_yr1 IS NOT NULL AND eval_date=?",
        (game_date,)).fetchall()
    conn2.close()
    if len(yr1_rows) >= 30:
        import statistics
        pap_scale = round(2 * statistics.stdev(r[0] for r in yr1_rows))
    print(f"\n=== PAP_SCALE ===")
    print(f"  N={len(yr1_rows)}  scale=${pap_scale/1e6:.1f}M")

    # Step: COMPOSITE_TO_WAR regression (skipped on first run)
    print("\n=== COMPOSITE_TO_WAR Regression ===")
    conn3 = _get_connection(league_dir)
    comp_regressions, comp_bucket_data = _calibrate_composite_to_war(conn3, game_year, role_map)
    conn3.close()

    composite_ovr_table = None
    comp_hitter_fv = None
    comp_hitter_fv_tables = None
    comp_sp_fv = None
    comp_rp_fv = None

    if comp_regressions is not None:
        composite_ovr_table = _build_ovr_to_war_table(comp_regressions)
        for bucket in list(HITTER_BUCKETS) + list(PITCHER_BUCKETS):
            reg = comp_regressions.get(bucket)
            if reg:
                n_str = reg[3] if isinstance(reg[3], str) else reg[3]
                print(f"  {bucket:<4} N={n_str:<5} slope={reg[0]:.4f} R²={reg[2]:.3f}  "
                      f"WAR@50={composite_ovr_table[bucket][50]:.2f}  @60={composite_ovr_table[bucket][60]:.2f}  "
                      f"@70={composite_ovr_table[bucket][70]:.2f}")
            else:
                print(f"  {bucket:<4} (using OVR_TO_WAR fallback)")

        # Derive FV_TO_PEAK_WAR_COMPOSITE tables
        comp_hitter_fv, comp_hitter_fv_tables, comp_sp_fv, comp_rp_fv = _derive_fv_to_peak_war(composite_ovr_table)
    else:
        print("  Skipped — composite_score data insufficient (first run)")

    # Step 6: Carrying tool calibration
    print("\n=== CARRYING_TOOL_CONFIG ===")
    conn4 = _get_connection(league_dir)
    ct_config = _calibrate_carrying_tools(conn4, game_year, role_map)
    conn4.close()

    if ct_config is not None:
        positions = ct_config["positions"]
        for bucket in HITTER_BUCKETS:
            pos_data = positions.get(bucket)
            if pos_data:
                tools_info = []
                for tool, tool_data in pos_data["carrying_tools"].items():
                    cal = tool_data.get("_calibration", {})
                    n_q = cal.get("n_qualified", "?")
                    factor = tool_data["war_premium_factor"]
                    scarcity_pct = cal.get("scarcity_pct", 0)
                    tools_info.append(f"{tool}(f={factor:.2f}, N={n_q}, sc={scarcity_pct:.1%})")
                print(f"  {bucket:<4} {', '.join(tools_info)}")
            else:
                print(f"  {bucket:<4} (no qualifying tools)")

        if not dry_run:
            ct_path = league_dir / "config" / "carrying_tool_config.json"
            with open(ct_path, "w") as f:
                json.dump(ct_config, f, indent=2)
            print(f"  Wrote {ct_path}")
    else:
        print("  No carrying tool data available — using defaults")

    # Build output
    # OVR_TO_WAR stored as position-specific dicts for flexibility
    weights = {
        "calibration_date": game_date,
        "calibration_years": f"{game_year - CALIBRATION_YEARS}-{game_year - 1}",
        "OVR_TO_WAR": {bucket: {str(k): v for k, v in tbl.items()}
                       for bucket, tbl in ovr_table.items()},
        "FV_TO_PEAK_WAR": {str(k): v for k, v in hitter_fv.items()},
        "FV_TO_PEAK_WAR_BY_POS": {bucket: {str(k): v for k, v in tbl.items()}
                                   for bucket, tbl in hitter_fv_tables.items()},
        "FV_TO_PEAK_WAR_SP": {str(k): v for k, v in sp_fv.items()},
        "FV_TO_PEAK_WAR_RP": {str(k): v for k, v in rp_fv.items()},
        "ARB_PCT": {str(k): v for k, v in arb_pct.items()},
        "SCARCITY_MULT": {str(k): v for k, v in
                          (scarcity if scarcity else SCARCITY_MULT).items()},
        "PAP_SCALE": pap_scale,
    }

    # Add perpetual arb salary model when calibrated
    if arb_salary_model:
        weights["ARB_SALARY_MODEL"] = arb_salary_model

    # Add development curves when available
    if dev_curves:
        for key in ("gap_closure_hitter", "gap_closure_pitcher",
                     "age_runway_hitter", "age_runway_pitcher",
                     "expected_gap_hitter", "expected_gap_pitcher"):
            weights[key] = {str(k): v for k, v in dev_curves[key].items()}

    # Add years-to-MLB when available
    if years_to_mlb:
        weights["YEARS_TO_MLB"] = years_to_mlb

    # Add COMPOSITE_TO_WAR tables when available
    if composite_ovr_table is not None:
        weights["COMPOSITE_TO_WAR"] = {
            bucket: {str(k): v for k, v in tbl.items()}
            for bucket, tbl in composite_ovr_table.items()
        }
    if comp_hitter_fv is not None:
        weights["FV_TO_PEAK_WAR_COMPOSITE"] = {str(k): v for k, v in comp_hitter_fv.items()}
    if comp_hitter_fv_tables is not None:
        weights["FV_TO_PEAK_WAR_COMPOSITE_BY_POS"] = {
            bucket: {str(k): v for k, v in tbl.items()}
            for bucket, tbl in comp_hitter_fv_tables.items()
        }
    if comp_sp_fv is not None:
        weights["FV_TO_PEAK_WAR_COMPOSITE_SP"] = {str(k): v for k, v in comp_sp_fv.items()}
    if comp_rp_fv is not None:
        weights["FV_TO_PEAK_WAR_COMPOSITE_RP"] = {str(k): v for k, v in comp_rp_fv.items()}

    # Per-league positional WAR adjustments (observed, shrunk to the MLB defaults)
    # NOTE (2026-10-17): the derived per-league positional adjustments are NOT
    # written any more. The catcher over-credit they compensated for was really
    # the runs->composite map centring each position on its own total-run mean;
    # upstream v1.19.0 fixed that at the root (global offensive center), and the
    # standard defaults are correct under it. Applying both would double-correct
    # (undervalue catchers). The derivation helper is kept as a diagnostic.
    if _pos_adj_derived:
        print(f"  Positional WAR adjustments (diagnostic only, not applied): {_pos_adj_derived}")

    # Store positional models (calibrated above before conn.close())
    if pos_models:
        weights["POSITIONAL_MODELS"] = pos_models

    # Carry over hand-set per-league MODEL_PARAMS (PEAK_AGE_HITTER/PITCHER,
    # FV_CEILING_ANCHORED, ...). This function rebuilds `weights` from scratch,
    # so without this every calibration run silently wiped them (the per-league
    # peak ages reverted to the 27/28 defaults after the next calibration).
    _existing_path = league_dir / "config" / "model_weights.json"
    if _existing_path.exists():
        try:
            _prev = json.loads(_existing_path.read_text()).get("MODEL_PARAMS")
            if isinstance(_prev, dict) and _prev:
                weights.setdefault("MODEL_PARAMS", {}).update(_prev)
        except (json.JSONDecodeError, OSError):
            pass

    if dry_run:
        print("\n=== DRY RUN — would write: ===")
        print(json.dumps(weights, indent=2))
    else:
        out_path = league_dir / "config" / "model_weights.json"
        with open(out_path, "w") as f:
            json.dump(weights, f, indent=2)
        print(f"\nWrote {out_path}")

    return weights


def main():
    from statsplusplus.utils.logging import setup_logging
    from statsplusplus.runtime import data_root
    setup_logging(data_root() / "logs")
    dry_run = "--dry-run" in sys.argv
    calibrate(dry_run=dry_run)


if __name__ == "__main__":
    main()
