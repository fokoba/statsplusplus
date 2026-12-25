"""custom_upload.py — Evaluate an uploaded OOTP "All Columns" roster export
in complete isolation from this league's database.

Every scoring function this module calls (compute_composite_hitter/pitcher,
compute_ceiling, compute_true_ceiling, calc_fv) is pure — no DB access, no
league_context, no side effects — so a CSV row can be scored exactly the
same way this app scores its own players, without touching StatsPlus data
at all. There is deliberately no MLB stat-performance blending here: the
uploaded sheet has no game logs to blend from, so every player is scored
100% off scouting tools (Ovr = tool_only composite).

Column mapping was reverse-engineered and validated against a real export
of this league's own Philadelphia Athletics roster, cross-checked against
known values already in this league's database (e.g. Melvin Valdes's
Stuff/Movement/Control matched exactly: STU=50, MOV=55, CON=55).
"""

import csv
import io
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from statsplusplus.evaluation.composite import (
    compute_composite_hitter, compute_composite_pitcher,
    compute_specialist_score, specialist_label, compute_batting_composite,
)
from statsplusplus.evaluation.ceiling import compute_ceiling, compute_true_ceiling
from statsplusplus.data.evaluation_engine import DEFAULT_TOOL_WEIGHTS, load_tool_weights
from statsplusplus.evaluation.fv import calc_fv_from_dict as calc_fv
from statsplusplus.evaluation.constants import DEFENSIVE_WEIGHTS
from statsplusplus.utils.positions import LEVEL_NORM_AGE, PITCH_FIELDS, display_pos
from statsplusplus.utils.names import display_player_name
from statsplusplus.data.db import get_conn
from statsplusplus.evaluation.park_fit import (
    load_park_factors, compute_batter_park_fit, compute_pitcher_park_fit_from_tools,
)
from prospect_value import prospect_surplus_with_option, peak_year_surplus, prospect_surplus_horizons

# Same exclusion set as web/team_queries.py's get_free_agent_candidates —
# NPB-drafted players aren't actually signable even when marked a free agent.
_NIPPON_TEAM_IDS = tuple(range(288, 302)) + tuple(range(320, 334))


# ---------------------------------------------------------------------------
# CSV column -> pitch-field name (validated against Melvin Valdes's known
# arsenal: Chg/Crv/Sld/Snk/Splt/Kncrv, matching his exported "GB'er" profile)
# ---------------------------------------------------------------------------
_PITCH_COL_MAP = {
    "FB": "Fst", "CH": "Chg", "CB": "Crv", "SL": "Sld", "SI": "Snk",
    "SP": "Splt", "CT": "Cutt", "FO": "Frk", "CC": "CirChg",
    "SC": "Scr", "KC": "Kncrv", "KN": "Knbl",
}

_LEVEL_KEY_BY_ABBR = {
    "MLB": "mlb", "AAA": "aaa", "AA": "aa", "A": "a",
    "A-Short": "a-short", "ROOK": "a-short", "USL": "usl", "DSL": "dsl",
    "DRAFT": "draft", "HS": "draft", "COL": "draft", "COLLEGE": "draft",
}

# OOTP's "Type" column — personality archetype (distinct from the
# WE/INT/Lead/Loy/Greed trait ratings). Verified against a real export
# (1,164 rows): Normal, Sparkplug, Unmotivated, Humble, Selfish,
# Outspoken, Captain, Prankster, Disruptive, Fan Fav. Positive/negative
# split is this app's own judgment call (not an OOTP-provided flag) —
# flag if any of these read wrong.
from statsplusplus.evaluation.personality import (
    POSITIVE_TYPES as _PERSONALITY_TYPE_POSITIVE,
    NEGATIVE_TYPES as _PERSONALITY_TYPE_NEGATIVE,
    infer_personality_type as _infer_personality_type,
    personality_type_info as _personality_type_info,
    trait_notes as _trait_notes,
    trait_grade as _trait_grade,
)


def _personality_type_class(ptype, wrk_ethic=None, lead=None, loy=None, greed=None, intel=None, adaptability=None):
    return _personality_type_info(ptype,wrk_ethic,lead,loy,greed,intel,adaptability)['class']


def _dedupe_header(header: list[str]) -> list[str]:
    """OOTP's export repeats several column names (TM, ORG, LG, Lev, B, T,
    INJ, DEM, Name) — suffix duplicates so nothing gets silently overwritten
    when zipped into a dict."""
    seen: dict[str, int] = {}
    out = []
    for h in header:
        if h in seen:
            seen[h] += 1
            out.append(f"{h}__{seen[h]}")
        else:
            seen[h] = 0
            out.append(h)
    return out


def _dup(d, base):
    """Look up the *second* occurrence of a column name that's duplicated in
    OOTP's export.

    Different OOTP export presets disambiguate duplicate column names
    differently: some exports (e.g. "Organization > Minor Leagues") repeat
    the header verbatim, so _dedupe_header() suffixes the second occurrence
    "__1" (double underscore); others (e.g. "All Free Agents") already come
    with OOTP's own "_1" (single underscore) suffix baked in, so
    _dedupe_header() never touches it — the raw header already has both
    "CON" and "CON_1" as distinct strings. Code that only checked "__1"
    silently read None for every "_1"-style export (confirmed against a
    real "All Free Agents" export: pitcher control, org, and level all came
    back empty, which is exactly what happened for Devin Freshwater — his
    weak control tool got silently dropped from the composite instead of
    dragging it down, inflating his score).
    """
    return d.get(f"{base}_1") if d.get(f"{base}_1") is not None else d.get(f"{base}__1")


def _num(v):
    """'-' and '' mean "not applicable" in this export; everything else
    is an int rating on the league's normalized scale."""
    if v is None:
        return None
    v = v.strip()
    if v in ("", "-"):
        return None
    try:
        return int(v)
    except ValueError:
        try:
            return int(float(v))
        except ValueError:
            return None


def _num_scaled(v, scale):
    """Parse a raw tool rating and normalize it to the 20-80 canonical scale
    compute_composite_hitter/pitcher and compute_ceiling/compute_true_ceiling
    expect.

    _num() alone just parses the string — it never converts scale. Every
    tool-extraction function below used to feed raw values straight through,
    silently treating a 1-100-scale league's ratings as if they were already
    20-80 (e.g. this league's Stuff/Movement/Control/Stamina columns go to
    100, confirmed against a real export, while Ovr/Pot cap at 80 — OOTP
    exports these on genuinely different scales even within the same
    league). Matches the normalization evaluation_engine.py already applies
    to the same ratings via statsplusplus.config.ratings.norm_continuous().
    """
    raw = _num(v)
    if raw is None:
        return None
    from statsplusplus.config.ratings import norm_continuous
    return norm_continuous(raw, scale)


def parse_rows(file_bytes: bytes) -> list[dict]:
    """Parse the raw CSV bytes into deduped-header dict rows."""
    text = file_bytes.decode("utf-8-sig")
    reader = csv.reader(io.StringIO(text))
    header = _dedupe_header(next(reader))
    return [dict(zip(header, row)) for row in reader if any(row)]


# ---------------------------------------------------------------------------
# Per-row extraction
# ---------------------------------------------------------------------------

def _hitter_tools(d, scale):
    return {
        "contact": _num_scaled(d.get("CON"), scale), "gap": _num_scaled(d.get("GAP"), scale),
        "power": _num_scaled(d.get("POW"), scale), "eye": _num_scaled(d.get("EYE"), scale),
        "speed": _num_scaled(d.get("SPE"), scale), "steal": _num_scaled(d.get("STE"), scale),
        "stl_rt": _num_scaled(d.get("SR"), scale),
    }


# web/player_queries.py's "Platoon candidate" insight uses 15 — that's a
# definitive badge, calibrated conservative on purpose. This is a discovery
# filter (actively hunting for candidates), so a lower bar serves better;
# the actual gap size is still shown so you can judge quality yourself.
_PLATOON_GAP_THRESHOLD = 10


def _platoon_split(d, is_pitcher):
    """(max_gap, strong_side) for whichever tool has the biggest L/R split.

    strong_side is "vs RHB"/"vs LHB" for pitchers (which batter hand they
    fare better against) or "vs RHP"/"vs LHP" for hitters (which pitcher
    hand they fare better against). Returns (gap, None) if no split data or
    the gap doesn't meet the threshold.
    """
    if is_pitcher:
        pairs = [("STU vL", "STU vR")]
        strong_labels = ("vs LHB", "vs RHB")
    else:
        pairs = [("CON vL", "CON vR"), ("POW vL", "POW vR"),
                 ("GAP vL", "GAP vR"), ("EYE vL", "EYE vR")]
        strong_labels = ("vs LHP", "vs RHP")

    max_gap, strong_side = 0, None
    for l_col, r_col in pairs:
        lv, rv = _num(d.get(l_col)), _num(d.get(r_col))
        if lv is None or rv is None:
            continue
        gap = abs(lv - rv)
        if gap > max_gap:
            max_gap = gap
            # Higher "vL" rating -> stronger facing that side (matches
            # player_queries.py's convention, generalized to both labels).
            strong_side = strong_labels[0] if lv > rv else strong_labels[1]
    if max_gap < _PLATOON_GAP_THRESHOLD:
        return max_gap, None
    return max_gap, strong_side


