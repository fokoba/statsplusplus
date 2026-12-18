"""
war_pace.py — Current-season WAR pace and "on pace for a historic season" tag.

2026-09-30: built after the user flagged two PPL hitters (Danny Lacefield,
Mark Joseph) on pace for 9.4/9.2 WAR. Prorates a player's actual
current-season WAR to a full-season equivalent, using the league's real
games_per_season (not a blind 162 — see league_config.games_per_season).

Usage:
  python3 scripts/war_pace.py <player_id>
"""

import os, sqlite3, sys
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from statsplusplus.config.league_context import get_league_dir, get_active_league_slug
from statsplusplus.config.league_config import games_per_season as _games_per_season_pkg
from statsplusplus.data.db import get_connection
from statsplusplus.evaluation.war import (
    war_pace as _war_pace_pkg, injury_adjusted_pace as _injury_pace_pkg, HISTORIC_PACE_WAR, MIN_PACE_SAMPLE_G, MIN_PACE_SAMPLE_IP,
    pace_tier as _pace_tier_pkg, pace_confidence as _pace_confidence_pkg,
)

_PITCHER_ROLES = (11, 12, 13)


def _tier_fields(pace_war):
    css, label = _pace_tier_pkg(pace_war)
    return {"pace_tier": css, "pace_tier_label": label}


def _min_sample_for(bucket):
    return MIN_PACE_SAMPLE_IP if bucket in ("SP", "RP") else MIN_PACE_SAMPLE_G


def _bucket_for(pos, role):
    """Coarse SP/RP-vs-hitter split — the pace calc only needs to pick the
    right full-season denominator (games vs. IP, SP vs. RP target), not the
    fine fielding bucket contract_value.py uses elsewhere."""
    if role in _PITCHER_ROLES:
        return "RP" if role in (12, 13) else "SP"
    return "HIT"


def _current_mlb_team(conn, player_id):
    """The MLB club a player currently belongs to (his org's parent club when
    optioned). Pace is measured on this team only: a traded player's earlier
    stint came in a different run environment/role and shouldn't set the
    pace for his new team."""
    r = conn.execute(
        "SELECT COALESCE(NULLIF(parent_team_id, 0), team_id) AS tid FROM players WHERE player_id=?",
        (player_id,),
    ).fetchone()
    return r["tid"] if r else None


def _games_available(conn, player_id, team_id, gps, year=None):
    """Regular-season games this player can still play, or None if he is healthy
    (or the schedule position is unknown) so the plain pace applies.

    Injured players: remaining team games minus the days left on the injury
    (about one game per day). An unknown length (the game reports 1000) is
    treated as out for the rest of the schedule."""
    try:
        inj = conn.execute(
            "SELECT injury_is_injured, injury_left FROM players WHERE player_id=?", (player_id,)
        ).fetchone()
    except sqlite3.OperationalError:      # schema without injury columns
        return None
    if not inj or not inj["injury_is_injured"]:
        return None
    return _remaining_available(conn, team_id, gps, inj["injury_left"], year)


def _team_games(conn, team_id, year=None):
    """Regular-season games the team has played in `year` (the stats
    season). Counted from the game log, because the standings table resets
    to 0-0 once the league rolls over to the next season, which would make a
    finished season look unstarted. Falls back to standings without a year."""
    if year is not None:
        try:
            r = conn.execute(
                "SELECT COUNT(*) FROM games WHERE played=1 AND game_type=0 AND date LIKE ? "
                "AND (home_team=? OR away_team=?)", (f"{year}%", team_id, team_id)).fetchone()
            if r and r[0]:
                return r[0]
        except sqlite3.OperationalError:
            pass
    try:
        r = conn.execute("SELECT COALESCE(w,0)+COALESCE(l,0)+COALESCE(t,0) AS g FROM standings WHERE team_id=?",
                         (team_id,)).fetchone()
    except sqlite3.OperationalError:
        return None
    return r["g"] if r and r["g"] else None


# Rainouts at season's end aren't made up, so a club can finish a few short.
_RAINOUT_SLACK = 3


