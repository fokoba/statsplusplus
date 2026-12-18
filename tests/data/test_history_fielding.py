"""ratings_history stores fielding ratings (R-I3): schema, migration of an old table, and the refresh write."""
from __future__ import annotations

import sqlite3

from statsplusplus.data import db, refresh


def _old_history_table() -> sqlite3.Connection:
    c = sqlite3.connect(":memory:")
    c.execute("""CREATE TABLE ratings_history (player_id INTEGER, snapshot_date TEXT, ovr INTEGER, pot INTEGER,
                 cntct INTEGER, gap INTEGER, pow INTEGER, eye INTEGER, ks INTEGER, speed INTEGER, stm INTEGER,
                 stf INTEGER, mov INTEGER, ctrl INTEGER, prone TEXT,
                 PRIMARY KEY (player_id, snapshot_date))""")
    return c


def test_migration_adds_fielding_columns_to_an_existing_table() -> None:
    c = _old_history_table()
    db._migrate_ratings_history(c)
    cols = {r[1] for r in c.execute("PRAGMA table_info(ratings_history)")}
    assert set(db.HISTORY_FIELDING_COLS) <= cols
    db._migrate_ratings_history(c)          # idempotent


def test_schema_declares_the_columns_for_new_installs() -> None:
    assert all(f"{col} INTEGER" in db.SCHEMA for col in ("c_frm", "pot_cf", "second_b", "tdp"))


def test_snapshot_writes_fielding_ratings() -> None:
    c = sqlite3.connect(":memory:")
    c.executescript(db.SCHEMA)
    api = {"ID": 7, "Ovr": 50, "Pot": 60, "C": 41, "SS": 55, "2B": 52, "3B": 50, "1B": 60, "LF": 58, "CF": 49,
           "RF": 57, "PotC": 42, "PotCF": 51, "OFA": 61, "IFA": 44, "CArm": 47, "CBlk": 43, "CFrm": 45,
           "IFR": 46, "OFR": 62, "IFE": 48, "OFE": 63, "TDP": 40, "GB": 53}
    refresh._snapshot_ratings_history(c, [api], "2033-04-02")
    row = c.execute("SELECT c, ss, second_b, third_b, first_b, lf, cf, rf, pot_c, pot_cf, ofa, ifa, c_arm, c_blk,"
                    " c_frm, ifr, ofr, ife, ofe, tdp, gb FROM ratings_history WHERE player_id=7").fetchone()
    assert row == (41, 55, 52, 50, 60, 58, 49, 57, 42, 51, 61, 44, 47, 43, 45, 46, 62, 48, 63, 40, 53)
