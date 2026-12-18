"""Home park fit — how well a player's skill profile matches this league's
home park factors.

Pure functions. No DB access — league_dir is only used to locate the static
park_factors.json config, never queried.

Public API:
    load_park_factors(league_dir) -> dict | None
    compute_batter_park_fit(tools, bats, weights, park) -> int
    compute_pitcher_park_fit_from_stats(gb_pct, k_pct, bb_pct, lg_gb_pct, lg_k_pct, lg_bb_pct, park) -> int
    compute_pitcher_park_fit_from_tools(tools, park) -> int
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Optional


def load_park_factors(league_dir: Path) -> Optional[dict]:
    """Load this league's static park_factors.json, or None if not configured."""
    path = Path(league_dir) / "config" / "park_factors.json"
    if not path.exists():
        return None
    try:
        return json.loads(path.read_text())
    except (json.JSONDecodeError, OSError):
        return None


def _clamp100(v: float) -> int:
    return int(max(-100, min(100, round(v))))


def describe_home_park_effects(park: Optional[dict], bats: Optional[str] = None,
                               *, is_pitcher: bool = False) -> Optional[dict]:
    """Expose configured event factors, without inventing a WAR/$ conversion.

    Factors describe home games versus a neutral park, not a player's total
    production. Switch hitters retain both splits: their actual batting-side
    exposure is unknown. Pitchers use the park-wide factor, not their own arm
    hand (the split factors refer to the opposing batter's hand).
    """
    if not park:
        return None
    hand = (bats or '').upper()
    sides = ('l', 'r') if hand == 'S' and not is_pitcher else (
        (hand.lower(),) if hand in ('L', 'R') and not is_pitcher else ('',))

    def delta(key, side=''):
        value = park.get(f'{key}_{side}', park.get(key)) if side else park.get(key)
        return (float(value) - 1) * 100 if value is not None else None

    def fmt(value):
        return ('+' if value > 0 else '−' if value < 0 else '') + f'{abs(value):.1f}%'

    hr = [delta('hr', side) for side in sides]
    known = [v for v in hr if v is not None]
    if not known:
        return None
    if len(sides) == 2:
        label = ' / '.join(f'{side.upper()} {fmt(v) if v is not None else "—"}'
                           for side, v in zip(sides, hr))
    else:
        label = ('allowed ' if is_pitcher else '') + fmt(known[0])
    # Mixed switch-hitter effects have no single favorable direction or sort
    # value unless actual batting-side usage is known.
    benefit = [-v if is_pitcher else v for v in known]
    direction = ('pos' if all(v > 0 for v in benefit) else
                 'neg' if all(v < 0 for v in benefit) else '')
    details = []
    for side in sides:
        parts = []
        for key, name in [('avg', 'AVG'), ('hr', 'HR'), ('doubles', '2B'), ('triples', '3B')]:
            value = delta(key, side if key in ('avg', 'hr') else '')
            if value is not None:
                parts.append(f'{name} {fmt(value)}')
        details.append((f'{side.upper()}HB: ' if side else '') + ', '.join(parts))
    explanation = ('Park-wide factors for opposing hitters; batter-handedness mix is unknown. '
                   if is_pitcher else 'Both batting sides shown; actual switch-hitter usage is unknown. '
                   if hand == 'S' else 'Park-wide factors; batting hand is unknown. '
                   if hand not in ('L', 'R') else '')
    return {
        'label': label, 'hr_pct': known[0] if len(sides) == 1 else None,
        'class': direction,
        'tooltip': (f'{park.get("park", "Home park")}: ' + '; '.join(details) + '. '
                    + explanation + 'Home games versus a neutral park only; not a season-wide '
                    'production, defensive-value, WAR or surplus adjustment. No extra dollar '
                    'value has been added to Surplus or Profit/Loss.'),
    }


# ---------------------------------------------------------------------------
# Batters
# ---------------------------------------------------------------------------