def _season_done(conn, team_id, gps, year=None):
    """True once the team's regular season is over: it is within the rainout
    slack of a full schedule and the league's leaders have played all of theirs.
    Also true when the stats season is older than the league's current game
    year (the league has already rolled over)."""
    if year is not None:
        try:
            cur = conn.execute("SELECT MAX(substr(date,1,4)) FROM games WHERE played=1").fetchone()[0]
            if cur and int(cur) > int(year):
                return True
        except (sqlite3.OperationalError, ValueError):
            pass
    played = _team_games(conn, team_id, year)
    if played is None or played < gps - _RAINOUT_SLACK:
        return False
    top = None
    if year is not None:
        try:
            top = conn.execute(
                "SELECT MAX(c) FROM (SELECT t, COUNT(*) c FROM ("
                "SELECT home_team t FROM games WHERE played=1 AND game_type=0 AND date LIKE ? "
                "UNION ALL SELECT away_team FROM games WHERE played=1 AND game_type=0 AND date LIKE ?"
                ") GROUP BY t)", (f"{year}%", f"{year}%")).fetchone()[0]
        except sqlite3.OperationalError:
            top = None
    if top is None:
        try:
            top = conn.execute("SELECT MAX(COALESCE(w,0)+COALESCE(l,0)+COALESCE(t,0)) FROM standings").fetchone()[0]
        except sqlite3.OperationalError:
            top = None
    return played >= gps or (top or 0) >= gps


def _remaining_available(conn, team_id, gps, injury_left, year=None):
    played = _team_games(conn, team_id, year)
    if played is None:
        return None
    remaining = max(0, gps - played)
    if injury_left is None or injury_left <= 0 or injury_left >= 1000:
        return 0.0                      # unknown length: out for the rest of the year
    return max(0.0, remaining - float(injury_left))


def get_war_pace(player_id, league_dir=None, conn=None):
    """Current-season WAR pace for one player, or None if no current-season
    MLB sample exists or the sample is below the minimum-trust threshold.

    Returns a dict: {war_to_date, sample, sample_unit, pace_war, is_historic,
    games_per_season, year} or None.
    """
    league_dir = league_dir or get_league_dir(get_active_league_slug())
    own_conn = conn is None
    conn = conn or get_connection(league_dir)
    try:
        row = conn.execute(
            "SELECT pos, role FROM players WHERE player_id=?", (player_id,)
        ).fetchone()
        if not row:
            return None
        bucket = _bucket_for(row["pos"], row["role"])
        gps = _games_per_season_pkg(league_dir)

        if bucket in ("SP", "RP"):
            cy = conn.execute("SELECT MAX(year) FROM mlb_pitching_stats").fetchone()[0]
            if cy is None:
                return None
            s = conn.execute(
                "SELECT SUM(ip) AS ip, SUM(war) AS war FROM mlb_pitching_stats "
                "WHERE player_id=? AND year=? AND split_id=1 AND team_id=?",
                (player_id, cy, _current_mlb_team(conn, player_id)),
            ).fetchone()
            if not s or s["ip"] is None or s["ip"] < MIN_PACE_SAMPLE_IP:
                return None
            sample, unit = s["ip"], "IP"
        else:
            cy = conn.execute("SELECT MAX(year) FROM mlb_batting_stats").fetchone()[0]
            if cy is None:
                return None
            s = conn.execute(
                "SELECT SUM(g) AS g, SUM(war) AS war FROM mlb_batting_stats "
                "WHERE player_id=? AND year=? AND split_id=1 AND team_id=?",
                (player_id, cy, _current_mlb_team(conn, player_id)),
            ).fetchone()
            if not s or s["g"] is None or s["g"] < MIN_PACE_SAMPLE_G:
                return None
            sample, unit = s["g"], "G"

        if s["war"] is None:
            return None
        tid = _current_mlb_team(conn, player_id)
        team_games = _team_games(conn, tid, cy) if bucket in ("SP", "RP") else None
        pace = _war_pace_pkg(float(s["war"]), float(sample), bucket, games_per_season=gps,
                             team_games_played=team_games)
        if pace is None:
            return None
        injured_note = None
        done = _season_done(conn, tid, gps, cy)
        avail = None if done else _games_available(conn, player_id, tid, gps, cy)
        if done:
            pace, injured_note = round(float(s["war"]), 2), "final - regular season complete"
        elif avail is not None:
            pace = _injury_pace_pkg(float(s["war"]), float(sample), bucket, gps, avail,
                                   team_games_played=team_games)
            injured_note = "injured - projected from games he can still play"
        return {
            "pace_note": injured_note,
            "war_to_date": round(float(s["war"]), 2),
            "sample": sample,
            "sample_unit": unit,
            "pace_war": pace,
            "is_historic": pace >= HISTORIC_PACE_WAR,
            "games_per_season": gps,
            "team_games_played": team_games,
            "year": cy,
            "pace_confidence": _pace_confidence_pkg(float(sample), _min_sample_for(bucket)),
            **_tier_fields(pace),
        }
    finally:
        if own_conn:
            conn.close()


