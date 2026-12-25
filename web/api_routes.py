"""API routes — AJAX endpoints, CSV export, refresh trigger.

Blueprint: api_bp
Prefix: none (routes are /api/*, /refresh, /refresh/status)
"""

import os
import subprocess
import sys
import threading
from pathlib import Path

from flask import Blueprint, g, jsonify, request, send_from_directory, session

from statsplusplus.config.league_context import (
    atomic_write_text,
    APP_CONFIG_PATH,
    get_statsplus_cookie,
    set_statsplus_cookie,
    get_statsplus_token,
    set_statsplus_token,
)
from statsplusplus.utils.logging import get_logger

api_bp = Blueprint("api", __name__)
log = get_logger("web.api")

_refresh_lock = threading.Lock()
_refresh_status = {"running": False, "result": None, "message": ""}


@api_bp.route("/api/team/<int:tid>/war-projections", methods=["POST"])
def team_war_projections(tid):
    """Preview or save the league-scoped 1955 Philadelphia workload plan."""
    from war_projection_queries import build_projection, save_overrides, validate_overrides
    cfg = _get_cfg()
    if cfg.league_dir.name.lower() != "ppl" or tid != 6:
        return jsonify({"ok": False, "error": "Projection plan unavailable for this team"}), 404
    body = request.get_json(silent=True) or {}
    if body.get("action") not in ("preview", "save"):
        return jsonify({"ok": False, "error": "Invalid action"}), 400
    try:
        cleaned = validate_overrides(body.get("overrides", {}))
        if body["action"] == "save":
            cleaned = save_overrides(cfg.league_dir, cleaned)
        return jsonify({"ok": True, "projection": build_projection(tid, cleaned)})
    except ValueError as exc:
        return jsonify({"ok": False, "error": str(exc)}), 400


def _get_cfg():
    """Get config from request context or fallback."""
    if hasattr(g, "league_config"):
        return g.league_config
    from statsplusplus.config.league_config import LeagueConfig; config = LeagueConfig()
    return config


# ── Simple data endpoints ──

@api_bp.route("/api/draft-model-comparison", methods=["POST"])
def draft_model_comparison():
    """Poll an independent comparison after scouting inputs change."""
    from web_league_context import get_db
    from draft_model_comparison import load_comparison
    body=request.get_json(silent=True) or {}
    ids=body.get('pids',[])
    if not isinstance(ids,list) or not ids or len(ids)>5000 or any(type(x) is not int or x<=0 for x in ids):
        return jsonify({'error':'Invalid draft player IDs'}),400
    return jsonify(load_comparison(get_db(),_get_cfg().league_dir,sorted(set(ids))))


@api_bp.route("/api/team/<int:tid>/coaching-signings", methods=["GET", "POST"])
def coaching_signings(tid):
    from coaching_signings import get_checklist, save_check
    cfg = _get_cfg()
    if Path(cfg.league_dir).name.lower() != "ppl" or tid != 6:
        return jsonify({"ok": False, "error": "Coaching checklist unavailable for this team"}), 404
    try:
        if request.method == "POST":
            result = save_check(cfg.league_dir, tid, request.get_json(silent=True))
            return jsonify({"ok": True, **result})
        response = jsonify({"ok": True, "checklist": get_checklist(cfg.league_dir, tid)})
        response.headers["Cache-Control"] = "no-store"
        return response
    except ValueError as exc:
        return jsonify({"ok": False, "error": str(exc)}), 400
    except OSError:
        log.exception("Unable to save or load coaching checklist")
        return jsonify({"ok": False, "error": "Unable to save or load the checklist. Please try again."}), 500


@api_bp.route("/api/toggle-offseason", methods=["POST"])
def toggle_offseason():
    """Flip the manual Offseason-mode flag for the active league.

    Stored in the league's state.json (writable, league-scoped). Phase A uses a
    manual toggle; auto-detection is future work.
    """
    import json
    cfg = _get_cfg()
    state_path = Path(cfg.league_dir) / "config" / "state.json"
    try:
        state = json.loads(state_path.read_text()) if state_path.exists() else {}
        new_val = not bool(state.get("offseason_mode", False))
        state["offseason_mode"] = new_val
        atomic_write_text(state_path, json.dumps(state, indent=2) + "\n")
        return jsonify({"ok": True, "offseason_mode": new_val})
    except Exception as e:
        log.error("toggle-offseason failed: %s", e)
        return jsonify({"ok": False, "error": str(e)}), 500


# Offseason phases (chronological) — drives which panels the /offseason page
# surfaces. Manual selection for now (auto-detection is future work).
OFFSEASON_PHASES = ["playoffs", "arbitration", "options", "free_agency",
                    "rule5", "spring"]


@api_bp.route("/api/set-offseason-phase", methods=["POST"])
def set_offseason_phase():
    """Set the manually-selected offseason sub-phase for the active league.

    An empty/absent phase means "show all panels" (no phase focus).
    """
    import json
    data = request.get_json(silent=True) or {}
    phase = (data.get("phase") or "").strip().lower()
    if phase and phase not in OFFSEASON_PHASES:
        return jsonify({"ok": False, "error": "unknown phase"}), 400
    cfg = _get_cfg()
    state_path = Path(cfg.league_dir) / "config" / "state.json"
    try:
        state = json.loads(state_path.read_text()) if state_path.exists() else {}
        state["offseason_phase"] = phase  # "" clears the focus
        atomic_write_text(state_path, json.dumps(state, indent=2) + "\n")
        return jsonify({"ok": True, "phase": phase})
    except Exception as e:
        log.error("set-offseason-phase failed: %s", e)
        return jsonify({"ok": False, "error": str(e)}), 500


def finance_payload(team_id):
    """The finance panel's data: the saved FA/extension budgets (the game's
    authoritative figures) plus the derived available-for-FA (fa_budget less any
    cart commitments — 0 until the FA cart exists).
    """
    from statsplusplus.config import finance_settings as fin
    settings = fin.load_settings(_get_cfg().league_dir)
    return {
        "settings": settings,
        "available": fin.available_for_fa(settings),
    }


@api_bp.route("/api/finance-settings", methods=["GET"])
def api_finance_settings_get():
    """Return finance settings + derived available for the active league."""
    try:
        import queries
        return jsonify({"ok": True, **finance_payload(queries.get_my_team_id())})
    except Exception as e:
        log.error("finance-settings GET failed: %s", e)
        return jsonify({"ok": False, "error": str(e)}), 500


