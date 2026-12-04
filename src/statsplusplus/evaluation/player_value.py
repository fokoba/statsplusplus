"""Player value computation — surplus model for all players.

Computes dollar surplus value from tool ratings, stat history, and contract
context. Smoothly transitions from tool-based projection (prospects) to
stat-based evidence (established MLB players) as track record accumulates.

Design reference: docs/unified_evaluation_design.md

Public API:
    stat_confidence(career_pa, career_ip) -> float
    compute_player_value(fv_continuous, bucket, age, level, ...) -> dict
"""

from __future__ import annotations

from typing import Any, Optional

from statsplusplus.evaluation.arb import arb_salary, arb_salary_perpetual
from statsplusplus.evaluation.constants import (
    PROSPECT_DISCOUNT_RATE,
    STAT_CONFIDENCE_PA_FULL,
    STAT_CONFIDENCE_IP_FULL,
    STAT_CONFIDENCE_PA_MIN,
    STAT_CONFIDENCE_IP_MIN,
    STAT_CONFIDENCE_EXPONENT,
    STAT_WAR_WEIGHT_PA_FULL,
    STAT_WAR_WEIGHT_IP_FULL,
    STAT_WAR_WEIGHT_EXPONENT,
    STAT_WAR_WEIGHT_CAP,
    STAT_WAR_WEIGHT_CAP_RP,
    STAT_WAR_WEIGHT_PA_MIN,
    STAT_WAR_WEIGHT_IP_MIN,
    NEAR_MAXED_REALIZATION_THRESHOLD,
    NEAR_MAXED_DENOMINATOR,
    OPTION_VALUE_FV_FLOOR,
    OPTION_VALUE_FV_FULL,
    OPTION_VALUE_GAP_DIVISOR,
    OPTION_VALUE_YOUTH_PIVOT,
    OPTION_VALUE_YOUTH_RANGE,
    OPTION_VALUE_MULTIPLIER,
    RP_DISCOUNT_BASE,
    RP_DISCOUNT_RANGE,
    RP_DISCOUNT_WAR_FLOOR,
    RP_DISCOUNT_WAR_CEILING,
    ModelWeights,
)
from statsplusplus.evaluation.surplus import (
    age_adjusted_discount,
    certainty_multiplier,
    market_value,
    peak_war_from_fv,
    scarcity_multiplier,
)
from statsplusplus.evaluation.war import aging_mult, peak_war_from_score
from statsplusplus.utils.positions import (
    POSITIONAL_WAR_ADJUSTMENTS,
    YEARS_TO_MLB,
)


# ---------------------------------------------------------------------------
# Stat confidence
# ---------------------------------------------------------------------------

# Thresholds for full confidence (stat projection fully trusted)
_PA_FULL_CONFIDENCE: float = STAT_CONFIDENCE_PA_FULL
_IP_FULL_CONFIDENCE: float = STAT_CONFIDENCE_IP_FULL

# Minimum PA/IP to register any stat signal at all
_PA_MIN_SIGNAL: int = STAT_CONFIDENCE_PA_MIN
_IP_MIN_SIGNAL: float = STAT_CONFIDENCE_IP_MIN

# Power curve exponent — >1.0 makes the ramp concave (less weight to small samples)
# At 1.4: 50 PA=8%, 100 PA=22%, 200 PA=47%, 300 PA=71%, 400 PA=100%
_CONFIDENCE_EXPONENT: float = STAT_CONFIDENCE_EXPONENT