def get_all_war_paces(league_dir=None, conn=None):
    """Bulk version — {player_id: pace_dict} for every MLB player in the
    league with a current-season sample above the trust threshold. Used by
    the All Minor Leagues (40-man) page and any other multi-player list
    that needs the historic-pace tag without one query per player."""
    league_dir = league_dir or get_league_dir(get_active_league_slug())
    own_conn = conn is None
    conn = conn or get_connection(league_dir)
    try:
        gps = _games_per_season_pkg(league_dir)
        out = {}
        try:
            injured = {r["player_id"]: r["injury_left"] for r in conn.execute(
                "SELECT player_id, injury_is_injured, injury_left FROM players WHERE injury_is_injured=1").fetchall()}
        except sqlite3.OperationalError:  # schema without injury columns
            injured = {}
        team_of = {r["player_id"]: r["tid"] for r in conn.execute(
            "SELECT player_id, COALESCE(NULLIF(parent_team_id,0), team_id) AS tid FROM players").fetchall()}
        done = {}
        games_played = {}

        def _played(pid, year):
            key = (team_of.get(pid), year)
            if key not in games_played:
                games_played[key] = _team_games(conn, key[0], year)
            return games_played[key]

        def _adj(pid, war, sample, bucket, pace, year=None):
            tid = team_of.get(pid)
            if (tid, year) not in done:
                done[(tid, year)] = _season_done(conn, tid, gps, year)
            if done[(tid, year)]:
                return round(war, 2), "final - regular season complete"
            if pid not in injured:
                return pace, None
            avail = _remaining_available(conn, team_of.get(pid), gps, injured[pid], year)
            if avail is None:
                return pace, None
            adjusted = _injury_pace_pkg(war, sample, bucket, gps, avail,
                                        team_games_played=_played(pid, year) if bucket in ("SP", "RP") else None)
            return (adjusted if adjusted is not None else pace), "injured - projected from games he can still play"

        cy_h = conn.execute("SELECT MAX(year) FROM mlb_batting_stats").fetchone()[0]
        if cy_h is not None:
            rows = conn.execute(
                "SELECT s.player_id, SUM(s.g) AS g, SUM(s.war) AS war "
                "FROM mlb_batting_stats s JOIN players p ON p.player_id = s.player_id "
                "WHERE s.year=? AND s.split_id=1 AND s.war IS NOT NULL "
                "  AND COALESCE(p.role,0) NOT IN (11,12,13) "
                "  AND s.team_id = COALESCE(NULLIF(p.parent_team_id, 0), p.team_id) "
                "GROUP BY s.player_id HAVING SUM(s.g) >= ?",
                (cy_h, MIN_PACE_SAMPLE_G),
            ).fetchall()
            for r in rows:
                pace = _war_pace_pkg(float(r["war"]), float(r["g"]), "HIT", games_per_season=gps)
                if pace is None:
                    continue
                pace, _note = _adj(r["player_id"], float(r["war"]), float(r["g"]), "HIT", pace, cy_h)
                out[r["player_id"]] = {
                    "pace_note": _note,
                    "war_to_date": round(float(r["war"]), 2), "sample": r["g"], "sample_unit": "G",
                    "pace_war": pace, "is_historic": pace >= HISTORIC_PACE_WAR,
                    "games_per_season": gps, "year": cy_h,
                    "pace_confidence": _pace_confidence_pkg(float(r["g"]), MIN_PACE_SAMPLE_G),
                    **_tier_fields(pace),
                }

        cy_p = conn.execute("SELECT MAX(year) FROM mlb_pitching_stats").fetchone()[0]
        if cy_p is not None:
            role_map = dict(conn.execute("SELECT player_id, role FROM players").fetchall())
            rows = conn.execute(
                "SELECT s.player_id, SUM(s.ip) AS ip, SUM(s.war) AS war "
                "FROM mlb_pitching_stats s JOIN players p ON p.player_id = s.player_id "
                "WHERE s.year=? AND s.split_id=1 AND s.war IS NOT NULL "
                "  AND s.team_id = COALESCE(NULLIF(p.parent_team_id, 0), p.team_id) "
                "GROUP BY s.player_id HAVING SUM(s.ip) >= ?",
                (cy_p, MIN_PACE_SAMPLE_IP),
            ).fetchall()
            for r in rows:
                bucket = "RP" if role_map.get(r["player_id"]) in (12, 13) else "SP"
                team_games = _played(r["player_id"], cy_p)
                pace = _war_pace_pkg(float(r["war"]), float(r["ip"]), bucket, games_per_season=gps,
                                     team_games_played=team_games)
                if pace is None:
                    continue
                pace, _note = _adj(r["player_id"], float(r["war"]), float(r["ip"]), bucket, pace, cy_p)
                out[r["player_id"]] = {
                    "pace_note": _note,
                    "war_to_date": round(float(r["war"]), 2), "sample": r["ip"], "sample_unit": "IP",
                    "pace_war": pace, "is_historic": pace >= HISTORIC_PACE_WAR,
                    "games_per_season": gps, "year": cy_p,
                    "team_games_played": team_games,
                    "pace_confidence": _pace_confidence_pkg(float(r["ip"]), MIN_PACE_SAMPLE_IP),
                    **_tier_fields(pace),
                }

        return out
    finally:
        if own_conn:
            conn.close()