def _hitter_potential_tools(d, scale):
    return {
        "contact": _num_scaled(d.get("CON P"), scale), "gap": _num_scaled(d.get("GAP P"), scale),
        "power": _num_scaled(d.get("POW P"), scale), "eye": _num_scaled(d.get("EYE P"), scale),
        # No separate potential column for these — same as current, matching
        # _extract_potential_hitter_tools() in evaluation_engine.py.
        "speed": _num_scaled(d.get("SPE"), scale), "steal": _num_scaled(d.get("STE"), scale),
        "stl_rt": _num_scaled(d.get("SR"), scale),
    }


def _defense_for_bucket(d, bucket, scale):
    """Raw defensive component ratings + weights for this bucket.

    COF (corner outfield) takes the max of LF/RF weighted values, matching
    defensive_score()'s existing COF handling in player_utils.py.
    """
    if bucket == "C":
        defense = {"CFrm": _num_scaled(d.get("C FRM"), scale), "CBlk": _num_scaled(d.get("C ABI"), scale),
                   "CArm": _num_scaled(d.get("C ARM"), scale)}
        return defense, DEFENSIVE_WEIGHTS["C"]
    if bucket in ("SS", "2B", "3B"):
        defense = {"IFR": _num_scaled(d.get("IF RNG"), scale), "IFE": _num_scaled(d.get("IF ERR"), scale),
                   "IFA": _num_scaled(d.get("IF ARM"), scale), "TDP": _num_scaled(d.get("TDP"), scale)}
        return defense, DEFENSIVE_WEIGHTS[bucket]
    if bucket == "CF":
        defense = {"OFR": _num_scaled(d.get("OF RNG"), scale), "OFE": _num_scaled(d.get("OF ERR"), scale),
                   "OFA": _num_scaled(d.get("OF ARM"), scale)}
        return defense, DEFENSIVE_WEIGHTS["CF"]
    if bucket == "COF":
        defense = {"OFR": _num_scaled(d.get("OF RNG"), scale), "OFE": _num_scaled(d.get("OF ERR"), scale),
                   "OFA": _num_scaled(d.get("OF ARM"), scale)}
        # Pick whichever corner's weight profile grades higher — same
        # max(lf, rf) approach as defensive_score() for COF.
        def _score(weights):
            return sum((defense.get(k) or 0) * w for k, w in weights.items())
        lf_w, rf_w = DEFENSIVE_WEIGHTS["COF_LF"], DEFENSIVE_WEIGHTS["COF_RF"]
        return defense, (lf_w if _score(lf_w) >= _score(rf_w) else rf_w)
    return {}, {}


def _extended_pitcher_tool(v, scale):
    """hra/pbabip are real calibrated-weight tool grades in some leagues
    (e.g. ppl: 0.07-0.15 weight, not the near-zero default) but blank/0 in
    others — normalizing a blank input would land exactly on the 20-80
    floor and get treated as a genuine (terrible) rating instead of "no
    data". Matches evaluation_engine.py's own `if val and val > 20` guard.
    """
    val = _num_scaled(v, scale)
    return val if val and val > 20 else None


def _pitcher_tools(d, scale):
    return {
        "stuff": _num_scaled(d.get("STU"), scale), "movement": _num_scaled(d.get("MOV"), scale),
        "control": _num_scaled(_dup(d, "CON"), scale),
        "hra": _extended_pitcher_tool(d.get("HRR"), scale),
        "pbabip": _extended_pitcher_tool(d.get("PBABIP"), scale),
        "stuff_l": _num_scaled(d.get("STU vL"), scale), "stuff_r": _num_scaled(d.get("STU vR"), scale),
    }


def _pitcher_potential_tools(d, scale):
    return {
        "stuff": _num_scaled(d.get("STU P"), scale), "movement": _num_scaled(d.get("MOV P"), scale),
        "control": _num_scaled(_dup(d, "CON P"), scale),
        "hra": _extended_pitcher_tool(d.get("HRR P"), scale),
        "pbabip": _extended_pitcher_tool(d.get("PBABIP P"), scale),
    }


def _arsenal(d, scale):
    out = {}
    for col, field in _PITCH_COL_MAP.items():
        v = _num_scaled(d.get(col), scale)
        if v is not None:
            out[field] = v
    return out


def _bucket_for_assign(d, is_pitcher, role_str, stamina):
    """Build the dict assign_bucket() expects and call it."""
    p = {
        "Pos": d.get("POS") if is_pitcher else str(_pos_code(d.get("POS"))),
        "_role": role_str,
        "Stm": stamina,
        "PotC": _num(d.get("C Pot")), "PotSS": _num(d.get("SS Pot")),
        "Pot2B": _num(d.get("2B Pot")), "Pot3B": _num(d.get("3B Pot")),
        "PotCF": _num(d.get("CF Pot")), "PotLF": _num(d.get("LF Pot")),
        "PotRF": _num(d.get("RF Pot")), "Pot1B": _num(d.get("1B Pot")),
        "PotKnbl": _num(d.get("KNP")), "PotKncrv": _num(d.get("KCP")),
    }
    for f in PITCH_FIELDS:
        col = {v: k for k, v in _PITCH_COL_MAP.items()}.get(f)
        p[f"Pot{f}"] = _num(d.get(f"{col}P")) if col else None
    from statsplusplus.utils.positions import assign_bucket
    if is_pitcher:
        p["_role"] = {"SP": "starter", "RP": "reliever", "CL": "closer"}.get(role_str, "reliever")
        p["Pos"] = "P"
    return assign_bucket(p)


_POS_NAME_TO_CODE = {"P": 1, "C": 2, "1B": 3, "2B": 4, "3B": 5, "SS": 6,
                     "LF": 7, "CF": 8, "RF": 9, "DH": 10}


def _pos_code(pos_name):
    return _POS_NAME_TO_CODE.get((pos_name or "").strip(), 0)


# Different OOTP export presets spell scouting accuracy differently — the
# "All Free Agents" export uses abbreviated forms ("V.High", "Avg") while
# others spell it out ("Very High", "Average"). Confirmed against a real
# export: Baden Warby's SctAcc was "V.High", which this map previously
# didn't recognize at all, silently falling back to the "A" (Average)
# default for every V.High/Avg/V.Low player regardless of their real
# scouting accuracy.
_ACC_MAP = {
    "Very High": "VH", "V.High": "VH", "VeryHigh": "VH",
    "High": "H",
    "Average": "A", "Avg": "A",
    "Low": "L",
    "Very Low": "L", "V.Low": "L", "VeryLow": "L",
}

# Priority order for "best position" display: (label, CSV potential column(s),
# minimum grade to qualify). Checked in order; first match wins, so a
# 62-potential SS displays as SS even if he'd also clear the CF or 1B bar.
_BEST_POSITION_PRIORITY = [
    ("SS", ("SS Pot",), 60),
    ("CF", ("CF Pot",), 60),
    ("C", ("C Pot",), 55),
    ("2B", ("2B Pot",), 55),
    ("3B", ("3B Pot",), 55),
    ("LF/RF", ("LF Pot", "RF Pot"), 55),
    ("1B", ("1B Pot",), 55),
]


def _best_position(d):
    """Highest-priority position a hitter's potential clears the bar for.

    Returns (label, grade) for the first (highest-priority) position whose
    potential rating meets its threshold, or (None, None) if none qualify.
    """
    for label, cols, threshold in _BEST_POSITION_PRIORITY:
        grade = max((_num(d.get(c)) or 0) for c in cols)
        if grade >= threshold:
            return label, grade
    return None, None


def _current_contract(d):
    """Current MLB contract display string + raw annual salary for sorting.

    Returns ("MiLC", None) when SLR is blank/"-" (amateurs, minor leaguers,
    anyone without a signed MLB deal). Otherwise formats using SLR (annual
    salary) and YL (years remaining): a plain integer YL > 1 means a real
    negotiated multi-year deal ("6yr $9.5M/yr"); YL of "1 (auto.)" or
    "1 (arbitr.)" is standard one-year team control, not a multi-year deal,
    so it's shown as a bare per-year figure instead.
    """
    slr_raw = (d.get("SLR") or "").strip()
    if not slr_raw or slr_raw == "-":
        return "MiLC", None
    salary = _num(slr_raw.replace("$", "").replace(" ", ""))
    if not salary:
        return "MiLC", None
    sal_display = f"${salary/1e6:.1f}M" if salary >= 1e6 else f"${salary/1e3:.0f}K"
    yl_raw = (d.get("YL") or "").strip()
    yl_num = _num(yl_raw.split()[0]) if yl_raw else None
    if yl_num and yl_num > 1:
        return f"{yl_num}yr {sal_display}/yr", salary
    return f"{sal_display}/yr", salary