def _batter_park_raw(
    tools: dict[str, float | int | None],
    bats: Optional[str],
    weights: dict[str, float],
    park: dict,
) -> Optional[tuple[float, float]]:
    """Shared setup for both batter park functions below: resolves
    handedness-split factors, matches them against available tools/weights,
    and returns (raw, max_possible) — see compute_batter_park_fit() for what
    each represents. None if there's not enough tool data to score.
    """
    if not park:
        return None

    bats = (bats or "").upper()
    if bats == "L":
        avg_pf, hr_pf = park.get("avg_l", park["avg"]), park.get("hr_l", park["hr"])
    elif bats == "R":
        avg_pf, hr_pf = park.get("avg_r", park["avg"]), park.get("hr_r", park["hr"])
    elif bats == "S":
        avg_pf = (park.get("avg_l", park["avg"]) + park.get("avg_r", park["avg"])) / 2
        hr_pf = (park.get("hr_l", park["hr"]) + park.get("hr_r", park["hr"])) / 2
    else:
        avg_pf, hr_pf = park["avg"], park["hr"]

    gap_pf = (park["doubles"] + park["triples"]) / 2

    categories = [
        ("contact", avg_pf),
        ("gap", gap_pf),
        ("power", hr_pf),
    ]
    available = [(tools.get(k), pf, weights.get(k, 0.0)) for k, pf in categories]
    available = [(v, pf, w) for v, pf, w in available if v is not None and w > 0]
    if not available:
        return None

    total_w = sum(w for _, _, w in available)
    raw = sum((v - 50.0) * (pf - 1.0) * (w / total_w) for v, pf, w in available)
    max_possible = sum(30.0 * abs(pf - 1.0) * (w / total_w) for _, pf, w in available)
    return raw, max_possible


def compute_batter_park_fit(
    tools: dict[str, float | int | None],
    bats: Optional[str],
    weights: dict[str, float],
    park: dict,
) -> Optional[int]:
    """-100 to 100: how well a batter's Contact/Gap/Power tools match this
    park's AVG/2B+3B/HR factors.

    AVG and HR factors are handedness-split in the source data (a lefty and
    a righty can see very different park effects in the same park) — uses
    the batter's own bats hand when known, averages the L/R splits for
    switch hitters, falls back to the park-wide figure otherwise.

    Eye (walks) has no matching category here — this league's park factor
    data has no walk factor, only AVG/HR/2B/3B/overall-runs, so forcing a
    walk-fit number would be inventing a signal that isn't in the data.
    Excluded rather than approximated.

    Args:
        tools: Hitter tool ratings on the 20-80 canonical scale (contact,
            gap, power, ...). Same dict already used for composite.
        bats: 'L', 'R', 'S' (switch), or None.
        weights: This bucket's hitter weight profile (contact/gap/power/...)
            — same weights already driving composite, so "how much this
            tool matters" stays consistent across the whole app.
        park: Park factors dict from load_park_factors().

    Returns:
        Integer -100..100, or None if there's not enough tool data to score.
        This is a RELATIVE/comparative score (100 = the best any player's
        profile could possibly do in this park) — not a dollar or % figure.
        This score is not calibrated to production, WAR or dollars.
    """
    result = _batter_park_raw(tools, bats, weights, park)
    if result is None:
        return None
    raw, max_possible = result
    if max_possible <= 0:
        return 0
    return _clamp100(100.0 * raw / max_possible)


def compute_batter_park_value_pct(
    tools: dict[str, float | int | None],
    bats: Optional[str],
    weights: dict[str, float],
    park: dict,
) -> Optional[float]:
    """Legacy uncalibrated fit index (raw / 30), NOT a production percentage.

    Relative to grade-50 tools, not a neutral-park event projection. It omits
    home/away exposure and has not been calibrated to runs or WAR. Never
    multiply this index by net surplus or label the result added dollar value.
    Use describe_home_park_effects for interpretable configured event factors."""
    result = _batter_park_raw(tools, bats, weights, park)
    if result is None:
        return None
    raw, _ = result
    return raw / 30.0


# ---------------------------------------------------------------------------
# Pitchers
# ---------------------------------------------------------------------------

def _pitcher_park_raw_from_stats(
    gb_pct: float, k_pct: float, bb_pct: float,
    lg_gb_pct: float, lg_k_pct: float, lg_bb_pct: float,
    park: dict,
) -> Optional[tuple[float, float]]:
    """Shared setup for both stats-based pitcher park functions — see
    compute_pitcher_park_fit_from_stats() for what raw/max_possible mean.
    """
    if not park:
        return None

    gb_dev = gb_pct - lg_gb_pct
    bb_dev = bb_pct - lg_bb_pct
    k_dev = k_pct - lg_k_pct

    hr_dev = park["hr"] - 1.0
    overall_dev = park["overall"] - 1.0

    gb_term = gb_dev * hr_dev
    bb_term = -bb_dev * overall_dev

    # Dampen up to 40% for a pitcher striking out well above league average;
    # no bonus for below-average K% (absence of whiffs doesn't add park
    # exposure beyond what GB/BB already capture).
    k_dampen = max(0.0, min(0.4, k_dev * 2.0))
    raw = (gb_term + bb_term) * (1.0 - k_dampen)
    max_possible = 0.20 * (abs(hr_dev) + abs(overall_dev))
    return raw, max_possible