@api_bp.route("/api/finance-settings", methods=["POST"])
def api_finance_settings_post():
    """Save finance settings for the active league and return the recomputed
    figures (so the client can render the new available-to-spend without a
    second request)."""
    data = request.get_json(silent=True) or {}
    settings = data.get("settings")
    if settings is None:
        return jsonify({"ok": False, "error": "Missing 'settings' in request body"}), 400
    try:
        import queries
        from statsplusplus.config import finance_settings as fin
        fin.save_settings(_get_cfg().league_dir, settings)
        return jsonify({"ok": True, **finance_payload(queries.get_my_team_id())})
    except ValueError as e:
        return jsonify({"ok": False, "error": str(e)}), 400
    except Exception as e:
        log.error("finance-settings POST failed: %s", e)
        return jsonify({"ok": False, "error": str(e)}), 500


@api_bp.route("/api/prospect/<int:pid>")
def api_prospect(pid):
    import queries
    data = queries.get_prospect_summary(pid)
    if not data:
        return jsonify({"error": "not found"}), 404
    return jsonify(data)


@api_bp.route("/team-logo/<int:tid>")
def team_logo(tid):
    """Serve a cached team logo; minor-league affiliates use their parent club's."""
    from statsplusplus.data.logos import logo_dir
    d = logo_dir(Path(g.league_dir))
    candidates = [tid]
    try:
        from web_league_context import get_db
        row = get_db().execute("SELECT parent_team_id FROM teams WHERE team_id=?", (tid,)).fetchone()
        if row and row["parent_team_id"]:
            candidates.append(row["parent_team_id"])
    except Exception:
        pass
    for t in candidates:
        if (d / f"{t}.png").exists():
            resp = send_from_directory(d, f"{t}.png", mimetype="image/png")
            resp.headers["Cache-Control"] = "public, max-age=3600"
            return resp
    return ("", 404)


@api_bp.route("/player-photo/<int:pid>")
def player_photo(pid):
    """Serve the cached StatsPlus portrait, or a silhouette if we have none."""
    from statsplusplus.data.photos import photo_dir
    d = photo_dir(Path(g.league_dir))
    if (d / f"{pid}.png").exists():
        resp = send_from_directory(d, f"{pid}.png", mimetype="image/png")
        resp.headers["Cache-Control"] = "public, max-age=3600"
        return resp
    resp = send_from_directory(Path(__file__).parent / "static" / "assets",
                               "silhouette.svg", mimetype="image/svg+xml")
    resp.headers["Cache-Control"] = "public, max-age=300"
    return resp


@api_bp.route("/api/player-popup/<int:pid>")
def api_player_popup(pid):
    from player_queries import get_player_popup
    data = get_player_popup(pid)
    if not data:
        return jsonify({"error": "not found"}), 404
    return jsonify(data)


@api_bp.route("/api/player-search")
def api_player_search():
    import queries
    q = request.args.get("q", "").strip()
    if len(q) < 2:
        return jsonify([])
    return jsonify(queries.search_players(q))


@api_bp.route("/api/player-card/<int:pid>")
def api_player_card(pid):
    import queries
    data = queries.get_player_card(pid)
    if not data:
        return jsonify({"error": "not found"}), 404
    return jsonify(data)


@api_bp.route("/api/waiver-wire")
def api_waiver_wire():
    from queries import get_waiver_wire
    return jsonify({"players": get_waiver_wire()})


@api_bp.route("/api/depth-chart-role", methods=["POST"])
def api_depth_chart_role():
    """Set (or clear) a manual depth-chart role for a player at a position.

    Body: {team_id, position, player_id, role, share?, slot?}. `slot` (SP only,
    1-based) pins the rotation display order: SP1, SP2, ...

    role="auto" (or omitted) clears the override and falls back to the automatic algorithm.

    For pitcher positions ("SP"/"RP"), role is one of "starter"/"spot_starter"
    (SP) or "closer"/"setup"/"middle_relief"/"long_relief" (RP), and `share`
    is an optional explicit playing-time fraction in (0, 1] — e.g. 0.33 for
    "gets a third of the rotation's innings". Omit `share` to let the
    within-tier weighting fill in the rest automatically (see
    projections.allocate_pitcher_time). For batting positions `share` is only
    honoured on the "bench" role (e.g. 0.0455 = 7 of 154 games) and ignored
    for other batting roles.
    """
    import queries
    data = request.get_json(silent=True) or {}
    try:
        team_id = int(data["team_id"])
        position = str(data["position"])
        player_id = int(data["player_id"])
    except (KeyError, TypeError, ValueError):
        return jsonify({"ok": False, "error": "Missing/invalid team_id, position, or player_id"}), 400
    role = data.get("role") or "auto"
    share = data.get("share")
    slot = data.get("slot")
    try:
        queries.set_depth_chart_role(team_id, position, player_id, role, share=share, slot=slot)
        return jsonify({"ok": True})
    except ValueError as e:
        return jsonify({"ok": False, "error": str(e)}), 400
    except Exception as e:
        log.error("depth-chart-role POST failed: %s", e)
        return jsonify({"ok": False, "error": str(e)}), 500


@api_bp.route("/api/international/upload", methods=["POST"])
def api_international_upload():
    """Store one scout's international 'all columns' CSV in slot 0-2."""
    import datetime
    import international_queries as iq
    try:
        slot = int(request.form.get("slot", "-1"))
    except ValueError:
        slot = -1
    f = request.files.get("file")
    if slot not in (0, 1, 2) or f is None:
        return jsonify({"ok": False, "error": "Choose a slot (0-2) and a CSV file"}), 400
    raw = f.read()
    if len(raw) > 8_000_000:
        return jsonify({"ok": False, "error": "File too large (8 MB max)"}), 400
    text = raw.decode("utf-8-sig", errors="replace")
    parsed = iq.parse_scout_csv(text)
    if not parsed:
        return jsonify({"ok": False, "error": "No players found - expected the OOTP 'all columns' view with an ID column"}), 400
    label = (request.form.get("label") or "").strip()[:12] or iq.scout_label_from_filename(f.filename)
    store = iq.load_store(g.league_dir)
    prev = store["slots"][slot]
    if prev and prev.get("label") == label:
        text = iq.merge_scout_csv(prev.get("csv", ""), text)
    store["slots"][slot] = {"label": label, "filename": f.filename, "csv": text,
                            "uploaded_at": datetime.datetime.now().isoformat(timespec="seconds")}
    iq.save_store(g.league_dir, store)
    return jsonify({"ok": True, "label": label, "players": len(parsed)})


@api_bp.route("/api/international/settings", methods=["POST"])
def api_international_settings():
    import international_queries as iq
    data = request.get_json(silent=True) or {}
    store = iq.load_store(g.league_dir)
    try:
        if "cash" in data:
            store["cash"] = max(0, int(float(data["cash"])))
        if "buffer" in data:
            store["buffer"] = max(0, int(float(data["buffer"])))
        if "tiers" in data:
            t = {k: float(data["tiers"][k]) for k in ("low", "avg", "high")}
            if not all(0 < v <= 1 for v in t.values()):
                raise ValueError("bid shares must be between 0 and 1")
            store["tiers"] = t
    except (KeyError, TypeError, ValueError) as e:
        return jsonify({"ok": False, "error": str(e)}), 400
    iq.save_store(g.league_dir, store)
    return jsonify({"ok": True})