def _hitter_side_tools(d, scale, tools, side):
    """Swap in the vL/vR split rating for whichever tools have one (contact,
    power, gap, eye — speed/steal don't vary by pitcher handedness), falling
    back to the unsplit value when this export doesn't carry that column."""
    suffix = " vL" if side == "L" else " vR"
    out = dict(tools)
    for key, col in (("contact", "CON"), ("power", "POW"), ("gap", "GAP"), ("eye", "EYE")):
        v = _num_scaled(d.get(f"{col}{suffix}"), scale)
        if v is not None:
            out[key] = v
    return out


def _pitcher_side_tools(d, scale, tools, side):
    """Swap in the vL/vR split rating for stuff/movement/control, falling
    back to the unsplit value when this export doesn't carry that column.
    Control's split columns follow the same dual-convention duplicate-name
    issue as the base control column (see _dup())."""
    suffix = " vL" if side == "L" else " vR"
    out = dict(tools)
    v_stu = _num_scaled(d.get(f"STU{suffix}"), scale)
    if v_stu is not None:
        out["stuff"] = v_stu
    v_mov = _num_scaled(d.get(f"MOV{suffix}"), scale)
    if v_mov is not None:
        out["movement"] = v_mov
    v_con = _num_scaled(_dup(d, f"CON{suffix}"), scale)
    if v_con is not None:
        out["control"] = v_con
    return out


def _defensive_paths_from_export(d, scale, age, is_pitcher, bat_potential):
    """Use uploaded scouting only, with the draft board's discovery rules."""
    from statsplusplus.evaluation.defensive_paths import defensive_training_path

    def grade(column):
        return _num_scaled(d.get(column), scale)

    throws = (d.get("T") or "").strip()[:1].upper()
    paths = {}
    for position, range_col, error_col, arm_col, experience in (
        ("CF", "OF RNG", "OF ERR", "OF ARM", ("LF", "CF", "RF")),
        ("SS", "IF RNG", "IF ERR", "IF ARM", ("1B", "2B", "3B", "SS")),
    ):
        path = defensive_training_path(
            position, age=age, current=grade(position), potential=grade(position + " Pot"),
            range_rating=grade(range_col), error=grade(error_col), arm=grade(arm_col),
            dp=grade("TDP") if position == "SS" else None,
            has_experience=any((_num(d.get(col)) or 0) > 0 for col in experience),
            throws=throws, is_pitcher=is_pitcher, bat_potential=bat_potential,
        )
        if path is not None:
            paths[position] = path
    catcher = defensive_training_path(
        "C", age=age, current=grade("C"), potential=grade("C Pot"),
        blocking=grade("C ABI"), framing=grade("C FRM"), arm=grade("C ARM"),
        has_experience=(_num(d.get("C")) or 0) > 0, throws=throws,
        is_pitcher=is_pitcher, bat_potential=bat_potential,
    )
    if catcher is not None:
        paths["C"] = catcher
    return paths


