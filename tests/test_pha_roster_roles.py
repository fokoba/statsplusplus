"""Manual role ordering must survive composite-based candidate ordering."""
from team_queries import _order_manual_depth_entries
from pha_roster_plan import pitcher_roles, SEED


def test_utility_backup_stays_ahead_of_defensive_emergency_option():
    rows = [{"pid": 25314}, {"pid": 24790}, {"pid": 26113}]
    roles = {24790: "starter", 26113: "bench", 25314: "bench"}
    ordered = _order_manual_depth_entries(rows, roles, {26113: .08, 25314: .02})
    assert [p["pid"] for p in ordered] == [24790, 26113, 25314]


def test_corner_outfield_primary_backup_stays_first():
    rows = [{"pid": 25180}, {"pid": 25260}, {"pid": 27407}]
    roles = {27407: "starter", 25260: "bench", 25180: "bench"}
    ordered = _order_manual_depth_entries(rows, roles, {25260: .05, 25180: .02})
    assert [p["pid"] for p in ordered] == [27407, 25260, 25180]


def test_pinned_pitching_shares_preserve_the_workload_budget():
    for pos, entries in pitcher_roles().items():
        total = sum(spec[2] for spec in SEED.values() if spec[1] == pos)
        for pid, (_, share, _) in entries.items():
            assert abs(share * total - SEED[pid][2]) < .0001
        assert abs(sum(r[1] for r in entries.values()) - 1) < .0001