@api_bp.route("/api/international/clear", methods=["POST"])
def api_international_clear():
    import international_queries as iq
    data = request.get_json(silent=True) or {}
    store = iq.load_store(g.league_dir)
    slot = data.get("slot")
    if slot in (0, 1, 2):
        store["slots"][slot] = None
    elif slot == "all":
        store["slots"] = [None, None, None]
    iq.save_store(g.league_dir, store)
    return jsonify({"ok": True})


@api_bp.route("/api/trade-center/settings", methods=["POST"])
def api_trade_center_settings():
    import trade_center_queries as tc
    data = request.get_json(silent=True) or {}
    st = tc.load_settings(g.league_dir)
    try:
        for k in ("pennant_value", "title_value"):
            if k in data:
                st[k] = None if data[k] in (None, "") else max(0, float(data[k]))
        if "untouchables" in data:
            st["untouchables"] = sorted({int(x) for x in data["untouchables"]})
    except (TypeError, ValueError) as e:
        return jsonify({"ok": False, "error": str(e)}), 400
    tc.save_settings(g.league_dir, st)
    return jsonify({"ok": True})


@api_bp.route("/api/trade-center/whatif", methods=["POST"])
def api_trade_center_whatif():
    import queries
    import trade_center_queries as tc
    data = request.get_json(silent=True) or {}
    try:
        inc = [int(x) for x in data.get("in", [])]
        out = [int(x) for x in data.get("out", [])]
    except (TypeError, ValueError):
        return jsonify({"ok": False, "error": "bad player ids"}), 400
    res = tc.what_if(queries.get_my_team_id(), g.league_dir, inc, out)
    return jsonify({"ok": True, **res})


@api_bp.route("/api/alerts/count")
def api_alerts_count():
    """New waiver/DFA/free-agent pickups since the alerts page was last opened."""
    import queries
    import alerts_queries as aq
    try:
        return jsonify({"new": aq.alert_count(queries.get_my_team_id(), g.league_dir)})
    except Exception as e:
        log.warning("alerts count failed: %s", e)
        return jsonify({"new": 0})


@api_bp.route("/api/retained-salary", methods=["GET", "POST"])
def api_retained_salary():
    """List, set or clear salary another team keeps paying for a player we hold.

    GET  -> {"retained": [{player_id, name, team_id, retained_by_team_id, pct, note, updated_at}, ...]}
    POST -> body {player_id, pct, retained_by_team_id?, note?}. pct is the
    fraction (0-1) of every remaining year the OTHER team still covers
    (1.0 = we pay nothing). pct=0/omitted clears it. Payroll, the Contracts
    page and the surplus engine all net it out.
    """
    import queries
    if request.method == "GET":
        return jsonify({"retained": queries.list_retained_salaries()})
    data = request.get_json(silent=True) or {}
    try:
        player_id = int(data["player_id"])
        pct = float(data.get("pct") or 0)
        team = data.get("retained_by_team_id")
        team = int(team) if team is not None else None
    except (KeyError, TypeError, ValueError):
        return jsonify({"ok": False, "error": "Missing/invalid player_id, pct, or retained_by_team_id"}), 400
    try:
        queries.set_retained_salary(player_id, pct, team, data.get("note"))
        return jsonify({"ok": True})
    except ValueError as e:
        return jsonify({"ok": False, "error": str(e)}), 400
    except Exception as e:
        log.error("retained-salary POST failed: %s", e)
        return jsonify({"ok": False, "error": str(e)}), 500


@api_bp.route("/api/depth-chart-exclusion", methods=["GET", "POST"])
def api_depth_chart_exclusion():
    """Rule minor leaguers out of (or back into) the depth chart projection.

    GET  ?team_id=N -> {"excluded": [player_id, ...]}
    POST -> body {team_id, player_id, excluded?=true, note?}. excluded=false
    removes the rule. Only filters the prospect pool; a player already on the
    MLB roster appears on the depth chart regardless.
    """
    import queries
    if request.method == "GET":
        try:
            team_id = int(request.args["team_id"])
        except (KeyError, ValueError):
            return jsonify({"error": "team_id required"}), 400
        return jsonify({"excluded": sorted(queries.get_depth_chart_exclusions(team_id))})
    data = request.get_json(silent=True) or {}
    try:
        team_id = int(data["team_id"])
        player_id = int(data["player_id"])
    except (KeyError, TypeError, ValueError):
        return jsonify({"ok": False, "error": "Missing/invalid team_id or player_id"}), 400
    try:
        queries.set_depth_chart_exclusion(team_id, player_id, bool(data.get("excluded", True)), data.get("note"))
        return jsonify({"ok": True})
    except Exception as e:
        log.error("depth-chart-exclusion POST failed: %s", e)
        return jsonify({"ok": False, "error": str(e)}), 500


@api_bp.route("/api/org-players/<int:team_id>")
def api_org_players(team_id):
    import trade_queries
    return jsonify(trade_queries.get_org_players(team_id))


@api_bp.route("/api/trade-value", methods=["POST"])
def api_trade_value():
    import trade_queries
    data = request.get_json(silent=True) or {}
    pid = data.get("player_id")
    if not pid:
        return jsonify({"error": "player_id required"}), 400
    result = trade_queries.get_trade_value(pid, data.get("retention_pct", 0.0))
    if not result:
        return jsonify({"error": "player not found"}), 404
    return jsonify(result)


@api_bp.route("/api/save-structure", methods=["POST"])
def api_save_structure():
    import json
    cfg = _get_cfg()
    data = request.get_json(silent=True)
    if not data or "leagues" not in data:
        return jsonify({"ok": False, "error": "Missing leagues data"}), 400
    leagues = data["leagues"]
    if not isinstance(leagues, list):
        return jsonify({"ok": False, "error": "leagues must be an array"}), 400
    s = cfg.settings
    s["leagues"] = leagues
    flat = {}
    for lg in leagues:
        for div_name, tids in lg.get("divisions", {}).items():
            flat[f"{lg['short']} {div_name}"] = tids
    s["divisions"] = flat
    settings_path = cfg.league_dir / "config" / "league_settings.json"
    settings_path.write_text(json.dumps(s, indent=2) + "\n")
    cfg.reload()
    return jsonify({"ok": True})