def evaluate_row(d: dict, league_dir=None) -> dict | None:
    """Evaluate one CSV row. Returns None for rows with no usable ID/name."""
    pid = (d.get("ID") or "").strip()
    if not pid:
        return None
    name = f"{d.get('First Name', '')} {d.get('Last Name', '')}".strip() or d.get("Name", "")
    name = display_player_name(name)
    # ORG is always the parent MLB organization, even for a minor leaguer
    # rostered on a specific affiliate (TM/TM__1/TM__2 give the affiliate's
    # own name/city/abbreviation instead) — use ORG for team grouping so
    # minor leaguers bucket under their real MLB parent, not their affiliate.
    org_name = (d.get("ORG") or "").strip()
    org_abbr = (_dup(d, "ORG") or "").strip()
    # First "B" occurrence is the full word ("Right"/"Left"/"Switch") in
    # every export checked so far — sliced to a letter rather than reading
    # the abbreviated duplicate, so this doesn't depend on which
    # duplicate-column convention (see _dup()) this particular export uses.
    bats = (d.get("B") or "").strip()[:1].upper()
    age = _num(d.get("Age"))
    role_str = (d.get("RL") or "").strip().upper()
    is_pitcher = role_str in ("SP", "RP", "CL")
    # Resolve this league's actual ratings display scale — Stuff/Movement/
    # Control/Stamina and every other tool rating below need converting to
    # the 20-80 canonical scale compute_composite_*/compute_ceiling expect;
    # some leagues (e.g. emlb) export these on 1-100 even though Ovr/Pot
    # stay on 20-80, so this can't be hardcoded.
    scale = "1-100"
    tool_weights = DEFAULT_TOOL_WEIGHTS
    park = None
    game_year = None
    if league_dir is not None:
        try:
            from statsplusplus.config.league_config import LeagueConfig
            _lc = LeagueConfig(base_dir=league_dir)
            scale = _lc.ratings_scale
            game_year = _lc.year
        except Exception:
            pass
        try:
            tool_weights = load_tool_weights(league_dir)
        except Exception:
            pass
        try:
            park = load_park_factors(league_dir)
        except Exception:
            pass
    stamina = _num_scaled(d.get("STM"), scale) or 50
    acc = _ACC_MAP.get((d.get("SctAcc") or "").strip(), "A")
    wrk_ethic = _trait_grade(d.get("WE"))
    intel = _trait_grade(d.get("INT"))
    lead = _trait_grade(d.get("LEA"))
    loy = _trait_grade(d.get("LOY"))
    greed = _trait_grade(d.get("FIN"))
    adaptability = _trait_grade(d.get("AD"))
    personality_type = (d.get("Type") or "").strip()
    type_info = _personality_type_info(personality_type,wrk_ethic,lead,loy,greed,intel,adaptability)
    personality_class = type_info['class']
    personality_type = type_info['label']
    buffs, concerns = _trait_notes(wrk_ethic, intel, lead, loy, greed, adaptability)
    dev_good = "H" in (wrk_ethic, intel, adaptability)
    dev_bad = "L" in (wrk_ethic, intel, adaptability)
    level_abbr = (_dup(d, "Lev") or "MLB").strip().upper()
    level_key = _LEVEL_KEY_BY_ABBR.get(level_abbr, "mlb")
    valuation_level = level_abbr
    from statsplusplus.data.player_stage import awaiting_draft_assignment, first_season_draft_signing
    _flag = lambda key: {"yes": True, "no": False}.get((d.get(key) or "").strip().lower())
    _draft_context = dict(
        level=level_abbr, draft_year=_num(d.get("Draft")), season_year=game_year,
        active=_flag("ACT"),
        major_contract=False if (d.get("SLR") or "").strip() == "-" else None,
        service_years=_num(d.get("MLY")), service_days=_num(d.get("MLD")))
    if (awaiting_draft_assignment(**_draft_context, dfa=_flag("DFA"))
            or first_season_draft_signing(**_draft_context)):
        valuation_level, level_key = "Draft", "draft"

    bucket = _bucket_for_assign(d, is_pitcher, role_str, stamina)

    _tool_transforms = tool_weights.get("tool_transforms", {}) or {}
    from statsplusplus.evaluation.run_environment import load_rating_context
    _rating_context = load_rating_context(league_dir, tool_weights) if league_dir is not None else None
    _ppl_context = bool(_rating_context and _rating_context.enabled)
    _hitter_context = (_rating_context.hitter_kwargs(bucket, age=age,
                       level=1 if level_key == 'mlb' else level_key) if _rating_context else {})

    if is_pitcher:
        role = "RP" if role_str in ("RP", "CL") else "SP"
        weights = tool_weights.get("pitcher", DEFAULT_TOOL_WEIGHTS["pitcher"])[role]
        _transforms = _tool_transforms.get(role)
        tools = _pitcher_tools(d, scale)
        pot_tools = _pitcher_potential_tools(d, scale)
        arsenal = _arsenal(d, scale)
        composite = compute_composite_pitcher(tools, weights, arsenal, stamina, role, _transforms)
        ceiling = compute_ceiling(
            pot_tools, weights, composite, accuracy=acc, work_ethic=wrk_ethic,
            is_pitcher=True, arsenal=arsenal, stamina=stamina, role=role, age=age or 25,
            ratings_scale=scale,
            **({'transforms':_transforms} if _ppl_context else {}),
        )
        true_ceiling = compute_true_ceiling(
            pot_tools, weights, composite, accuracy=acc, work_ethic=wrk_ethic,
            is_pitcher=True, arsenal=arsenal, stamina=stamina, role=role,
            **({'transforms':_transforms} if _ppl_context else {}),
        )
        offensive_ceiling = None
        stf_l, stf_r = tools.get("stuff_l"), tools.get("stuff_r")
        composite_vs_l = compute_composite_pitcher(
            _pitcher_side_tools(d, scale, tools, "L"), weights, arsenal, stamina, role, _transforms)
        composite_vs_r = compute_composite_pitcher(
            _pitcher_side_tools(d, scale, tools, "R"), weights, arsenal, stamina, role, _transforms)
        # No game logs in an uploaded roster CSV — always the scouting-tool
        # proxy (Movement/Control) here, never real observed GB%/K%/BB%.
        park_fit = compute_pitcher_park_fit_from_tools(tools, park) if park else None
    else:
        hitter_weights = tool_weights.get("hitter", DEFAULT_TOOL_WEIGHTS["hitter"])
        weights = hitter_weights.get(bucket, hitter_weights.get("COF", {}))
        _transforms = _tool_transforms.get("hitter")
        tools = _hitter_tools(d, scale)
        pot_tools = _hitter_potential_tools(d, scale)
        defense, def_weights = _defense_for_bucket(d, bucket, scale)
        pot_defense = defense  # no granular defensive *potential* fields exist in this export either
        composite = compute_composite_hitter(tools, weights, defense, def_weights, _transforms, **_hitter_context)
        ceiling = compute_ceiling(
            pot_tools, weights, composite, accuracy=acc, work_ethic=wrk_ethic,
            defense=pot_defense, def_weights=def_weights, age=age or 25,
            ratings_scale=scale,
            **({'transforms':_transforms} if _ppl_context else {}), **_hitter_context,
        )
        true_ceiling = compute_true_ceiling(
            pot_tools, weights, composite, accuracy=acc, work_ethic=wrk_ethic,
            defense=pot_defense, def_weights=def_weights,
            **({'transforms':_transforms} if _ppl_context else {}), **_hitter_context,
        )
        offensive_ceiling = ceiling
        stf_l = stf_r = None
        composite_vs_l = compute_composite_hitter(
            _hitter_side_tools(d, scale, tools, "L"), weights, defense, def_weights, _transforms, **_hitter_context)
        composite_vs_r = compute_composite_hitter(
            _hitter_side_tools(d, scale, tools, "R"), weights, defense, def_weights, _transforms, **_hitter_context)
        park_fit = compute_batter_park_fit(tools, bats, weights, park) if park else None
        # Simple pure Contact/Gap/Power/Eye weighted averages — no defense,
        # speed, transforms, or recombination logic (see compute_batting_composite
        # docstring). Separate/simpler than composite_vs_l/composite_vs_r above.
        _side_l_tools = _hitter_side_tools(d, scale, tools, "L")
        _side_r_tools = _hitter_side_tools(d, scale, tools, "R")
        batting_composite_ovr = compute_batting_composite(
            tools.get("contact"), tools.get("gap"), tools.get("power"), tools.get("eye"), weights)
        batting_composite_pot = compute_batting_composite(
            pot_tools.get("contact"), pot_tools.get("gap"), pot_tools.get("power"), pot_tools.get("eye"), weights)
        batting_composite_vl = compute_batting_composite(
            _side_l_tools.get("contact"), _side_l_tools.get("gap"),
            _side_l_tools.get("power"), _side_l_tools.get("eye"), weights)
        batting_composite_vr = compute_batting_composite(
            _side_r_tools.get("contact"), _side_r_tools.get("gap"),
            _side_r_tools.get("power"), _side_r_tools.get("eye"), weights)
    if is_pitcher:
        batting_composite_ovr = batting_composite_pot = None
        batting_composite_vl = batting_composite_vr = None

    spec_score = compute_specialist_score(tools, is_pitcher)
    spec_label = specialist_label(spec_score)

    role = "RP" if role_str in ("RP", "CL") else ("SP" if is_pitcher else bucket)
    norm_age = LEVEL_NORM_AGE.get(level_key, 25)
    fv_input = {
        "Ovr": composite, "Pot": true_ceiling, "Age": age or norm_age,
        "_is_pitcher": is_pitcher, "_bucket": role, "_norm_age": norm_age,
        "Acc": acc, "WrkEthic": wrk_ethic, "Int": intel,
        "Stf_L": stf_l, "Stf_R": stf_r,
        "_offensive_ceiling": offensive_ceiling,
    }
    fv_grade, risk = calc_fv(fv_input, scale="20-80")

    try:
        surplus = prospect_surplus_with_option(
            fv_grade, age or norm_age, valuation_level, role,
            ovr=composite, pot=true_ceiling, offensive_ceiling=offensive_ceiling,
            league_dir=league_dir,
        )
    except Exception:
        surplus = None
    try:
        peak = peak_year_surplus(
            fv_grade, age or norm_age, valuation_level, role,
            ovr=composite, pot=true_ceiling, league_dir=league_dir,
        )
        peak_surplus, peak_age = peak["surplus"], peak["age"]
    except Exception:
        peak_surplus, peak_age = None, None
    current_year_surplus = next_year_surplus = three_year_surplus = None
    if game_year is not None:
        try:
            current_year_surplus, next_year_surplus, three_year_surplus = prospect_surplus_horizons(
                fv_grade, age or norm_age, valuation_level, role, game_year,
                ovr=composite, pot=true_ceiling, league_dir=league_dir,
            )
        except Exception:
            pass

    rule5_eligible = (d.get("R5") or "").strip().lower() == "yes"
    # Annual salary demand ("$9.0m" etc.) — verified against a real free
    # agent export: DEM is set for ~22% of free agents (the rest show "-",
    # seemingly players who haven't been actively shopped/negotiated with
    # yet, no clean correlation with scouting accuracy). No MLB/MiLB
    # contract-preference field exists anywhere in this export.
    _dem = (d.get("DEM") or "").strip()
    ask = _dem if _dem and _dem != "-" else None
    unsignable = _parse_bonus_ask(_dem)[1] == 'unsignable'
    # Current contract — verified against a real draft-pool export (1,164
    # rows): SLR is the current annual salary ("$9 500 000"), "-" for the
    # ~99% of players (amateurs/minor leaguers) with no MLB deal. YL is
    # years remaining — a plain integer for a real multi-year contract, or
    # "1 (auto.)"/"1 (arbitr.)" for standard one-year team-control years
    # (not a negotiated multi-year deal, so not called out as one below).
    contract, contract_salary = _current_contract(d)
    if_rng = _num(d.get("IF RNG"))
    of_rng = _num(d.get("OF RNG"))
    best_position, best_position_grade = (None, None) if is_pitcher else _best_position(d)

    # Verified against a real "All Free Agents" export (1,926 rows, zero
    # exceptions): a free agent's "TM" field holds their *former* team name
    # (e.g. "Cleveland Indians"), not literal "Free Agent" text — ORG="-"
    # combined with RET="No" is the actual signal (ORG="-" alone also
    # matches retired legacy players, hence the RET check).
    # "on waivers" is still an unverified guess (no real waiver-wire export
    # seen yet): inferred from the Claim/WAIV/DFA columns being populated
    # (non "-") rather than blank.
    is_free_agent = org_name == "-" and (d.get("RET") or "").strip().lower() == "no"
    on_waivers = any((d.get(c) or "-").strip() != "-" for c in ("Claim", "WAIV", "DFA"))
    platoon_gap, platoon_strong_side = _platoon_split(d, is_pitcher)

    defensive_paths = {}
    path_tags = []
    if league_dir is not None and Path(league_dir).name.lower() == "ppl":
        from statsplusplus.evaluation.defensive_paths import early_training_candidate
        # Pitcher conversions still need their batting ceiling assessed.
        bat_potential = batting_composite_pot
        if is_pitcher:
            bat_weights = tool_weights.get("hitter", DEFAULT_TOOL_WEIGHTS["hitter"]).get("COF", {})
            bat_potential = compute_batting_composite(
                _num_scaled(d.get("CON P"), scale), _num_scaled(d.get("GAP P"), scale),
                _num_scaled(d.get("POW P"), scale), _num_scaled(d.get("EYE P"), scale),
                bat_weights,
            )
        defensive_paths = _defensive_paths_from_export(d, scale, age, is_pitcher, bat_potential)
        path_tags = [pos for pos in ("C", "SS", "CF")
                     if defensive_paths.get(pos, {}).get("primary")
                     and early_training_candidate(defensive_paths[pos])]

    # Draft View is a presentation adapter, not a second evaluation model.
    grade = lambda col: _num_scaled(d.get(col), scale)
    draft_tools = ({'stf': [tools.get('stuff'), pot_tools.get('stuff')],
                    'mov': [tools.get('movement'), pot_tools.get('movement')],
                    'ctrl': [tools.get('control'), pot_tools.get('control')],
                    'stm': stamina, 'vel': d.get('VELO'),
                    'pitches': {col: grade(col + 'P') for col in _PITCH_COL_MAP}}
                   if is_pitcher else
                   {key: [grade(cur), grade(cur + ' P')]
                    for key, cur in (('con', 'CON'), ('gap', 'GAP'), ('pow', 'POW'), ('eye', 'EYE'))})
    draft_tools['spd'] = grade('SPE')
    if is_pitcher:
        draft_tools['num_pitches'] = sum((v or 0) >= 30 for v in draft_tools['pitches'].values())
    outcome = None
    if age is not None:
        from prospect_value import career_outcome_probs
        oc_level = 'aaa' if composite >= 45 else 'aa' if composite >= 35 else 'a' if composite >= 28 else 'a-short'
        oc = career_outcome_probs(fv_grade, age, oc_level, role, ovr=composite, pot=true_ceiling)
        if oc:
            outcome = {'thresholds': oc.get('thresholds', {}), 'likely': oc.get('likely_range', [0, 0])}
    draft = {
        'pos': role_str if is_pitcher else (d.get('POS') or bucket),
        'type': 'HS' if age is not None and age <= 18 else 'College',
        'bats': bats, 'throws': (d.get('T') or '').strip()[:1].upper(),
        'tools': draft_tools, 'outcome': outcome,
        'defense': {pos: grade(pos + ' Pot') for pos in ('C', '1B', '2B', '3B', 'SS', 'LF', 'CF', 'RF')},
        'field': {key: grade(col) for key, col in (('ifr', 'IF RNG'), ('ifa', 'IF ARM'),
                  ('ofr', 'OF RNG'), ('ofa', 'OF ARM'), ('cblk', 'C ABI'), ('cfrm', 'C FRM'))},
        'we': wrk_ethic, 'lead': lead, 'int': intel, 'loy': loy, 'greed': greed,
        'batting_tools': {key: [grade(cur), grade(cur + ' P')]
                         for key, cur in (('con', 'CON'), ('gap', 'GAP'), ('pow', 'POW'), ('eye', 'EYE'))},
    }

    return {
        "pid": pid, "name": name, "age": age,
        "level": level_abbr, "valuation_level": valuation_level,
        "bucket": role if is_pitcher else bucket,
        "is_pitcher": is_pitcher,
        "composite_score": composite, "ceiling_score": ceiling,
        "true_ceiling": true_ceiling, "fv": fv_grade, "risk": risk,
        "composite_vs_l": composite_vs_l, "composite_vs_r": composite_vs_r,
        "batting_composite_ovr": batting_composite_ovr, "batting_composite_pot": batting_composite_pot,
        "batting_composite_vl": batting_composite_vl, "batting_composite_vr": batting_composite_vr,
        "specialist_score": spec_score, "specialist_label": spec_label,
        "park_fit": park_fit,
        "acc": acc, "org": org_name, "org_abbr": org_abbr,
        "rule5_eligible": rule5_eligible, "ask": ask, "unsignable": unsignable,
        "contract": contract, "contract_salary": contract_salary,
        "surplus": surplus, "peak_surplus": peak_surplus, "peak_age": peak_age,
        "current_year_surplus": current_year_surplus, "next_year_surplus": next_year_surplus,
        "three_year_surplus": three_year_surplus,
        "if_rng": if_rng, "of_rng": of_rng,
        "best_position": best_position, "best_position_grade": best_position_grade,
        "is_free_agent": is_free_agent, "on_waivers": on_waivers,
        "platoon_gap": platoon_gap, "platoon_strong_side": platoon_strong_side,
        "personality_type": personality_type or "Never Scouted", "personality_class": personality_class,
        "personality_evidence": type_info["evidence"], "personality_source": type_info["source"],
        "personality_support": type_info["support"],
        "personality_filter_concern": type_info["selection_concern"],
        "personality_filter_reasons": type_info["selection_reasons"],
        "buffs": buffs, "concerns": concerns, "dev_good": dev_good, "dev_bad": dev_bad,
        "defensive_paths": defensive_paths, "defensive_path_tags": path_tags,
        "draft": draft,
    }