def stat_confidence(career_pa: int, career_ip: float) -> float:
    """Compute confidence in MLB stat-based projection.

    Returns a value between 0.0 (pure tool-based projection) and 1.0
    (pure stat-based projection) based on accumulated MLB playing time.

    Uses the larger of the PA-based and IP-based confidence (for two-way
    players or players who have both, the stronger signal wins).

    The ramp uses a power curve (exponent 1.4) above the minimum signal
    threshold. This gives less weight to small samples than a linear ramp:
    - 50 PA/15 IP: barely registers (~5-8%)
    - 150 PA/50 IP: meaningful but modest (~25-30%)
    - 300 PA/100 IP: strong signal (~65-70%)
    - 400 PA/120 IP: full confidence (1.0)

    Args:
        career_pa: Total career MLB plate appearances.
        career_ip: Total career MLB innings pitched.

    Returns:
        Float in [0.0, 1.0].
    """
    # PA-based confidence (hitters, or pitchers who also bat)
    if career_pa >= _PA_MIN_SIGNAL:
        pa_conf = min(1.0, (career_pa / _PA_FULL_CONFIDENCE) ** _CONFIDENCE_EXPONENT)
    else:
        pa_conf = 0.0

    # IP-based confidence (pitchers)
    if career_ip >= _IP_MIN_SIGNAL:
        ip_conf = min(1.0, (career_ip / _IP_FULL_CONFIDENCE) ** _CONFIDENCE_EXPONENT)
    else:
        ip_conf = 0.0

    return max(pa_conf, ip_conf)


def stat_war_weight(career_pa: int, career_ip: float, cap: float = STAT_WAR_WEIGHT_CAP) -> float:
    """Weight given to the MLB stat-WAR sample when blending with the tool-based
    WAR projection (Step 2). Distinct from ``stat_confidence``: a slow ramp to a
    cap (~0.12 at 333 PA / 100 IP, ~0.25 at 600 PA / ~210 IP), because tools
    predict next-season WAR better than the sample at every size. Relievers pass
    ``STAT_WAR_WEIGHT_CAP_RP``. Uses the larger of the PA- and IP-based weights.
    """
    pa_w = cap * min(1.0, (career_pa / STAT_WAR_WEIGHT_PA_FULL) ** STAT_WAR_WEIGHT_EXPONENT) \
        if career_pa >= STAT_WAR_WEIGHT_PA_MIN else 0.0
    ip_w = cap * min(1.0, (career_ip / STAT_WAR_WEIGHT_IP_FULL) ** STAT_WAR_WEIGHT_EXPONENT) \
        if career_ip >= STAT_WAR_WEIGHT_IP_MIN else 0.0
    return float(max(pa_w, ip_w))


# ---------------------------------------------------------------------------
# WAR ramp for pre-peak players in the unified model
# ---------------------------------------------------------------------------

# Year-by-year ramp for players still developing. Represents the fraction of
# peak WAR they're expected to produce in each year of team control.
# For established players (stat_confidence ~1.0), the aging curve alone applies.
# For prospects, this ramp models the typical development arc from debut.
_UNIFIED_WAR_RAMP: dict[int, float] = {
    1: 0.60,  # Debut year — partial, adjusting
    2: 0.80,  # Second year — establishing
    3: 0.90,  # Third year — approaching peak
    4: 1.00,  # Peak
    5: 1.00,  # Peak
    6: 1.00,  # Peak (aging curve handles decline)
}


# ---------------------------------------------------------------------------
# Level aliases for years-to-MLB lookup
# ---------------------------------------------------------------------------

_LEVEL_ALIAS: dict[str, str] = {
    "aaa": "AAA", "aa": "AA", "a": "A", "a-short": "A-Short",
    "usl": "USL", "dsl": "DSL", "intl": "Intl", "mlb": "MLB",
    "draft": "DSL", "rookie": "USL", "college": "DSL", "hs": "DSL",
}


# ---------------------------------------------------------------------------
# Unified surplus calculation
# ---------------------------------------------------------------------------