@api_bp.route("/api/wipe-league", methods=["POST"])
def api_wipe_league():
    import json
    import shutil

    data = request.get_json(silent=True) or {}
    slug = data.get("slug")
    data_dir = APP_CONFIG_PATH.parent

    existing = [d.name for d in sorted(data_dir.iterdir())
                if d.is_dir() and (d / "config" / "league_settings.json").exists()]

    targets = [slug] if slug else list(existing)
    if slug and slug not in existing:
        return jsonify({"ok": False, "error": "League not found"}), 404

    for s in targets:
        shutil.rmtree(data_dir / s, ignore_errors=True)

    remaining = [d.name for d in sorted(data_dir.iterdir())
                 if d.is_dir() and (d / "config" / "league_settings.json").exists()]

    app_cfg = json.loads(APP_CONFIG_PATH.read_text()) if APP_CONFIG_PATH.exists() else {}
    if remaining:
        app_cfg["active_league"] = remaining[0]
        redirect_to = "/"
    else:
        app_cfg.pop("active_league", None)
        redirect_to = "/onboard"
    APP_CONFIG_PATH.write_text(json.dumps(app_cfg, indent=2) + "\n")

    # If this session had one of the wiped leagues active, clear it so we
    # fall back to the (now-updated) global default instead of pointing at
    # a directory that no longer exists.
    if session.get("active_league") in targets:
        session.pop("active_league", None)

    return jsonify({"ok": True, "redirect": redirect_to})


@api_bp.route("/api/open-file-location", methods=["POST"])
def api_open_file_location():
    import platform
    import shutil

    data = request.get_json(silent=True) or {}
    path = data.get("path", "")
    if not path:
        return jsonify({"ok": False, "error": "No path"}), 400
    folder = str(Path(path).parent)
    try:
        system = platform.system()
        if system == "Linux":
            for cmd in ["xdg-open", "nautilus", "dolphin", "thunar", "nemo", "pcmanfm"]:
                if shutil.which(cmd):
                    subprocess.Popen([cmd, folder])
                    return jsonify({"ok": True})
            return jsonify({"ok": False, "error": f"No file manager found. File is at: {folder}"}), 500
        elif system == "Darwin":
            subprocess.Popen(["open", folder])
        elif system == "Windows":
            subprocess.Popen(["explorer", folder])
        return jsonify({"ok": True})
    except Exception as e:
        return jsonify({"ok": False, "error": str(e)}), 500


# ── Draft detail ──


@api_bp.route("/api/draft-detail/<int:pid>")
def api_draft_detail(pid):
    """Compact grid data for draft prospect detail panel."""
    from web_league_context import get_db
    from statsplusplus.config.ratings import norm as _pnorm_raw
    _scale = _get_cfg().ratings_scale
    n = lambda v: _pnorm_raw(v, _scale) if v else None

    conn = get_db()
    p = conn.execute("SELECT name, age, pos, role, level FROM players WHERE player_id=?", (pid,)).fetchone()
    if not p:
        return jsonify({"error": "not found"}), 404

    r = conn.execute("SELECT * FROM latest_ratings WHERE player_id=?", (pid,)).fetchone()
    if not r:
        return jsonify({"error": "no ratings"}), 404
    r = dict(zip([d[0] for d in conn.execute("SELECT * FROM latest_ratings LIMIT 0").description], r))

    is_pitcher = p["role"] in (11, 12, 13)
    pos_str = {11: "SP", 12: "RP", 13: "CL"}.get(p["role"]) or {
        1: 'P', 2: 'C', 3: '1B', 4: '2B', 5: '3B', 6: 'SS', 7: 'LF', 8: 'CF', 9: 'RF'
    }.get(p["pos"], "?")

    from statsplusplus.utils.positions import assign_bucket
    from statsplusplus.config.league_config import LeagueConfig; _cfg = LeagueConfig()
    _p = dict(r)
    _p["pos"] = str(p["pos"]); _p["role"] = p["role"]
    _p["_role"] = {str(k): v for k, v in _cfg.role_map.items()}.get(str(p["role"] or 0), "position_player")
    _p["Pos"] = str(p["pos"])
    bucket = assign_bucket(_p)
    if bucket in ("SP", "RP"):
        is_pitcher = True
        pos_str = bucket
    else:
        is_pitcher = False
        if pos_str == "P":
            pos_str = {2: 'C', 3: '1B', 4: '2B', 5: '3B', 6: 'SS', 7: 'LF', 8: 'CF', 9: 'RF'}.get(p["pos"], bucket)

    from statsplusplus.utils.formatting import height_str as _ht
    out = {
        "pid": pid, "name": p["name"], "age": p["age"], "pos": pos_str,
        "ovr": n(r["ovr"]) or r.get("composite_score") or 0,
        "pot": n(r["pot"]) or r.get("true_ceiling") or r.get("ceiling_score") or 0,
        "composite_score": r.get("composite_score"),
        "true_ceiling": r.get("true_ceiling") or r.get("ceiling_score"),
        "height": _ht(r["height"]) if r["height"] else None,
        "bats": r["bats"], "throws": r["throws"],
        "acc": r["acc"], "inj": r["prone"],
        "we": r["wrk_ethic"], "int": r["int_"],
        "lead": r["lead"], "loy": r["loy"], "greed": r["greed"],
        "is_pitcher": is_pitcher,
    }

    if is_pitcher:
        t_l, t_p, t_c = ["Stuff", "Mov"], [n(r.get("pot_stf")), n(r.get("pot_mov"))], [n(r.get("stf")), n(r.get("mov"))]
        if r.get("hra") or r.get("pot_hra"):
            t_l.append("HRA"); t_p.append(n(r.get("pot_hra"))); t_c.append(n(r.get("hra")))
        if r.get("pbabip") or r.get("pot_pbabip"):
            t_l.append("BA"); t_p.append(n(r.get("pot_pbabip"))); t_c.append(n(r.get("pbabip")))
        t_l.append("Ctrl"); t_p.append(n(r.get("pot_ctrl"))); t_c.append(n(r.get("ctrl")))
        out["tools"] = {"labels": t_l, "pot": t_p, "cur": t_c}
        pitches = []
        for fld, nm in [("fst", "FB"), ("snk", "SI"), ("crv", "CB"), ("sld", "SL"), ("chg", "CH"),
                        ("splt", "SPL"), ("cutt", "CUT"), ("cir_chg", "CC"), ("scr", "SCR"),
                        ("frk", "FRK"), ("kncrv", "KC"), ("knbl", "KN")]:
            cur = r.get(fld) or 0
            pot = r.get("pot_" + fld) or 0
            if cur >= 20 or pot >= 20:
                pitches.append({"name": nm, "cur": n(cur), "pot": n(pot)})
        pitches.sort(key=lambda x: x["pot"] or 0, reverse=True)
        out["pitches"] = pitches
        out["misc"] = {"vel": r.get("vel"), "stm": n(r.get("stm")), "hold": n(r.get("hold"))}
        # Position-player ratings for pitchers too (only grades above 20), so a
        # pitcher listing with a premium glove/bat isn't hidden.
        pit_pos = {}
        for col, label in [("c", "C"), ("first_b", "1B"), ("second_b", "2B"), ("third_b", "3B"),
                           ("ss", "SS"), ("lf", "LF"), ("cf", "CF"), ("rf", "RF")]:
            cur = n(r.get(col) or 0)
            pot = n(r.get("pot_" + col) or 0)
            if (cur and cur > 20) or (pot and pot > 20):
                pit_pos[label] = [cur or 20, pot or 20]
        if pit_pos:
            out["positions"] = pit_pos
            out["fielding"] = {
                "cols": ["C", "IF", "OF"],
                "range": [None, n(r.get("ifr")), n(r.get("ofr"))],
                "error": [None, n(r.get("ife")), n(r.get("ofe"))],
                "arm": [n(r.get("c_arm")), n(r.get("ifa")), n(r.get("ofa"))],
                "tdp": n(r.get("tdp")), "c_blk": n(r.get("c_blk")), "c_frm": n(r.get("c_frm")),
            }
    else:
        t_l, t_p, t_c = ["Con"], [n(r.get("pot_cntct"))], [n(r.get("cntct"))]
        if r.get("babip") or r.get("pot_babip"):
            t_l.append("BA"); t_p.append(n(r.get("pot_babip"))); t_c.append(n(r.get("babip")))
        if r.get("ks") or r.get("pot_ks"):
            t_l.append("Ks"); t_p.append(n(r.get("pot_ks"))); t_c.append(n(r.get("ks")))
        t_l += ["Gap", "Pow", "Eye"]
        t_p += [n(r.get("pot_gap")), n(r.get("pot_pow")), n(r.get("pot_eye"))]
        t_c += [n(r.get("gap")), n(r.get("pow")), n(r.get("eye"))]
        out["tools"] = {"labels": t_l, "pot": t_p, "cur": t_c}
        out["running"] = {
            "labels": ["Spd", "Stl", "Run", "Sac", "Bunt"],
            "vals": [n(r.get("speed")), n(r.get("steal")), n(r.get("run")), n(r.get("sac_bunt")), n(r.get("bunt_hit"))],
        }
        out["fielding"] = {
            "cols": ["C", "IF", "OF"],
            "range": [None, n(r.get("ifr")), n(r.get("ofr"))],
            "error": [None, n(r.get("ife")), n(r.get("ofe"))],
            "arm": [n(r.get("c_arm")), n(r.get("ifa")), n(r.get("ofa"))],
            "tdp": n(r.get("tdp")),
            "c_blk": n(r.get("c_blk")),
            "c_frm": n(r.get("c_frm")),
        }
        pos_grades = {}
        for col, label in [("c", "C"), ("first_b", "1B"), ("second_b", "2B"), ("third_b", "3B"),
                           ("ss", "SS"), ("lf", "LF"), ("cf", "CF"), ("rf", "RF")]:
            cur = n(r.get(col) or 0)
            pot = n(r.get("pot_" + col) or 0)
            if (cur and cur > 20) or (pot and pot > 20) or label == pos_str:
                pos_grades[label] = [cur or 20, pot or 20]
        out["positions"] = pos_grades

    return jsonify(out)