def osa_ranks_for_players(results, league_dir=None):
    """Resolve ID overrides and unique legacy names for an arbitrary upload."""
    import json
    ranks = {}
    name_ranks = {}
    if league_dir is not None:
        path = Path(league_dir) / 'config' / 'osa_top200.json'
        if path.exists():
            try:
                osa = json.loads(path.read_text())
                ranks = osa.get('ranks_by_player_id', {})
                name_ranks = {display_player_name(name).casefold(): i + 1
                              for i, name in enumerate(osa.get('ranks', [])) if name}
            except (ValueError, OSError):
                pass
    from collections import Counter
    name_counts = Counter(display_player_name(p['name']).casefold() for p in results if p.get('name'))
    resolved = {}
    for player in results:
        name = display_player_name(player.get('name')).casefold()
        osa_rank = ranks.get(str(player['pid']))
        if osa_rank is None and name_counts[name] == 1:
            osa_rank = name_ranks.get(name)
        if osa_rank is not None:
            resolved[str(player['pid'])] = osa_rank
    return resolved


def annotate_upload_draft_ranks(results, team_count, league_dir=None):
    """Rank the entire uploaded pool once; later display filters never rebase it."""
    ranks = osa_ranks_for_players(results, league_dir)
    ordered = sorted(results, key=lambda p: (-(p.get('surplus') or 0), -(p.get('fv') or 0)))
    for rank, player in enumerate(ordered, 1):
        player['draft'].update(rank=rank, model_round=(rank - 1) // max(1, team_count) + 1,
                               osa_rank=ranks.get(str(player['pid'])))


# ---------------------------------------------------------------------------
# Full ratings sync — writes raw (un-normalized) values straight into the
# league DB's `ratings` table, keyed by player_id, so every page that reads
# `latest_ratings` (Defense, player page, scouting, etc.) picks up whatever
# this export has, not just the one-off Custom Upload scoring view above.
#
# Values here are intentionally RAW (via _num(), never _num_scaled()) — the
# `ratings` table stores the same raw OOTP scale the normal statsplus.net
# sync writes, and every reader normalizes at render time via norm()/
# norm_continuous(). Scaling here would double-convert.
# ---------------------------------------------------------------------------

def _get_any(d, *names):
    for n in names:
        v = d.get(n)
        if v is not None and v.strip() not in ("", "-"):
            return v
    return None


def _bats_throws_letter(v):
    return (v or "").strip()[:1].upper() or None


