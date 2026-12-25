"""Derived evaluation context for roster transitions; source status is preserved."""
from __future__ import annotations

import sqlite3


def first_season_draft_signing(*, level, draft_year, season_year, active,
                               major_contract, service_years, service_days) -> bool:
    """Keep first-season placements separate from demonstrated advancement.

    A new minor-league contract and assignment do not establish proximity to
    MLB. Use the draft model's current-tool readiness estimate for the rest of
    that draft season. Actual roster levels and performance records survive;
    subsequent seasons retain the normal level/performance evaluation.
    """
    return (str(level).lower() in (
                "2", "3", "4", "5", "6", "8",
                "aaa", "aa", "a", "a-short", "a-", "b", "c", "r", "rookie", "intl")
            and draft_year == season_year and season_year is not None
            and active is False and major_contract is False
            and service_years == 0 and service_days == 0)


def draft_valuation_ids(conn: sqlite3.Connection, season_year: int) -> set[int]:
    """New signings use the same readiness basis before and after placement."""
    result = pending_draft_assignment_ids(conn, season_year)
    required = {"player_id", "level", "draft_year", "is_active",
                "mlb_service_years", "mlb_service_days"}
    if not required <= {r[1] for r in conn.execute("PRAGMA table_info(players)")}:
        return result
    if not {"player_id", "is_major"} <= {r[1] for r in conn.execute("PRAGMA table_info(contracts)")}:
        return result
    rows = conn.execute("""
        SELECT p.player_id FROM players p JOIN contracts c USING(player_id)
        WHERE p.level IN ('2','3','4','5','6','8') AND p.draft_year=?
          AND p.is_active=0 AND c.is_major=0
          AND p.mlb_service_years=0 AND p.mlb_service_days=0
          AND NOT EXISTS (SELECT 1 FROM mlb_batting_stats b WHERE b.player_id=p.player_id
                          AND b.split_id=1 AND (b.ab>0 OR b.pa>0))
          AND NOT EXISTS (SELECT 1 FROM mlb_pitching_stats b WHERE b.player_id=p.player_id
                          AND b.split_id=1 AND b.ip>0)
    """, (season_year,))
    result.update(r[0] for r in rows)
    return result


def awaiting_draft_assignment(*, level, draft_year, season_year, active, dfa,
                              major_contract, service_years, service_days) -> bool:
    """Require explicit evidence of a new, inactive minor-league signing."""
    return (str(level).lower() in ("1", "mlb")
            and draft_year == season_year and season_year is not None
            and active is False and dfa is True and major_contract is False
            and service_years == 0 and service_days == 0)


def pending_draft_assignment_ids(conn: sqlite3.Connection, season_year: int,
                                 player_id: int | None = None) -> set[int]:
    required = {"player_id", "level", "draft_year", "is_active", "designated_for_assignment",
                "mlb_service_years", "mlb_service_days"}
    if not required <= {r[1] for r in conn.execute("PRAGMA table_info(players)")}:
        return set()
    if not {"player_id", "is_major"} <= {r[1] for r in conn.execute("PRAGMA table_info(contracts)")}:
        return set()
    params = [season_year]
    extra = ""
    if player_id is not None:
        extra = " AND p.player_id=?"
        params.append(player_id)
    rows = conn.execute(f"""
        SELECT p.player_id FROM players p JOIN contracts c USING(player_id)
        WHERE p.level='1' AND p.draft_year=? AND p.is_active=0
          AND p.designated_for_assignment=1 AND c.is_major=0
          AND p.mlb_service_years=0 AND p.mlb_service_days=0 {extra}
          AND NOT EXISTS (SELECT 1 FROM mlb_batting_stats b WHERE b.player_id=p.player_id
                          AND b.split_id=1 AND (b.ab>0 OR b.pa>0))
          AND NOT EXISTS (SELECT 1 FROM mlb_pitching_stats b WHERE b.player_id=p.player_id
                          AND b.split_id=1 AND b.ip>0)
    """, params)
    return {r[0] for r in rows}
