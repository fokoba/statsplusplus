"""Selective v1.26 ports: real migrations and failed/successful refresh boundaries."""
import json
from types import SimpleNamespace

import pytest

from statsplusplus.data import db, refresh
from statsplusplus.data.ratings_history import snapshot_current_ratings


def test_affiliate_history_survives_options_without_foreign_or_minor_stats(tmp_path):
    config = tmp_path / "config"
    config.mkdir()
    settings = config / "league_settings.json"
    settings.write_text(json.dumps({"primary_league_id": 200,
        "minor_leagues": [{"lid": 225}], "milb_league_map": {"230": {}}}))
    db.init_schema(tmp_path)
    conn = db.get_connection(tmp_path)
    conn.execute("INSERT INTO league_meta VALUES(1,200)")
    # Primary, AAA, AA, NPB, foreign minors, free agent, legacy unknown.
    for pid, lid in enumerate((200, 225, 230, 228, 240, 0, None), 1):
        conn.execute("INSERT INTO players(player_id,player_league_id) VALUES(?,?)", (pid, lid))
        for table in ("batting_stats", "pitching_stats", "fielding_stats"):
            conn.execute(f"INSERT INTO {table}(player_id,year,team_id,league_id) VALUES(?,1955,6,NULL)", (pid,))
    for table in ("batting_stats", "pitching_stats", "fielding_stats"):
        conn.execute(f"INSERT INTO {table}(player_id,year,team_id,league_id) VALUES(2,1956,19,225)")
    conn.commit()
    conn.close()
    db.init_schema(tmp_path)
    db.init_schema(tmp_path)
    conn = db.get_connection(tmp_path)
    for table in ("batting_stats", "pitching_stats", "fielding_stats"):
        rows = conn.execute(f"SELECT player_id,year FROM mlb_{table}").fetchall()
        assert {(r[0], r[1]) for r in rows} == {(p, 1955) for p in (1, 2, 3, 6, 7)}
    # Membership can grow after migration; don't stop backfilling at the first row.
    settings.write_text(json.dumps({"minor_leagues": [{"lid": 229}]}))
    db._backfill_affiliate_leagues(conn)
    assert {r[0] for r in conn.execute("SELECT league_id FROM affiliate_leagues")} == {225, 229, 230}
    conn.close()


def test_affiliates_are_not_guessed_from_foreign_stat_rows(tmp_path):
    db.init_schema(tmp_path)
    conn = db.get_connection(tmp_path)
    conn.execute("INSERT INTO batting_stats(player_id,year,team_id,league_id) VALUES(1,1955,1,228)")
    db._backfill_affiliate_leagues(conn)
    assert conn.execute("SELECT count(*) FROM affiliate_leagues").fetchone()[0] == 0
    conn.close()


def test_new_defense_snapshot_does_not_invent_a_historical_baseline(tmp_path):
    db.init_schema(tmp_path)
    conn = db.get_connection(tmp_path)
    conn.execute("INSERT INTO ratings_history(player_id,snapshot_date,cntct) VALUES(1,'1956-06-11',40)")
    conn.execute("INSERT INTO ratings(player_id,snapshot_date,cntct,ofr,c_frm,pot_cf) VALUES(1,'1956-06-18',45,70,55,65)")
    snapshot_current_ratings(conn)
    assert tuple(conn.execute("SELECT ofr,c_frm,pot_cf FROM ratings_history WHERE snapshot_date='1956-06-11'").fetchone()) == (None, None, None)
    assert tuple(conn.execute("SELECT ofr,c_frm,pot_cf FROM ratings_history WHERE snapshot_date='1956-06-18'").fetchone()) == (70, 55, 65)
    conn.close()


@pytest.fixture
def pipeline(tmp_path, monkeypatch):
    from statsplusplus.data import exclusions, roster_sync
    from statsplusplus.utils import logging as log_setup
    config = tmp_path / "config"
    config.mkdir()
    state_path = config / "state.json"
    state_path.write_text(json.dumps({"game_date": "1956-06-17", "refreshed_game_date": "1956-06-17",
                                     "my_team_id": 6, "custom_setting": "preserve"}))
    monkeypatch.setattr(refresh, "BASE", tmp_path)
    monkeypatch.setattr(refresh, "get_league_dir", lambda: tmp_path)
    monkeypatch.setattr(refresh, "_cfg", SimpleNamespace(year=1956, my_team_id=6))
    monkeypatch.setattr(refresh.client, "get_date", lambda: "1956-06-18")
    monkeypatch.setattr(log_setup, "setup_logging", lambda *a: None)
    monkeypatch.setattr(refresh.sys, "argv", ["refresh"])
    monkeypatch.setattr(refresh, "acquire_refresh_lock", lambda *a, **kw: (True, "test"))
    monkeypatch.setattr(refresh, "release_refresh_lock", lambda *a: None)
    monkeypatch.setattr(refresh, "refresh_league", lambda *a, **kw: None)
    monkeypatch.setattr(exclusions, "purge_excluded", lambda *a: None)
    monkeypatch.setattr(roster_sync, "apply_on40_from_latest_export", lambda *a: None)
    for name in ("_run_calibrate", "_run_evaluation_engine", "_run_fv_calc"):
        monkeypatch.setattr(refresh, name, lambda: None)
    return state_path


@pytest.mark.parametrize("failed_stage", ["_run_calibrate", "_run_evaluation_engine", "_run_fv_calc"])
def test_failed_model_stage_can_be_retried_on_the_same_date(pipeline, monkeypatch, failed_stage):
    def fail():
        raise RuntimeError("test stage failure")
    monkeypatch.setattr(refresh, failed_stage, fail)
    with pytest.raises(RuntimeError, match="stage failure"):
        refresh.main()
    assert refresh._stored_game_date() == ""
    state = json.loads(pipeline.read_text())
    assert state["game_date"] == "1956-06-18" and state["custom_setting"] == "preserve"
    monkeypatch.setattr(refresh, failed_stage, lambda: None)
    refresh.main()
    assert refresh._stored_game_date() == "1956-06-18"


def test_data_only_pull_does_not_claim_models_are_fresh(pipeline, monkeypatch):
    monkeypatch.setattr(refresh.sys, "argv", ["refresh", "--no-fv"])
    refresh.main()
    assert refresh._stored_game_date() == ""


def test_calibration_failure_propagates(monkeypatch):
    import subprocess
    monkeypatch.setattr(subprocess, "run", lambda *a, **kw:
                        SimpleNamespace(stdout="", stderr="test calibration failure", returncode=1))
    with pytest.raises(RuntimeError, match="calibrate failed"):
        refresh._run_calibrate()


def test_engine_failure_propagates(monkeypatch):
    from statsplusplus.data import evaluation_engine
    monkeypatch.setattr(refresh, "_init_schema", lambda *a: None)
    def fail(**kwargs):
        raise RuntimeError("test engine failure")
    monkeypatch.setattr(evaluation_engine, "run", fail)
    with pytest.raises(RuntimeError, match="engine failure"):
        refresh._run_evaluation_engine()