# (db_column, fn(d) -> raw value or None). eMLB's export spells the home-run
# -rate column "HRA" instead of PPL's "HRR" (confirmed against a real eMLB
# export — every other column name matched); _get_any() tries both so one
# map works for both leagues.
_RATINGS_SYNC_MAP = [
    ("ovr", lambda d: _num(d.get("OVR"))),
    ("pot", lambda d: _num(d.get("POT"))),
    # Hitter tools
    ("cntct", lambda d: _num(d.get("CON"))),
    ("gap", lambda d: _num(d.get("GAP"))),
    ("pow", lambda d: _num(d.get("POW"))),
    ("eye", lambda d: _num(d.get("EYE"))),
    ("ks", lambda d: _num(d.get("K's"))),
    ("babip", lambda d: _num(d.get("BABIP"))),
    ("speed", lambda d: _num(d.get("SPE"))),
    ("steal", lambda d: _num(d.get("STE"))),
    ("stl_rt", lambda d: _num(d.get("SR"))),
    ("run", lambda d: _num(d.get("RUN"))),
    ("sac_bunt", lambda d: _num(d.get("BUN"))),
    ("bunt_hit", lambda d: _num(d.get("BFH"))),
    ("pot_cntct", lambda d: _num(d.get("CON P"))),
    ("pot_gap", lambda d: _num(d.get("GAP P"))),
    ("pot_pow", lambda d: _num(d.get("POW P"))),
    ("pot_eye", lambda d: _num(d.get("EYE P"))),
    ("pot_ks", lambda d: _num(d.get("K P"))),
    ("cntct_l", lambda d: _num(d.get("CON vL"))),
    ("cntct_r", lambda d: _num(d.get("CON vR"))),
    ("gap_l", lambda d: _num(d.get("GAP vL"))),
    ("gap_r", lambda d: _num(d.get("GAP vR"))),
    ("pow_l", lambda d: _num(d.get("POW vL"))),
    ("pow_r", lambda d: _num(d.get("POW vR"))),
    ("eye_l", lambda d: _num(d.get("EYE vL"))),
    ("eye_r", lambda d: _num(d.get("EYE vR"))),
    ("ks_l", lambda d: _num(d.get("K vL"))),
    ("ks_r", lambda d: _num(d.get("K vR"))),
    ("babip_l", lambda d: _num(d.get("BA vL"))),
    ("babip_r", lambda d: _num(d.get("BA vR"))),
    # Pitcher tools
    ("stf", lambda d: _num(d.get("STU"))),
    ("mov", lambda d: _num(d.get("MOV"))),
    ("ctrl", lambda d: _num(_dup(d, "CON"))),
    ("hra", lambda d: _num(_get_any(d, "HRR", "HRA"))),
    ("pbabip", lambda d: _num(d.get("PBABIP"))),
    ("pot_stf", lambda d: _num(d.get("STU P"))),
    ("pot_mov", lambda d: _num(d.get("MOV P"))),
    ("pot_ctrl", lambda d: _num(_dup(d, "CON P"))),
    ("pot_hra", lambda d: _num(_get_any(d, "HRR P", "HRA P"))),
    ("pot_pbabip", lambda d: _num(d.get("PBABIP P"))),
    ("stf_l", lambda d: _num(d.get("STU vL"))),
    ("stf_r", lambda d: _num(d.get("STU vR"))),
    ("mov_l", lambda d: _num(d.get("MOV vL"))),
    ("mov_r", lambda d: _num(d.get("MOV vR"))),
    ("ctrl_l", lambda d: _num(_dup(d, "CON vL"))),
    ("ctrl_r", lambda d: _num(_dup(d, "CON vR"))),
    ("hra_l", lambda d: _num(_get_any(d, "HRR vL", "HRA vL"))),
    ("hra_r", lambda d: _num(_get_any(d, "HRR vR", "HRA vR"))),
    ("pbabip_l", lambda d: _num(d.get("PBABIP vL"))),
    ("pbabip_r", lambda d: _num(d.get("PBABIP vR"))),
    ("stm", lambda d: _num(d.get("STM"))),
    ("hold", lambda d: _num(d.get("HLD"))),
    ("vel", lambda d: (d.get("VELO") or "").strip() or None),
    # Pitch arsenal (current + potential)
    ("fst", lambda d: _num(d.get("FB"))), ("pot_fst", lambda d: _num(d.get("FBP"))),
    ("snk", lambda d: _num(d.get("SI"))), ("pot_snk", lambda d: _num(d.get("SIP"))),
    ("crv", lambda d: _num(d.get("CB"))), ("pot_crv", lambda d: _num(d.get("CBP"))),
    ("sld", lambda d: _num(d.get("SL"))), ("pot_sld", lambda d: _num(d.get("SLP"))),
    ("chg", lambda d: _num(d.get("CH"))), ("pot_chg", lambda d: _num(d.get("CHP"))),
    ("splt", lambda d: _num(d.get("SP"))), ("pot_splt", lambda d: _num(d.get("SPP"))),
    ("cutt", lambda d: _num(d.get("CT"))), ("pot_cutt", lambda d: _num(d.get("CTP"))),
    ("cir_chg", lambda d: _num(d.get("CC"))), ("pot_cir_chg", lambda d: _num(d.get("CCP"))),
    ("scr", lambda d: _num(d.get("SC"))), ("pot_scr", lambda d: _num(d.get("SCP"))),
    ("frk", lambda d: _num(d.get("FO"))), ("pot_frk", lambda d: _num(d.get("FOP"))),
    ("kncrv", lambda d: _num(d.get("KC"))), ("pot_kncrv", lambda d: _num(d.get("KCP"))),
    ("knbl", lambda d: _num(d.get("KN"))), ("pot_knbl", lambda d: _num(d.get("KNP"))),
    # Positions (current + potential)
    ("p", lambda d: _num(d.get("P"))), ("pot_p", lambda d: _num(d.get("P Pot"))),
    ("c", lambda d: _num(d.get("C"))), ("pot_c", lambda d: _num(d.get("C Pot"))),
    ("first_b", lambda d: _num(d.get("1B"))), ("pot_first_b", lambda d: _num(d.get("1B Pot"))),
    ("second_b", lambda d: _num(d.get("2B"))), ("pot_second_b", lambda d: _num(d.get("2B Pot"))),
    ("third_b", lambda d: _num(d.get("3B"))), ("pot_third_b", lambda d: _num(d.get("3B Pot"))),
    ("ss", lambda d: _num(d.get("SS"))), ("pot_ss", lambda d: _num(d.get("SS Pot"))),
    ("lf", lambda d: _num(d.get("LF"))), ("pot_lf", lambda d: _num(d.get("LF Pot"))),
    ("cf", lambda d: _num(d.get("CF"))), ("pot_cf", lambda d: _num(d.get("CF Pot"))),
    ("rf", lambda d: _num(d.get("RF"))), ("pot_rf", lambda d: _num(d.get("RF Pot"))),
    # Defense specialty
    ("c_arm", lambda d: _num(d.get("C ARM"))),
    ("c_blk", lambda d: _num(d.get("C ABI"))),
    ("c_frm", lambda d: _num(d.get("C FRM"))),
    ("ifr", lambda d: _num(d.get("IF RNG"))),
    ("ife", lambda d: _num(d.get("IF ERR"))),
    ("ifa", lambda d: _num(d.get("IF ARM"))),
    ("tdp", lambda d: _num(d.get("TDP"))),
    ("ofr", lambda d: _num(d.get("OF RNG"))),
    ("ofe", lambda d: _num(d.get("OF ERR"))),
    ("ofa", lambda d: _num(d.get("OF ARM"))),
    # Personality / traits (text)
    ("int_", lambda d: (d.get("INT") or "").strip() or None),
    ("wrk_ethic", lambda d: (d.get("WE") or "").strip() or None),
    ("greed", lambda d: (d.get("FIN") or "").strip() or None),
    ("loy", lambda d: (d.get("LOY") or "").strip() or None),
    ("lead", lambda d: (d.get("LEA") or "").strip() or None),
    ("prone", lambda d: (d.get("Prone") or "").strip() or None),
    ("acc", lambda d: _ACC_MAP.get((d.get("SctAcc") or "").strip())),
    ("personality_type", lambda d: (d.get("Type") or "").strip() or None),
    ("adaptability", lambda d: (d.get("AD") or "").strip() or None),
    ("bats", lambda d: _bats_throws_letter(d.get("B"))),
    ("throws", lambda d: _bats_throws_letter(d.get("T"))),
]


from statsplusplus.data.position_overrides import save_position_overrides as _save_pos_overrides


def import_ratings_sync(file_bytes: bytes, league_dir=None) -> dict:
    """Sync ratings from an uploaded OOTP "All Columns" export into this
    league's own `ratings` table, keyed by player_id.

    Unlike evaluate_csv() (a standalone scratch scoring view), this writes
    real data back into the DB so every page that reads latest_ratings
    reflects it. Existing rows are merged, not overwritten: a blank/"-"
    field in the CSV never clobbers a good existing value (COALESCE against
    the current row), so a partial or older export can't regress data a
    fuller/newer one already fixed.

    Writes land on the table's current latest snapshot_date (not a new
    date) — latest_ratings picks the single global max snapshot_date across
    ALL players, so minting a new date here would blank out every player
    not present in this CSV. New player_ids not yet in the table are
    inserted at that same snapshot_date.
    """
    import datetime
    conn = get_conn(league_dir)
    row = conn.execute("SELECT MAX(snapshot_date) FROM ratings").fetchone()
    today = datetime.date.today().isoformat()
    snapshot_date = row[0] if row and row[0] else today

    rows = parse_rows(file_bytes)
    updated = 0
    inserted = 0
    skipped = 0
    for d in rows:
        pid = (d.get("ID") or "").strip()
        if not pid:
            skipped += 1
            continue
        try:
            pid = int(pid)
        except ValueError:
            skipped += 1
            continue

        values = {}
        for col, fn in _RATINGS_SYNC_MAP:
            try:
                v = fn(d)
            except Exception:
                v = None
            if v is not None:
                values[col] = v
        if not values:
            skipped += 1
            continue

        exists = conn.execute(
            "SELECT 1 FROM ratings WHERE player_id=? AND snapshot_date=?",
            (pid, snapshot_date),
        ).fetchone()

        cols = list(values.keys())
        if exists:
            set_clause = ", ".join(f"{c}=?" for c in cols)
            conn.execute(
                f"UPDATE ratings SET {set_clause} WHERE player_id=? AND snapshot_date=?",
                [values[c] for c in cols] + [pid, snapshot_date],
            )
            updated += 1
        else:
            col_list = ", ".join(["player_id", "snapshot_date"] + cols)
            placeholders = ", ".join(["?"] * (2 + len(cols)))
            conn.execute(
                f"INSERT INTO ratings ({col_list}) VALUES ({placeholders})",
                [pid, snapshot_date] + [values[c] for c in cols],
            )
            inserted += 1

        # Keep the game's position ratings (the API leaves a pitcher's at 0, and
        # every monthly snapshot would wipe an export's values) — re-applied
        # after each refresh. See statsplusplus/data/position_overrides.py.
        _save_pos_overrides(conn, pid, values)

        # personality_type/adaptability survive refreshes separately from the
        # rest of `ratings` — the sanctioned API refresh never supplies either
        # field (see personality_overrides' schema comment), so every refresh
        # would otherwise blank them right back out. Persist here, keyed by
        # player_id only; _upsert_ratings backfills them onto each new
        # snapshot from this table.
        po_values = {c: values[c] for c in ("personality_type", "adaptability") if c in values}
        if po_values:
            po_values["uploaded_at"] = today
            cols = list(po_values.keys())
            set_clause = ", ".join(f"{c}=excluded.{c}" for c in cols)
            col_list = ", ".join(["player_id"] + cols)
            placeholders = ", ".join(["?"] * (1 + len(cols)))
            conn.execute(
                f"INSERT INTO personality_overrides ({col_list}) VALUES ({placeholders}) "
                f"ON CONFLICT(player_id) DO UPDATE SET {set_clause}",
                [pid] + [po_values[c] for c in cols],
            )

    conn.commit()
    conn.close()
    # Raw reports, derived scores, coherent history, DEV and valuations must
    # move together. A failure propagates so local_ingest retries this file.
    from statsplusplus.data.derived_refresh import refresh_derived_ratings
    refresh_derived_ratings(league_dir)
    return {
        "total_rows": len(rows), "updated": updated,
        "inserted": inserted, "skipped": skipped,
        "snapshot_date": snapshot_date,
    }


def get_last_personality_upload(league_dir=None) -> dict:
    """Most recent Sync Ratings upload date + how many players' personality
    data it covers, for the "last valid upload" reminder on Custom Upload.
    Returns {"date": str | None, "count": int}.
    """
    conn = get_conn(league_dir)
    row = conn.execute(
        "SELECT MAX(uploaded_at), COUNT(*) FROM personality_overrides"
    ).fetchone()
    conn.close()
    return {"date": row[0] if row else None, "count": row[1] if row else 0}