def get_all_teams_combined_pace(league_dir=None, conn=None):
    """{team_id: {combined_pace, n_qualifying}} — sum of pace_war across
    each team's qualifying active (MLB-level) roster players. Powers the
    team-vs-team combined-pace comparison box on the team page. A team with
    no qualifying players is simply absent from the returned dict (0
    combined pace, not a meaningful comparison point)."""
    league_dir = league_dir or get_league_dir(get_active_league_slug())
    own_conn = conn is None
    conn = conn or get_connection(league_dir)
    try:
        paces = get_all_war_paces(league_dir=league_dir, conn=conn)
        if not paces:
            return {}
        pid_qs = ",".join("?" * len(paces))
        rows = conn.execute(
            f"SELECT player_id, team_id FROM players WHERE level='1' AND player_id IN ({pid_qs})",
            list(paces.keys()),
        ).fetchall()
        out = {}
        for r in rows:
            tid = r["team_id"]
            if not tid:
                continue
            pace = paces[r["player_id"]]["pace_war"]
            entry = out.setdefault(tid, {"combined_pace": 0.0, "n_qualifying": 0})
            entry["combined_pace"] = round(entry["combined_pace"] + pace, 2)
            entry["n_qualifying"] += 1
        return out
    finally:
        if own_conn:
            conn.close()


def get_team_combined_pace(team_id, league_dir=None, conn=None):
    """Single-team convenience wrapper around get_all_teams_combined_pace."""
    return get_all_teams_combined_pace(league_dir=league_dir, conn=conn).get(
        team_id, {"combined_pace": 0.0, "n_qualifying": 0}
    )


if __name__ == "__main__":
    import json
    pid = int(sys.argv[1])
    print(json.dumps(get_war_pace(pid), indent=2))