def compute_player_value(
    # Tool-based inputs
    fv_continuous: float,
    bucket: str,
    age: int,
    level: str,
    composite: int,
    ceiling: int,
    # Stat-based inputs
    career_pa: int = 0,
    career_ip: float = 0.0,
    stat_war: Optional[float] = None,
    # Control/contract inputs
    years_control: int = 6,
    salaries: Optional[list[int]] = None,
    pre_arb_years: int = 3,
    # League context
    dpw: int = 7_000_000,
    min_sal: int = 840_000,
    perpetual_arb: bool = False,
    perp_model: Optional[dict[str, Any]] = None,
    weights: Optional[ModelWeights] = None,
    # Evaluation modifiers
    def_rating: Optional[int] = None,
    scarcity_table: Optional[dict[int, float]] = None,
    facet_runs: Optional[dict[str, float]] = None,
    dev_pace: float = 1.0,
) -> dict[str, Any]:
    """Compute unified surplus for any player.

    Single entry point that handles pure prospects, crossover players, and
    established MLB veterans through a smooth stat_confidence gradient.

    Salary projection:
        If `salaries` is provided, uses those directly (for players on known contracts).
        If `salaries` is None, estimates salary schedule: pre-arb years at min_sal,
        then arb escalation based on projected WAR.

    Args:
        fv_continuous: Continuous FV grade (pre-rounding). Drives tool-based WAR.
        bucket: Positional bucket ("SS", "SP", "RP", etc.).
        age: Player's current age.
        level: Current level string ("MLB", "AAA", "AA", etc.).
        composite: Current composite score (20-80).
        ceiling: True ceiling score (20-80).
        career_pa: Career MLB plate appearances.
        career_ip: Career MLB innings pitched.
        stat_war: Peak WAR from stat history (None if no qualifying MLB stats).
        years_control: Estimated remaining years of team control.
        salaries: Known salary schedule (len >= years_control). If None, estimated.
        pre_arb_years: Years of pre-arb control remaining (for salary estimation).
        dpw: Dollars per WAR for this league.
        min_sal: League minimum salary.
        perpetual_arb: Whether this is a perpetual arb league.
        perp_model: Perpetual arb model parameters.
        weights: Calibrated model weights.
        def_rating: Defensive potential rating (for scarcity adjustment).
        scarcity_table: Override scarcity table.

    Returns:
        Dict with stat_confidence, tool_war, stat_war, peak_war, surplus,
        surplus_yr1, breakdown, dev_discount, certainty_mult, scarcity_mult,
        years_control, years_to_mlb.
    """
    sc = stat_confidence(career_pa, career_ip)

    # --- Step 1: Tool-based WAR projection ---
    # For prospects (low stat_confidence), FV-based projection is correct —
    # FV encodes development probability and ceiling quality.
    # For established players (high stat_confidence), composite-based projection
    # is more appropriate — it reflects current proven ability.
    # Blend the two tool projections by stat_confidence.
    fv_war = peak_war_from_fv(fv_continuous, bucket, weights)
    composite_war = peak_war_from_score(composite, bucket, weights)
    # No FV (fv_continuous <= 0, established player): the ladder floor is not a
    # projection, so use composite WAR alone rather than blending it in.
    tool_war = _lerp(fv_war, composite_war, sc) if fv_continuous > 0 else composite_war

    # Near-maxed prospect blend: when a player has nearly reached their ceiling
    # (realization > 70%), blend FV-based peak WAR toward composite-based WAR.
    # This prevents near-maxed average players from projecting as if they have
    # elite upside remaining.
    if ceiling > 0 and sc < 0.5:
        _nm_threshold = weights.get_param("NEAR_MAXED_REALIZATION_THRESHOLD", NEAR_MAXED_REALIZATION_THRESHOLD) if weights else NEAR_MAXED_REALIZATION_THRESHOLD
        _nm_denom = weights.get_param("NEAR_MAXED_DENOMINATOR", NEAR_MAXED_DENOMINATOR) if weights else NEAR_MAXED_DENOMINATOR
        realization = composite / ceiling
        if realization > _nm_threshold and composite_war < fv_war:
            blend_w = max(0.0, (realization - _nm_threshold) / _nm_denom) ** 2
            tool_war = tool_war * (1 - blend_w) + composite_war * blend_w

    # RP cap: cap RP tool_war at the FV-based maximum so the composite blend
    # can't inflate RP projections. Applies at all stat_confidence now that the
    # capped stat-WAR blend leaves even established RPs ~85% on tool_war.
    if bucket == "RP" and fv_continuous > 0:
        tool_war = min(tool_war, peak_war_from_fv(min(fv_continuous, 50.0), bucket, weights))

    # --- Step 2: Blend WAR projections ---
    # The noisy MLB WAR sample only modestly overrides the tool projection
    # (capped ramp, see stat_war_weight): 0.30 hitters/SP, 0.15 RP.
    if stat_war is not None and sc > 0.0:
        cap = STAT_WAR_WEIGHT_CAP_RP if bucket == "RP" else STAT_WAR_WEIGHT_CAP
        sw = stat_war_weight(career_pa, career_ip, cap=cap)
        peak_war = (1.0 - sw) * tool_war + sw * stat_war
    else:
        peak_war = tool_war

    # --- Step 3: Determine years-to-MLB (for prospects not yet at MLB) ---
    if level.upper() == "MLB":
        years_out = 0.0
    else:
        # For amateur/draft/low-level players, use composite to estimate
        # effective level (same logic as prospect_surplus).
        effective_level = level
        if level.lower() in ("draft", "dsl", "intl", "college", "hs", "rookie", "usl"):
            if composite >= 50:
                effective_level = "AAA"
            elif composite >= 42:
                effective_level = "AA"
            elif composite >= 35:
                effective_level = "A"
            else:
                effective_level = "A-Short"
        lookup = _LEVEL_ALIAS.get(effective_level.lower(), effective_level)
        years_out = YEARS_TO_MLB.get(lookup.lower(), 3.0)

    # --- Step 4: Compute evaluation discounts (fading with stat_confidence) ---
    raw_dev_discount = age_adjusted_discount(level, age, ovr=composite)
    raw_cert_mult = certainty_multiplier(composite, ceiling)
    scar_mult = scarcity_multiplier(
        float(ceiling), bucket=bucket,
        def_rating=def_rating, scarcity_table=scarcity_table,
    )

    # Fade prospect-style discounts as stat evidence accumulates
    effective_dev_discount = _lerp(raw_dev_discount, 1.0, sc)
    effective_cert_mult = _lerp(raw_cert_mult, 1.0, sc)

    # Option value: young prospects with significant ceiling-composite gaps
    # have upside optionality — they might develop beyond their FV projection.
    # This adds a premium that scales with youth and gap size, fading with
    # stat_confidence (established players don't get upside premium).
    # Scaled by FV: full premium at FV 55+, reduced at FV 45-50, none below 45.
    option_mult = 1.0
    if sc < 0.5 and ceiling > composite:
        _ov_fv_floor = weights.get_param("OPTION_VALUE_FV_FLOOR", OPTION_VALUE_FV_FLOOR) if weights else OPTION_VALUE_FV_FLOOR
        _ov_fv_full = weights.get_param("OPTION_VALUE_FV_FULL", OPTION_VALUE_FV_FULL) if weights else OPTION_VALUE_FV_FULL
        _ov_gap_div = weights.get_param("OPTION_VALUE_GAP_DIVISOR", OPTION_VALUE_GAP_DIVISOR) if weights else OPTION_VALUE_GAP_DIVISOR
        _ov_youth_pivot = int(weights.get_param("OPTION_VALUE_YOUTH_PIVOT", OPTION_VALUE_YOUTH_PIVOT)) if weights else OPTION_VALUE_YOUTH_PIVOT
        _ov_youth_range = weights.get_param("OPTION_VALUE_YOUTH_RANGE", OPTION_VALUE_YOUTH_RANGE) if weights else OPTION_VALUE_YOUTH_RANGE
        _ov_mult = weights.get_param("OPTION_VALUE_MULTIPLIER", OPTION_VALUE_MULTIPLIER) if weights else OPTION_VALUE_MULTIPLIER

        fv_scale = max(0.0, min(1.0, (fv_continuous - _ov_fv_floor) / (_ov_fv_full - _ov_fv_floor)))
        gap_pct = min(1.0, (ceiling - composite) / _ov_gap_div)
        youth_factor = max(0.0, min(1.0, (_ov_youth_pivot - age) / _ov_youth_range))
        option_mult = 1.0 + gap_pct * youth_factor * _ov_mult * fv_scale * (1.0 - sc * 2)

    # --- Step 5: Project year-by-year WAR and surplus ---
    rows: list[dict[str, Any]] = []
    total_surplus = 0.0
    use_known_salaries = salaries is not None and len(salaries) >= years_control

    # Development projection: for pre-peak players with room to grow,
    # project composite growth toward ceiling over years-to-peak.
    peak_age = 27.0 if bucket in ("SP", "RP") else 28.0
    years_to_peak = max(1.0, peak_age - (age + years_out))
    # Only apply development projection for players who are already
    # producing near their projection level (composite WAR >= 60% of peak WAR).
    # This prevents the projection from dragging down prospects whose composite
    # is still low but whose FV correctly encodes their expected outcome.
    has_development_room = (
        composite < ceiling
        and (age + years_out) < peak_age
        and sc > 0.1  # Need some stat evidence to justify growth projection
        and composite_war >= peak_war * 0.6  # Already producing meaningfully
    )

    for yr in range(years_control):
        ctrl_year = yr + 1
        player_age = age + years_out + yr
        time_discount = (1 - PROSPECT_DISCOUNT_RATE) ** (years_out + yr)

        # WAR projection for this year
        # Development ramp: a prospect's climb to peak production over control
        # years. P3 — dev_pace shifts WHERE on the ramp this year lands: a fast
        # developer (dev_pace>1) reaches peak sooner (effective year advanced),
        # a stalled one (dev_pace<1) later. TIMING only — the peak (ceiling) is
        # unchanged. Neutral (dev_pace=1) leaves the ramp as-is. Fades with sc.
        if dev_pace != 1.0 and sc < 0.9:
            eff_ctrl_year = 1.0 + (ctrl_year - 1.0) * dev_pace
            # interpolate the ramp at the (fractional) effective year
            lo = int(eff_ctrl_year)
            frac = eff_ctrl_year - lo
            r_lo = _UNIFIED_WAR_RAMP.get(lo, 1.0)
            r_hi = _UNIFIED_WAR_RAMP.get(lo + 1, 1.0)
            ramp = r_lo + (r_hi - r_lo) * frac
        else:
            ramp = _UNIFIED_WAR_RAMP.get(ctrl_year, 1.0)
        effective_ramp = _lerp(ramp, 1.0, sc)  # Established players skip the ramp

        # Development growth: project composite toward ceiling for pre-peak players.
        # P2: growth follows the age-based BAT development curve (prospect
        # development is bat-driven — it grows latest/most) rather than a flat
        # linear ramp. P3: the rate is scaled by dev_pace (a clamped dev_speed
        # modifier — a fast developer closes the gap sooner; TIMING only, the
        # ceiling is unchanged). Fades with stat_confidence.
        if has_development_room and sc < 0.9:
            from statsplusplus.evaluation.facet_runs import _dev_progress, DEV_BAT
            # Progress realized BY this control year's age (relative to now).
            prog_now = _dev_progress(age + years_out, DEV_BAT)
            prog_yr = _dev_progress(player_age, DEV_BAT)
            # Fraction of the REMAINING gap closed from now to this year, paced.
            remaining = max(0.0, 1.0 - prog_now)
            gained = max(0.0, prog_yr - prog_now) * dev_pace
            progress = min(1.0, (gained / remaining) if remaining > 0 else 0.0)
            projected_composite = composite + (ceiling - composite) * progress
            projected_war = peak_war_from_score(projected_composite, bucket, weights)
            # Blend development projection with base peak_war projection
            dev_weight = (1.0 - sc) * min(1.0, (ceiling - composite) / 20.0)
            year_war = _lerp(peak_war, projected_war, dev_weight)
        else:
            year_war = peak_war

        # Aging: per-facet when the run-space facet split is available (hitters),
        # else the whole-player bucket curve (pitchers / fallback). Per-facet
        # ages baserunning/defense faster than the bat (spec: per-facet-aging).
        if facet_runs and bucket not in ("SP", "RP"):
            from statsplusplus.evaluation.facet_runs import facet_aging_mult
            _age_mult = facet_aging_mult(
                player_age,
                facet_runs.get("bat_runs", 0.0),
                facet_runs.get("baserunning_runs", 0.0),
                facet_runs.get("fielding_runs", 0.0),
            )
        else:
            _age_mult = aging_mult(player_age, bucket, weights)

        war = year_war * effective_ramp * _age_mult
        war = max(0.0, war)

        # Market value (time-discounted)
        mkt_val = market_value(war, dpw, min_sal) * time_discount

        # Salary estimation
        if use_known_salaries:
            salary = salaries[yr]
        elif perpetual_arb:
            cum_war = sum(r["war"] for r in rows) + war
            salary = arb_salary_perpetual(
                int(player_age), war, dpw, min_sal,
                career_war=cum_war, model=perp_model,
            )
        elif yr < pre_arb_years:
            salary = min_sal
        else:
            # Arb salary estimation from projected WAR
            arb_yr = yr - pre_arb_years + 1
            arb_ovr = max(40, min(75, int(peak_war / 0.19 + 50)))
            if arb_yr == 1:
                salary = arb_salary(arb_ovr, bucket, 1, min_sal, min_sal)
            else:
                prior_sal = rows[-1]["salary"] if rows else min_sal
                salary = arb_salary(arb_ovr, bucket, arb_yr, prior_sal, min_sal)

        surplus = mkt_val - salary * time_discount
        total_surplus += surplus

        rows.append({
            "control_year": ctrl_year,
            "player_age": round(player_age, 1),
            "war": round(war, 2),
            "market_value": round(mkt_val),
            "salary": round(salary),
            "surplus": round(surplus),
        })

    # --- Step 6: Apply evaluation multipliers ---
    combined_mult = effective_dev_discount * effective_cert_mult * scar_mult * option_mult

    # RP surplus discount: reliever production is volatile, replaceable, and
    # has shorter peak windows than SP/hitter production. Real-baseball trade
    # markets discount RP control relative to SP/hitter control.
    # However, elite relievers (2+ WAR) retain significant value — Mason Miller
    # types with pre-arb control trade for top-10 prospect packages.
    # Scale: 0.35 for replacement-level RPs, rising to 0.65 for elite (2.5+ WAR).
    if bucket == "RP":
        _rp_base = weights.get_param("RP_DISCOUNT_BASE", RP_DISCOUNT_BASE) if weights else RP_DISCOUNT_BASE
        _rp_range = weights.get_param("RP_DISCOUNT_RANGE", RP_DISCOUNT_RANGE) if weights else RP_DISCOUNT_RANGE
        _rp_war_floor = weights.get_param("RP_DISCOUNT_WAR_FLOOR", RP_DISCOUNT_WAR_FLOOR) if weights else RP_DISCOUNT_WAR_FLOOR
        _rp_war_ceil = weights.get_param("RP_DISCOUNT_WAR_CEILING", RP_DISCOUNT_WAR_CEILING) if weights else RP_DISCOUNT_WAR_CEILING
        rp_discount = _rp_base + _rp_range * min(1.0, max(0.0, (peak_war - _rp_war_floor) / (_rp_war_ceil - _rp_war_floor)))
        combined_mult *= rp_discount

    final_surplus = max(0, round(total_surplus * combined_mult))

    # Apply multipliers to per-year breakdown for display
    for r in rows:
        r["surplus"] = round(r["surplus"] * combined_mult)

    surplus_yr1 = rows[0]["surplus"] if rows else 0

    return {
        "stat_confidence": round(sc, 3),
        "tool_war": round(tool_war, 2),
        "stat_war": round(stat_war, 2) if stat_war is not None else None,
        "peak_war": round(peak_war, 2),
        "surplus": final_surplus,
        "surplus_yr1": surplus_yr1,
        "breakdown": rows,
        "dev_discount": round(effective_dev_discount, 3),
        "certainty_mult": round(effective_cert_mult, 3),
        "scarcity_mult": round(scar_mult, 3),
        "years_control": years_control,
        "years_to_mlb": round(years_out, 1),
    }


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _lerp(a: float, b: float, t: float) -> float:
    """Linear interpolation from a to b by factor t (0=a, 1=b)."""
    return a + (b - a) * t