# ── Percentiles ──


@api_bp.route("/api/player-percentiles/<int:pid>")
def api_player_percentiles(pid):
    """Return percentile rankings for a specific year and optionally a specific level."""
    from percentiles import get_hitter_percentiles, get_pitcher_percentiles, get_fielding_percentiles, available_pctile_years
    from web_league_context import get_db
    year = request.args.get("year", type=int)
    split_id = request.args.get("split", 1, type=int)
    stat_type = request.args.get("type", "main")
    level = request.args.get("level", type=int)
    if year is None:
        return jsonify({"error": "year required"}), 400
    if year == 0:
        _is_pit = False
        conn = get_db()
        _role_check = conn.execute("SELECT role FROM players WHERE player_id=?", (pid,)).fetchone()
        if _role_check:
            _is_pit = _role_check[0] in (11, 12, 13)
        _yrs = available_pctile_years(pid, is_pitcher=_is_pit, level=level)
        year = _yrs[0] if _yrs else None
        if not year:
            return jsonify({"error": "no data for level"}), 404
    conn = get_db()
    role = conn.execute("SELECT role FROM players WHERE player_id=?", (pid,)).fetchone()
    if not role:
        return jsonify({"error": "not found"}), 404

    if stat_type == "fielding":
        data = get_fielding_percentiles(pid, year=year)
        if not data:
            return jsonify({"error": "no data for year"}), 404
        return jsonify({"year": year, "positions": data})

    is_pitcher = role[0] in (11, 12, 13)
    if is_pitcher:
        data = get_pitcher_percentiles(pid, split_id=split_id, year=year, level=level)
    else:
        data = get_hitter_percentiles(pid, split_id=split_id, year=year, level=level)
    if not data:
        return jsonify({"error": "no data for year"}), 404
    years = available_pctile_years(pid, is_pitcher=is_pitcher, level=level)
    return jsonify({"year": year, "stats": data, "level": level, "available_years": years})


@api_bp.route("/api/player-percentile-history/<int:pid>")
def api_player_percentile_history(pid):
    """Return full percentile history for a split."""
    from percentiles import get_percentile_history
    from web_league_context import get_db
    split_id = request.args.get("split", 1, type=int)
    conn = get_db()
    role = conn.execute("SELECT role FROM players WHERE player_id=?", (pid,)).fetchone()
    if not role:
        return jsonify({"error": "not found"}), 404
    is_pitcher = role[0] in (11, 12, 13)
    data = get_percentile_history(pid, is_pitcher=is_pitcher, split_id=split_id)
    if not data:
        return jsonify({"error": "no data"}), 404
    return jsonify(data)


# ── Draft picks ──


@api_bp.route("/api/draft-osa-ranks", methods=["POST"])
def api_draft_osa_ranks():
    """Refresh rank metadata by player ID without re-evaluating uploaded scouting."""
    from custom_upload import osa_ranks_for_players
    from web_league_context import get_db
    body = request.get_json(silent=True) or {}
    ids = body.get('player_ids')
    if not isinstance(ids, list) or len(ids) > 5000 or any(
            isinstance(pid, bool) or not str(pid).isdigit() or int(pid) <= 0 for pid in ids):
        return jsonify({'error': 'Provide up to 5000 valid player IDs.'}), 400
    ids = list(dict.fromkeys(int(pid) for pid in ids))
    if not ids:
        return jsonify({'ranks': {}})
    rows = get_db().execute('SELECT player_id,name FROM players WHERE player_id IN (' +
                            ','.join('?' for _ in ids) + ')', ids).fetchall()
    names = {r[0]: r[1] for r in rows}
    players = [{'pid': pid, 'name': names.get(pid, '')} for pid in ids]
    return jsonify({'ranks': osa_ranks_for_players(players, _get_cfg().league_dir)})