def _db_free_agent_status(pids: list[str]) -> dict[str, bool]:
    """Look up each pid in this league's own DB and return whether it's a
    truly signable free agent there (same criteria as get_free_agent_candidates
    in team_queries.py: free_agent, not retired, unattached, not NPB-drafted,
    not in the draft-eligible amateur pool). Pids not found in the DB at all
    are omitted from the result so the caller can fall back to a CSV-only
    guess for players this league hasn't seen yet (e.g. a brand new signee).
    """
    try:
        conn = get_conn()
    except Exception:
        return {}
    nippon_qs = ",".join("?" * len(_NIPPON_TEAM_IDS))
    pid_qs = ",".join("?" * len(pids))
    rows = conn.execute(
        f"""SELECT player_id, free_agent, retired, team_id, nation_id,
                   draft_team_id, draft_eligible
            FROM players WHERE player_id IN ({pid_qs})""",
        pids,
    ).fetchall()
    conn.close()
    status = {}
    for r in rows:
        signable = (
            r["free_agent"] == 1 and r["retired"] == 0 and r["team_id"] == 0
            and (r["nation_id"] is None or r["nation_id"] != 98)
            and (r["draft_team_id"] is None or r["draft_team_id"] not in _NIPPON_TEAM_IDS)
            and (r["draft_eligible"] or 0) != 1
        )
        status[str(r["player_id"])] = signable
    return status


def import_fa_asking_prices(file_bytes: bytes, league_dir=None) -> dict:
    """Import salary demands from an uploaded OOTP "All Free Agents" export
    (the DEM column, e.g. "$9.0m") into fa_asking_prices, keyed by player_id.

    The live statsplus.net sync has no asking-price field at all, so this
    manual-upload table is the only way the app can show a free agent's
    current ask.

    Tracks two timestamps per row: uploaded_at (bumped every time this file
    is processed, whether or not the ask moved) and changed_at (bumped only
    when the ask actually differs from what was on file — asks routinely
    start high and decay through the offseason, so this is what the "last
    valid upload" reminder should reflect, not re-upload noise from
    re-processing an unchanged export).

    Returns {"count": rows with a real (non "-") demand, "changed": how many
    of those had a new/different ask this time}.

    ALSO persists personality_type/adaptability (Type/AD columns) to
    personality_overrides for every row that has a player ID, regardless of
    whether it has a real asking price. This export carries a player's real
    OOTP "Type" the same as the roster allcolumns export does — a free
    agent gets it here even though import_ratings_sync() (the roster-only
    upload) never sees him, since a released/unsigned player isn't in that
    file. Before this, a confirmed Type for any free agent was silently
    dropped by this importer even though it was right there in the file —
    confirmed 2026-09-17 via a real export: Armando Peraza's row carries
    Type=Disruptive, AD=H, matching the classic "Low Work Ethic + Low
    Leadership + Low Loyalty" combo, but his personality_overrides row was
    NULL until this fix because he'd dropped off every roster export.
    """
    import datetime
    rows = parse_rows(file_bytes)
    conn = get_conn(league_dir)
    now = datetime.datetime.now().isoformat()
    count = 0
    changed = 0
    for d in rows:
        pid = (d.get("ID") or "").strip()
        if not pid:
            continue
        pid = int(pid)

        po_values = {}
        ptype = (d.get("Type") or "").strip()
        adapt = (d.get("AD") or "").strip()
        if ptype:
            po_values["personality_type"] = ptype
        if adapt:
            po_values["adaptability"] = adapt
        if po_values:
            po_values["uploaded_at"] = now
            cols = list(po_values.keys())
            set_clause = ", ".join(f"{c}=excluded.{c}" for c in cols)
            col_list = ", ".join(["player_id"] + cols)
            placeholders = ", ".join(["?"] * (1 + len(cols)))
            conn.execute(
                f"INSERT INTO personality_overrides ({col_list}) VALUES ({placeholders}) "
                f"ON CONFLICT(player_id) DO UPDATE SET {set_clause}",
                [pid] + [po_values[c] for c in cols],
            )

        dem = (d.get("DEM") or "").strip()
        if not dem or dem == "-":
            continue
        count += 1
        cur = conn.execute(
            "UPDATE fa_asking_prices SET ask_raw=?, uploaded_at=?, "
            "changed_at=CASE WHEN ask_raw IS NOT ? THEN ? ELSE changed_at END "
            "WHERE player_id=?",
            (dem, now, dem, now, pid),
        )
        if cur.rowcount == 0:
            conn.execute(
                "INSERT INTO fa_asking_prices (player_id, ask_raw, uploaded_at, changed_at) "
                "VALUES (?, ?, ?, ?)",
                (pid, dem, now, now),
            )
            changed += 1
        else:
            row = conn.execute(
                "SELECT changed_at FROM fa_asking_prices WHERE player_id=?", (pid,)
            ).fetchone()
            if row and row[0] == now:
                changed += 1
    conn.commit()
    conn.close()
    return {"count": count, "changed": changed}


# OOTP's draft pool DEM column holds either a dollar amount ("$10k", "$900",
# "$25"), or one of two special strings: "Slot" (will sign for whatever the
# pick's assigned slot bonus turns out to be — no premium demanded, so
# treated as a $0 ask for comparison purposes) and "Impos." (will not sign
# for any realistic bonus — flagged separately, not given a dollar value).
def _parse_bonus_ask(raw: str):
    """Return (dollars: float|None, special: str|None) for a raw DEM cell.

    dollars is None when there's no usable number (blank, "-", "Impos.").
    special is "slot" or "unsignable" when the text is one of OOTP's two
    non-numeric asks; None for anything else.
    """
    raw = (raw or "").strip()
    if not raw or raw == "-":
        return None, None
    low = raw.lower()
    if low.startswith("impos"):
        return None, "unsignable"
    if low == "slot":
        return 0.0, "slot"
    text = raw.replace("$", "").replace(",", "").strip()
    mult = 1
    if text.lower().endswith("k"):
        mult = 1_000
        text = text[:-1]
    elif text.lower().endswith("m"):
        mult = 1_000_000
        text = text[:-1]
    try:
        return float(text) * mult, None
    except ValueError:
        return None, None


def import_draft_bonus_asks(file_bytes: bytes, league_dir=None) -> dict:
    """Import signing-bonus demands from an uploaded OOTP draft pool "All
    Columns" export's DEM column into draft_bonus_asks, keyed by player_id.

    Distinct from import_fa_asking_prices(): that's a current free agent's
    ongoing salary ask, this is a one-time bonus to sign an amateur — used
    to compare against a prospect's multi-year surplus on the Draft board
    (see team_queries.py's _draft_bonus_verdict()).

    Returns {"count": rows with a usable ask (numeric, "Slot", or
    "Impos."), "unsignable": how many were "Impos."}.
    """
    import datetime
    rows = parse_rows(file_bytes)
    conn = get_conn(league_dir)
    now = datetime.datetime.now().isoformat()
    count = 0
    unsignable = 0
    for d in rows:
        pid = (d.get("ID") or "").strip()
        if not pid:
            continue
        raw = (d.get("DEM") or "").strip()
        dollars, special = _parse_bonus_ask(raw)
        if dollars is None and special is None:
            continue
        count += 1
        if special == "unsignable":
            unsignable += 1
        conn.execute(
            "INSERT INTO draft_bonus_asks (player_id, ask_raw, ask_dollars, uploaded_at) "
            "VALUES (?, ?, ?, ?) "
            "ON CONFLICT(player_id) DO UPDATE SET ask_raw=excluded.ask_raw, "
            "ask_dollars=excluded.ask_dollars, uploaded_at=excluded.uploaded_at",
            (int(pid), raw, dollars, now),
        )
    conn.commit()
    conn.close()
    return {"count": count, "unsignable": unsignable}


def get_last_fa_ask_upload(league_dir=None) -> dict:
    """Most recent time a free-agent asking price actually changed (not just
    when the export was last re-uploaded), for the "last valid upload"
    reminder. Returns {"date": str | None, "count": int}.
    """
    conn = get_conn(league_dir)
    row = conn.execute(
        "SELECT MAX(changed_at), COUNT(*) FROM fa_asking_prices"
    ).fetchone()
    conn.close()
    return {"date": row[0] if row else None, "count": row[1] if row else 0}


def _parse_money_short(text):
    """'$93k' -> 93000, '$1.2m' -> 1200000. None if no dollar figure found."""
    m = re.search(r'\$([\d,.]+)\s*([km])?', text, re.I)
    if not m:
        return None
    num = float(m.group(1).replace(",", ""))
    suffix = (m.group(2) or "").lower()
    if suffix == "k":
        num *= 1_000
    elif suffix == "m":
        num *= 1_000_000
    return round(num)