def compute_pitcher_park_fit_from_stats(
    gb_pct: float, k_pct: float, bb_pct: float,
    lg_gb_pct: float, lg_k_pct: float, lg_bb_pct: float,
    park: dict,
) -> Optional[int]:
    """-100 to 100, from real observed GB%/K%/BB% (preferred over scouting
    tools whenever a pitcher has a meaningful innings sample — see the
    BF/IP threshold in the caller).

    Two directional effects, plus a strikeout dampener:
      - Groundball tendency vs the park's HR factor: a groundball-heavy
        pitcher is specifically protected from a homer-friendly park (fly
        balls are what leave the yard, not grounders) — above-average GB%
        in an above-average HR park is a good fit.
      - Walk rate vs the park's overall run factor: more walks means more
        baserunners exposed to however much damage this park adds on balls
        in play — below-average BB% in a hitter-friendly park is a good
        fit; above-average BB% there is a bad one (this was the user's own
        stated intuition).
      - Strikeout rate doesn't get its own directional term — a strikeout
        bypasses the park entirely, so it doesn't specifically reward or
        punish a park's tendencies. Instead it dampens the other two terms:
        elite-K pitchers are less exposed to park effects generally (fewer
        balls in play means less at stake either way), so their score
        compresses toward neutral as K% rises above league average.

    Returns a RELATIVE/comparative score (100 = one full standard "extreme"
    GB/BB profile, fully aligned with this park's largest factor) — not a
    dollar or percentage figure. It measures profile alignment, not absolute benefit.
    """
    result = _pitcher_park_raw_from_stats(gb_pct, k_pct, bb_pct, lg_gb_pct, lg_k_pct, lg_bb_pct, park)
    if result is None:
        return None
    raw, max_possible = result
    if max_possible <= 0:
        return 0
    return _clamp100(100.0 * raw / max_possible)


def compute_pitcher_park_value_pct_from_stats(
    gb_pct: float, k_pct: float, bb_pct: float,
    lg_gb_pct: float, lg_k_pct: float, lg_bb_pct: float,
    park: dict,
) -> Optional[float]:
    """Legacy uncalibrated observed-profile index (raw / .20).

    Not a measured percentage of production, WAR or value. Do not multiply
    net surplus by this index. Retained for import compatibility only."""
    result = _pitcher_park_raw_from_stats(gb_pct, k_pct, bb_pct, lg_gb_pct, lg_k_pct, lg_bb_pct, park)
    if result is None:
        return None
    raw, _ = result
    return raw / 0.20


def _pitcher_park_raw_from_tools(
    tools: dict[str, float | int | None],
    park: dict,
) -> Optional[tuple[float, float]]:
    """Shared setup for both tools-based pitcher park functions — see
    compute_pitcher_park_fit_from_tools() for what raw/max_possible mean.
    """
    if not park:
        return None
    mov = tools.get("movement")
    ctrl = tools.get("control")
    if mov is None and ctrl is None:
        return None

    hr_dev = park["hr"] - 1.0
    overall_dev = park["overall"] - 1.0

    terms, max_terms = [], []
    if mov is not None:
        terms.append((mov - 50.0) * hr_dev)
        max_terms.append(30.0 * abs(hr_dev))
    if ctrl is not None:
        terms.append((ctrl - 50.0) * overall_dev)
        max_terms.append(30.0 * abs(overall_dev))

    raw = sum(terms) / len(terms)
    max_possible = sum(max_terms) / len(max_terms) if max_terms else 0
    return raw, max_possible


def compute_pitcher_park_fit_from_tools(
    tools: dict[str, float | int | None],
    park: dict,
) -> Optional[int]:
    """-100 to 100, scouting-tool fallback for pitchers with no real innings
    sample (a fresh upload, an amateur, a rookie) — Custom Upload always
    uses this path since an uploaded roster CSV has no game logs at all.

    Movement is a rough run-prevention proxy, NOT measured groundball tendency
    (OOTP Movement combines HR avoidance and pitcher BABIP). Control
    stands in for command/walk avoidance, matched against the same park
    factors compute_pitcher_park_fit_from_stats() uses. No Stuff/strikeout
    term — without a real K rate there's nothing to dampen with, so Stuff
    is left out rather than guessed at.

    Returns a rough RELATIVE/comparative score, not a production, WAR or dollar estimate.
    """
    result = _pitcher_park_raw_from_tools(tools, park)
    if result is None:
        return None
    raw, max_possible = result
    if max_possible <= 0:
        return 0
    return _clamp100(100.0 * raw / max_possible)


def compute_pitcher_park_value_pct_from_tools(
    tools: dict[str, float | int | None],
    park: dict,
) -> Optional[float]:
    """Legacy uncalibrated scouting-profile index (raw / 30).

    Movement/Control are rough fit proxies, not event rates. This index is
    not a WAR or surplus percentage and must not be converted to dollars."""
    result = _pitcher_park_raw_from_tools(tools, park)
    if result is None:
        return None
    raw, _ = result
    return raw / 30.0