@api_bp.route("/api/draft-picks")
def api_draft_picks():
    """Fetch current draft picks from StatsPlus API."""
    try:
        from statsplusplus.client import statsplus as client
        cfg = _get_cfg()
        slug = cfg.settings.get("statsplus_slug", "")
        cookie = get_statsplus_cookie(cfg.league_dir)
        token = get_statsplus_token(cfg.league_dir)
        if slug and (cookie or token):
            client.configure(slug, cookie, token)
        raw = client.get_draft()
        team_abbr = cfg.team_abbr_map
        picks = [{"pid": d["ID"], "name": d["Player Name"], "team": d["Team"],
                  "team_abbr": team_abbr.get(int(d["Team ID"])),
                  "tid": d["Team ID"], "pos": d["Position"], "age": d["Age"],
                  "round": d["Round"], "pick": d["Pick In Round"],
                  "overall": d["Overall"], "college": d["College"],
                  "supp": bool(d.get("Supp")), "auto": bool(d.get("Auto Pick")),
                  "time_utc": d.get("Time (UTC)")}
                 for d in raw if d.get("ID")]
        return jsonify({"picks": picks})
    except Exception as e:
        return jsonify({"picks": [], "error": str(e)})


@api_bp.route("/api/draft-clock")
def api_draft_clock():
    """Live 'on the clock' status scraped from the StatsPlus draft room
    (last pick / who's up / due time / on deck) — see scripts/draft_clock.py
    for why this needs to scrape the website rather than use the CSV API
    (the in-progress draft state isn't exposed there at all)."""
    sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "scripts"))
    from draft_clock import get_draft_clock

    cfg = _get_cfg()
    data = get_draft_clock(cfg.league_dir)
    if data is None:
        return jsonify({"ok": False})
    return jsonify({"ok": True, **data})


@api_bp.route("/api/draft-tree")
def api_draft_tree():
    """This league's own historical hit-rate-by-round chart (career WAR
    accrued so far, pooled across completed drafts). See queries.get_draft_tree
    for why this uses PPL's own draft history rather than real-MLB lore."""
    import queries
    min_year = request.args.get("min_year", type=int)
    max_year = request.args.get("max_year", type=int)
    try:
        return jsonify(queries.get_draft_tree(min_year=min_year, max_year=max_year))
    except Exception as e:
        return jsonify({"rounds": [], "years": [], "error": str(e)})


@api_bp.route("/api/draft-skill")
def api_draft_skill():
    """Per-team historical draft performance vs. StatsPlus's own Expected
    WAR curve — see queries.get_site_draft_skill and
    scripts/fetch_site_draft_value.py. Empty list if that snapshot has
    never been manually pulled."""
    import queries
    try:
        return jsonify({"teams": queries.get_site_draft_skill()})
    except Exception as e:
        return jsonify({"teams": [], "error": str(e)})


# ── Draft pool and simulation ──


@api_bp.route("/api/draft-pool-upload", methods=["POST"])
def api_draft_pool_upload():
    """Upload a CSV of draft-eligible player IDs exported from OOTP."""
    import csv
    import io
    import json

    f = request.files.get("file")
    if not f:
        return jsonify({"ok": False, "error": "No file uploaded"}), 400
    try:
        text = f.read().decode("utf-8-sig")
        reader = csv.DictReader(io.StringIO(text))
        headers = reader.fieldnames or []
        id_col = None
        for h in headers:
            if h.strip().lower().replace(" ", "").replace("_", "") in ("id", "playerid", "pid"):
                id_col = h
                break
        if not id_col:
            return jsonify({"ok": False, "error": f"No player ID column found. Headers: {headers[:10]}"}), 400
        pids = []
        for row in reader:
            val = row.get(id_col, "").strip()
            if val.isdigit():
                pids.append(int(val))
        if not pids:
            return jsonify({"ok": False, "error": "No valid player IDs found in file"}), 400
        pool_path = _get_cfg().league_dir / "config" / "draft_pool.json"
        pool_path.write_text(json.dumps({"player_ids": pids}, indent=2))
        return jsonify({"ok": True, "total": len(pids)})
    except Exception as e:
        return jsonify({"ok": False, "error": str(e)}), 400


@api_bp.route("/api/draft-sim", methods=["POST"])
def api_draft_sim():
    """Run a draft simulation."""
    data = request.get_json(silent=True) or {}
    try:
        from draft_board import load_board, simulate_draft, StalePoolError
        from draft_settings import load_settings

        # Session-aware league, not the process-global active league (upstream 0411fb0).
        league_dir = _get_cfg().league_dir
        try:
            rows, adp, needs, num_teams, conn = load_board(league_dir)
        except StalePoolError as e:
            return jsonify({"error": str(e), "stale_pool": True}), 409
        pick_pos = data.get("pick", 30)
        num_rounds = data.get("rounds", 7)
        seed = data.get("seed")

        settings = data.get("settings") or load_settings(league_dir)

        our_picks, _ = simulate_draft(rows, adp, needs, num_teams, pick_pos,
                                      num_rounds, seed, settings=settings)

        picks_out = [{"round": rd, "overall": (rd - 1) * num_teams + slot,
                      "pid": r["player_id"], "name": r["name"],
                      "pos": r["bucket"], "fv": r["fv"],
                      "fv_str": r["fv_str"], "pot": r["pot"],
                      "ceiling": r["true_ceiling"],
                      # Stays in raw millions — feeds the draft-sim JS's
                      # fmtSurplus(), which already adapts M/K per value.
                      "surplus": round(r["prospect_surplus"] / 1e6, 1),
                      "risk": r["risk"]}
                     for rd, slot, r in our_picks]

        need_strs = [f"{b}(+{v})" for b, v in sorted(needs.items(), key=lambda x: -x[1])] if needs else []
        return jsonify({"picks": picks_out, "needs": need_strs, "num_teams": num_teams})
    except Exception as e:
        return jsonify({"error": str(e)}), 500