def import_team_salary(file_bytes: bytes, league_dir=None) -> int:
    """Import real per-year salary/arbitration figures from an uploaded OOTP
    "Team Salary" HTML export. The game computes its own arbitration renewal
    estimate for each future year (marked (A) in the export, driven mostly by
    current-year performance) — a real, exact figure we can only approximate
    with our own formula. Rows are keyed by (player_id, calendar year) and
    override the formula wherever contract_value.py finds a match.

    Returns the number of (player, year) cells imported.
    """
    import datetime
    html = file_bytes.decode("utf-8", errors="ignore")
    m = re.search(r'<table class="data sortable".*?</table>', html, re.S)
    if not m:
        return 0
    table_html = m.group(0)
    years = [int(y) for y in re.findall(r'<th class="hsu dr">(\d{4})</th>', table_html)]
    if not years:
        return 0

    conn = get_conn(league_dir)
    now = datetime.datetime.now().isoformat()
    count = 0
    for row_html in re.findall(r'<tr>(.*?)</tr>', table_html, re.S):
        pid_m = re.search(r'player_(\d+)\.html', row_html)
        if not pid_m:
            continue
        pid = int(pid_m.group(1))
        cells = re.findall(r'<td[^>]*>(.*?)</td>', row_html, re.S)
        year_cells = cells[3:3 + len(years)]
        for yr, cell in zip(years, year_cells):
            amt = _parse_money_short(cell)
            if amt is None:
                continue
            marker_m = re.search(r'\(([A-Z][#*]?)\)', cell)
            marker = marker_m.group(1) if marker_m else None
            conn.execute(
                "INSERT INTO salary_estimates (player_id, year, amount, marker, uploaded_at) "
                "VALUES (?, ?, ?, ?, ?) ON CONFLICT(player_id, year) DO UPDATE SET "
                "amount=excluded.amount, marker=excluded.marker, uploaded_at=excluded.uploaded_at",
                (pid, yr, amt, marker, now),
            )
            count += 1
    conn.commit()
    conn.close()
    return count


# Header index -> personnel column, for the "All Personnel" grid export
# ("Coach/Scout/Trainer/All" preset, All Columns). The export has no numeric
# coach ID, so name+DOB is used as a stable key (coach_key) — matches how
# the table was originally populated. Each pair is (full-text column, then
# its OOTP-abbreviated duplicate via _dup) wherever both exist; a handful of
# grid columns (Rel/Dem/Ret/CY/ExtSal/ExtYrs/the four scout-weight sliders)
# have no matching schema column and are intentionally dropped.
_PERSONNEL_TEXT_FIELDS = {
    "normal_pos": "Pos", "job": "Job", "job_abbr": ("Job", 1),
    "city": "City", "nat": "NAT",
    "reputation": "Rep",
    "scout_major": "S MAJ", "scout_minor": "S MIN",
    "scout_intl": "S INT", "scout_amateur": "S AMA",
    "amateur_pref": "AMA PR",
    "personality_type": "Type", "personality_pos": "POS", "personality_neg": "NEG",
    "manager_style": "Style", "hit_focus": "Hit", "pit_focus": "Pit",
    "teach_hitting": ("Hit", 1), "teach_pitching": ("Pit", 1),
    "teach_catching": "C", "teach_infield": "IF", "teach_outfield": "OF",
    "teach_running": "T-RUN", "handle_running": "H-RUN",
    "development": "DEV", "mechanics": "MECH", "veteran_handling": "VET",
    "recover_legs": "R L", "recover_arms": "R A", "recover_back": "R B", "recover_other": "R O",
    "prevent_legs": "P L", "prevent_arms": "P A", "prevent_back": "P B", "prevent_other": "P O",
    "fatigue_recovery": "REC",
    "vet_prospect": "Vet-Prosp.", "pitching_hitting": "Pit-Hit",
    "speed_power": "Speed-Power", "defense_offense": "Def-Off", "avg_obp": "AVG-OBP",
    "trade_freq": "Trade Freq.", "trade_agg": "Trade Agg.",
    "player_loyalty": "Pl Loyalty", "trade_pref": "Trade Pref",
    "draft_pref": "Draft", "intl_fa_pref": "Intl FA",
    "dev_pref": "Dev Pref", "scout_pref": "Scout Pref",
    "owner_patience": "Patience", "owner_spending": "Spending",
    "owner_involvement": "Involvement", "owner_priority": "Priority",
}


def _txt(v):
    """'-' and '' mean "not applicable" for these grade/preference columns."""
    if v is None:
        return None
    v = v.strip()
    return v if v not in ("", "-") else None


def _parse_personnel_salary(v):
    """'$8 000' -> 8000 (OOTP uses a space as the thousands separator in
    this export, not a comma — _parse_money_short's regex expects the
    HTML Team Salary export's '$93k'/'$1.2m' shorthand and would silently
    truncate this at the first space)."""
    if not v:
        return None
    digits = re.sub(r"[^\d]", "", v)
    return int(digits) if digits else None


def _parse_exp_years(v):
    """'24 Yrs.' -> 24."""
    if not v:
        return None
    m = re.search(r"\d+", v)
    return int(m.group(0)) if m else None


def import_personnel_sync(file_bytes: bytes, league_dir=None) -> int:
    """Import coach/manager/executive records from an OOTP "All Personnel"
    grid export (Coach/Scout/Trainer/All, All Columns preset) into the
    `personnel` table — powers the Coaching tab on every team page.

    Team is resolved by exact-matching the export's full team-name column
    against teams.name, not team_abbr_map() — that map only covers the 16-30
    MLB teams (from league_settings.json), so it can't resolve a minor-league
    affiliate like a AA team (e.g. "Dallas"), which is exactly the kind of
    coach this import needs to keep current. A coach with no resolvable team
    (free agent, or a team name that doesn't match) is stored with
    team_id=NULL rather than dropped.

    Returns the number of coach rows imported (upserted by coach_key).
    """
    import datetime

    conn = get_conn(league_dir)
    team_by_name = {r[1]: r[0] for r in conn.execute("SELECT team_id, name FROM teams")}
    # City names collide for two-team cities (PPL: New York = NYY/NYG,
    # Chicago = CWS/CHC), so for MLB clubs the second TM column (abbr)
    # wins; affiliates still fall back to the full-name match above.
    try:
        from statsplusplus.config.league_config import LeagueConfig
        team_by_abbr = {v: k for k, v in LeagueConfig(base_dir=league_dir).team_abbr_map.items()}
    except Exception:
        team_by_abbr = {}

    rows = parse_rows(file_bytes)
    now = datetime.datetime.now().isoformat()
    count = 0
    seen_keys = set()
    for d in rows:
        name = d.get("Name")
        dob = d.get("DOB")
        if not name or not dob:
            continue
        coach_key = f"{name}|{dob}"
        seen_keys.add(coach_key)
        team_name = d.get("TM")
        team_abbr = _dup(d, "TM")
        team_id = team_by_abbr.get(team_abbr) if team_abbr else None
        if team_id is None:
            team_id = team_by_name.get(team_name) if team_name else None
        level = _dup(d, "Lev")

        fields = {"coach_key": coach_key, "name": name, "dob": dob,
                  "age": _num(d.get("Age")), "team_id": team_id, "level": level,
                  "exp_years": _parse_exp_years(d.get("EXP")),
                  "salary": _parse_personnel_salary(d.get("SAL")),
                  "contract_years": _num(d.get("YRS")),
                  "uploaded_at": now}
        for col, src in _PERSONNEL_TEXT_FIELDS.items():
            if isinstance(src, tuple):
                fields[col] = _txt(_dup(d, src[0]))
            else:
                fields[col] = _txt(d.get(src))

        cols = list(fields.keys())
        placeholders = ",".join("?" for _ in cols)
        updates = ",".join(f"{c}=excluded.{c}" for c in cols if c != "coach_key")
        conn.execute(
            f"INSERT INTO personnel ({','.join(cols)}) VALUES ({placeholders}) "
            f"ON CONFLICT(coach_key) DO UPDATE SET {updates}",
            [fields[c] for c in cols],
        )
        count += 1
    # The export is the full league personnel list, so anyone missing from
    # it has left the game (retired/removed) — unassign rather than leave
    # them holding a staff slot they no longer have.
    if seen_keys:
        stale = [r[0] for r in conn.execute(
            "SELECT coach_key FROM personnel WHERE team_id IS NOT NULL")
            if r[0] not in seen_keys]
        conn.executemany(
            "UPDATE personnel SET team_id=NULL, level=NULL WHERE coach_key=?",
            [(k,) for k in stale])
    conn.commit()
    conn.close()
    return count


def evaluate_csv(file_bytes: bytes, league_dir=None) -> list[dict]:
    rows = parse_rows(file_bytes)
    parsed = []
    for d in rows:
        try:
            r = evaluate_row(d, league_dir=league_dir)
        except Exception as e:
            r = {"pid": d.get("ID", "?"), "name": d.get("Name", "?"), "error": str(e)}
        if r:
            parsed.append(r)

    pids = [r["pid"] for r in parsed if "error" not in r]
    db_status = _db_free_agent_status(pids) if pids else {}
    for r in parsed:
        if "error" in r:
            continue
        known = db_status.get(r["pid"])
        if known is not None:
            r["is_free_agent"] = known

    return parsed