@api_bp.route("/api/draft-upload-list", methods=["POST"])
def api_draft_upload_list():
    """Generate the auto-draft list using saved settings and return it."""
    data = request.get_json(silent=True) or {}
    limit = data.get("top", 500)
    exclude_pids = set(data.get("exclude", []))

    try:
        from draft_board import load_board, build_pick_list, StalePoolError
        from draft_settings import load_settings

        # Session-aware league, not the process-global active league (upstream 0411fb0).
        league_dir = _get_cfg().league_dir
        try:
            rows, adp, needs, num_teams, conn = load_board(league_dir)
        except StalePoolError as e:
            return jsonify({"ok": False, "error": str(e), "stale_pool": True}), 409

        if exclude_pids:
            rows = [r for r in rows if r["player_id"] not in exclude_pids]

        settings = data.get("settings") or load_settings(league_dir)

        ordered = build_pick_list(rows, adp, needs, num_teams, min(limit, 3000),
                                  settings=settings)
        ranked_ids = [str(r["player_id"]) for r in ordered]

        out_path = league_dir / "tmp" / "draft_upload.txt"
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text("\n".join(ranked_ids) + "\n")

        preview = [{"rank": i + 1, "pid": r["player_id"], "name": r["name"],
                    "pos": r["bucket"], "fv_str": r["fv_str"],
                    "exp_round": adp.get(r["player_id"], {}).get("exp_round")}
                   for i, r in enumerate(ordered[:30])]
        return jsonify({"ok": True, "count": len(ranked_ids),
                        "path": str(out_path), "preview": preview})
    except Exception as e:
        return jsonify({"ok": False, "error": str(e)}), 500


@api_bp.route("/api/draft-settings", methods=["GET"])
def api_draft_settings_get():
    """Return current draft board settings for the active league."""
    try:
        from draft_settings import load_settings, PRESETS
        settings = load_settings(_get_cfg().league_dir)
        return jsonify({"ok": True, "settings": settings, "presets": PRESETS})
    except Exception as e:
        return jsonify({"ok": False, "error": str(e)}), 500


@api_bp.route("/api/draft-settings", methods=["POST"])
def api_draft_settings_post():
    """Save draft board settings for the active league."""
    data = request.get_json(silent=True) or {}
    settings = data.get("settings")
    if not settings:
        return jsonify({"ok": False, "error": "Missing 'settings' in request body"}), 400
    try:
        from draft_settings import save_settings
        save_settings(_get_cfg().league_dir, settings)
        return jsonify({"ok": True})
    except ValueError as e:
        return jsonify({"ok": False, "error": str(e)}), 400
    except Exception as e:
        return jsonify({"ok": False, "error": str(e)}), 500


@api_bp.route("/api/draft-settings/copy", methods=["POST"])
def api_draft_settings_copy():
    """Copy draft settings from another league to the active league."""
    import json
    data = request.get_json(silent=True) or {}
    from_league = data.get("from_league")
    if not from_league:
        return jsonify({"ok": False, "error": "Missing 'from_league'"}), 400
    try:
        from draft_settings import copy_settings

        source_dir = Path("data") / from_league
        if not source_dir.exists():
            return jsonify({"ok": False, "error": f"League '{from_league}' not found"}), 404

        copied = copy_settings(source_dir, _get_cfg().league_dir)
        return jsonify({"ok": True, "settings": copied})
    except FileNotFoundError as e:
        return jsonify({"ok": False, "error": str(e)}), 404
    except ValueError as e:
        return jsonify({"ok": False, "error": str(e)}), 400
    except Exception as e:
        return jsonify({"ok": False, "error": str(e)}), 500


# ── Refresh ──


def _refresh_error_message(err):
    """Map a failed refresh subprocess's output to a user-readable message."""
    lines = err.splitlines()
    last = lines[-1] if lines else "Unknown error"
    if "CookieExpiredError" in err:
        last = "StatsPlus session expired — update your cookie in Settings."
    elif ("TokenExpiredError" in err or "API token" in err
            or "requires user to be logged in" in err):
        last = ("StatsPlus API token missing, expired, or invalid — log in "
                "on StatsPlus to get your per-team token, then add it in Settings.")
    elif "RatingsUpdatingError" in err:
        last = ("StatsPlus is still updating its ratings, so the ratings export "
                "is not available yet. Try the refresh again in a few minutes.")
    elif "RateLimitedError" in err or "once per 5 minutes" in err or "Request too soon" in err:
        # Surface the wait time if present.
        import re as _re
        _m = _re.search(r"in about (\d+) seconds", err) or _re.search(r"wait (\d+) seconds", err)
        _secs = _m.group(1) if _m else None
        last = ("StatsPlus limits ratings pulls to once per 5 minutes. "
                + (f"Try again in about {_secs} seconds." if _secs else "Try again shortly."))
    return last


def _run_refresh(slug, league_dir, statsplus_slug, cookie, token=""):
    """Run refresh.py in background thread."""
    _log = get_logger("web")
    _log.info("=== dashboard refresh started (league=%s) ===", slug)
    try:
        from statsplusplus.data import db as _db_mod
        from statsplusplus.config.league_config import LeagueConfig
        bg_cfg = LeagueConfig(base_dir=league_dir)
        script = Path(__file__).parent.parent / "src" / "statsplusplus" / "data" / "refresh.py"
        env = {**os.environ, "STATSPP_LEAGUE": slug, "STATSPLUS_COOKIE": cookie}
        if token:
            env["STATSPLUS_TOKEN"] = token
        if statsplus_slug:
            env["STATSPLUS_LEAGUE_URL"] = statsplus_slug
        from statsplusplus.runtime import worker_command, worker_options, run_job
        result = run_job(
            worker_command(script, str(bg_cfg.year)),
            capture_output=True, text=True, timeout=600, env=env, **worker_options(),
        )
        if result.stdout:
            for line in result.stdout.strip().splitlines():
                _log.debug(line)
        if result.returncode == 0:
            import json
            bg_cfg.reload()
            state = json.loads(bg_cfg.state_path.read_text())
            warnings = []
            try:
                conn = _db_mod.get_connection(league_dir)
                for tbl, minimum in [("players", 100), ("ratings", 100),
                                      ("teams", 10), ("contracts", 50)]:
                    n = conn.execute(f"SELECT COUNT(*) FROM {tbl}").fetchone()[0]
                    if n < minimum:
                        warnings.append(f"{tbl}: {n} rows (expected ≥{minimum})")
                conn.close()
            except Exception:
                pass
            msg = f"Refreshed to {state['game_date']}"
            if warnings:
                msg += " ⚠ " + "; ".join(warnings)
            _log.info("refresh ok: %s", msg)
            _refresh_status["result"] = "ok"
            _refresh_status["message"] = msg
        else:
            err = result.stderr.strip() or result.stdout.strip()
            _log.error("refresh failed (rc=%d):\n%s", result.returncode, err)
            last = _refresh_error_message(err)
            _refresh_status["result"] = "error"
            _refresh_status["message"] = last[:300]
    except subprocess.TimeoutExpired:
        _log.error("refresh timed out (10 min)")
        _refresh_status["result"] = "error"
        _refresh_status["message"] = "Refresh timed out (10 min)"
    except Exception as e:
        _log.exception("refresh failed")
        _refresh_status["result"] = "error"
        _refresh_status["message"] = str(e)[:200]
    finally:
        _refresh_status["running"] = False
        _refresh_lock.release()


@api_bp.route("/refresh", methods=["POST"])
def refresh():
    if not _refresh_lock.acquire(blocking=False):
        return jsonify({"status": "already_running"}), 409
    cfg = _get_cfg()
    slug = g.league_slug
    league_dir = g.league_dir
    statsplus_slug = cfg.settings.get("statsplus_slug", "")
    cookie = get_statsplus_cookie(league_dir)
    token = get_statsplus_token(league_dir)
    _refresh_status["running"] = True
    _refresh_status["result"] = None
    _refresh_status["message"] = ""
    threading.Thread(target=_run_refresh, args=(slug, league_dir, statsplus_slug, cookie, token), daemon=True).start()
    return jsonify({"status": "started"})


@api_bp.route("/refresh/status")
def refresh_status():
    return jsonify({
        "running": _refresh_status["running"],
        "result": _refresh_status["result"],
        "message": _refresh_status["message"],
    })


# ── Connection management ──


@api_bp.route("/api/game-date")
def api_game_date():
    """Return local and remote game dates for staleness check."""
    import queries
    local_date = queries.get_state().get("game_date", "")
    try:
        from statsplusplus.client import statsplus as client
        cfg = _get_cfg()
        slug = cfg.settings.get("statsplus_slug", "")
        cookie = get_statsplus_cookie(cfg.league_dir)
        token = get_statsplus_token(cfg.league_dir)
        if slug and (cookie or token):
            client.configure(slug, cookie, token)
        remote_date = client.get_date().strip()
    except Exception:
        remote_date = None
    return jsonify({"local": local_date, "remote": remote_date})


@api_bp.route("/api/local-export-status")
def api_local_export_status():
    """Age of the newest locally-ingested OOTP export for this league (see
    scripts/local_ingest.py) — feeds a 'last exported' UI badge so a stale
    local export (vs. just re-exporting from OOTP) is visible without
    Forrest having to track it himself."""
    import time
    sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "scripts"))
    from local_ingest import get_freshness

    league_dir = _get_cfg().league_dir
    info = get_freshness(league_dir, league_dir.name)
    newest = info["newest_mtime"]
    now = time.time()
    categories = []
    for c in info["categories"]:
        age_hours = (now - c["mtime"]) / 3600 if c["mtime"] is not None else None
        categories.append({**c, "age_hours": round(age_hours, 1) if age_hours is not None else None})
    if newest is None:
        return jsonify({"newest": None, "age_hours": None, "stale": None,
                         "categories": categories, "access_denied": info["access_denied"]})
    age_hours = (now - newest) / 3600
    return jsonify({
        "newest": newest,
        "age_hours": round(age_hours, 1),
        "stale": age_hours > 24,
        "categories": categories,
        "access_denied": info["access_denied"],
    })


@api_bp.route("/api/session-cookie")
def api_session_cookie():
    """Return current session cookie components + API token for the active league."""
    league_dir = _get_cfg().league_dir
    cookie = get_statsplus_cookie(league_dir) or ""
    sid = ""
    csrf = ""
    for part in cookie.split(";"):
        part = part.strip()
        if part.startswith("sessionid="):
            sid = part[len("sessionid="):]
        elif part.startswith("csrftoken="):
            csrf = part[len("csrftoken="):]
    token = get_statsplus_token(league_dir) or ""
    return jsonify({"session_id": sid, "csrf_token": csrf, "token": token})


@api_bp.route("/api/save-session-cookie", methods=["POST"])
def api_save_session_cookie():
    """Save a new session cookie for the active league."""
    data = request.get_json(silent=True) or {}
    sid = data.get("session_id", "").strip()
    csrf = data.get("csrf_token", "").strip()
    cookie = f"sessionid={sid}" if sid else ""
    if cookie and csrf:
        cookie += f";csrftoken={csrf}"
    try:
        set_statsplus_cookie(cookie, _get_cfg().league_dir)
        return jsonify({"ok": True})
    except Exception as e:
        return jsonify({"ok": False, "error": str(e)})


@api_bp.route("/api/save-token", methods=["POST"])
def api_save_token():
    """Save the StatsPlus API token for the active league."""
    data = request.get_json(silent=True) or {}
    token = (data.get("token") or "").strip()
    try:
        set_statsplus_token(token, _get_cfg().league_dir)
        return jsonify({"ok": True})
    except Exception as e:
        return jsonify({"ok": False, "error": str(e)})


@api_bp.route("/api/test-connection", methods=["POST"])
def api_test_connection():
    """Test the StatsPlus API connection.

    Accepts either a ``token`` or a ``cookie`` in the JSON body (falling back to
    the saved credentials). A token is validated via the documented
    /tokencheck endpoint (returns the team it maps to); a cookie is tested by
    fetching the game date.
    """
    cfg = _get_cfg()
    slug = cfg.settings.get("statsplus_slug", "")
    data = request.get_json(silent=True) or {}
    from statsplusplus.client import statsplus as client

    # Token path (preferred) — validate via /tokencheck.
    token = (data.get("token") or "").strip()
    if not token and "cookie" not in data:
        token = get_statsplus_token(cfg.league_dir)
    if token:
        ok, detail = client.tokencheck(slug, token)
        if not ok:
            return jsonify({"ok": False, "error": f"Token check failed: {detail}"})
        # Token is valid; also report the game date for a friendly confirmation.
        try:
            client.configure(slug, "", token)
            date = client.get_date()
        except Exception:
            date = None
        return jsonify({"ok": True, "method": "token", "team_id": detail, "game_date": date})

    # Cookie path (fallback).
    cookie = (data.get("cookie") or "").strip()
    if not cookie:
        cookie = get_statsplus_cookie(cfg.league_dir)
    if not cookie:
        return jsonify({"ok": False, "error": "No token or cookie configured"})
    try:
        client.configure(slug, cookie, "")
        date = client.get_date()  # cheap, non-rate-limited — do not spend /ratings budget on a test
        return jsonify({"ok": True, "method": "cookie", "game_date": date})
    except client.TokenExpiredError:
        return jsonify({"ok": False, "error": "Token expired or invalid — log in on StatsPlus to refresh it."})
    except client.CookieExpiredError:
        return jsonify({"ok": False, "error": "Cookie expired or invalid — see instructions below to get a fresh one."})
    except Exception as e:
        return jsonify({"ok": False, "error": str(e)[:200]})
