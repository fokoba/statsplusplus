"""Agreed PHA roles through June 25, 1956; workloads are editable planning estimates.

These describe the current 25, not an automatic ranking of the organization.
The depth-chart assignments are saved in depth_chart_roles; the same workloads
and responsibility notes feed Moneyball and the team views.
"""

BASE_RHP_SHARE = 3986 / 6028
SEED = {
    24747: ("SP1", "SP", 360, None),
    25181: ("SP2", "SP", 300, None),
    23856: ("SP3", "SP", 240, None),
    26188: ("SP4", "SP", 170, None),
    23718: ("High-leverage middle relief", "RP", 65, None),
    25360: ("High-leverage middle relief", "RP", 55, None),
    23601: ("Middle relief", "RP", 65, None),
    23663: ("Middle relief", "RP", 45, None),
    24627: ("Long relief / secondary middle relief", "RP", 65, None),
    23937: ("Low-leverage long relief", "RP", 28, None),
    23752: ("C vs R", "C", 375, .88),
    22403: ("C vs L", "C", 231, .31),
    24700: ("Everyday 1B", "1B", 550, BASE_RHP_SHARE),
    25260: ("1B/LF/RF backup / PH vs R", "1B", 100, .90),
    24790: ("Everyday 2B", "2B", 530, BASE_RHP_SHARE),
    26113: ("Utility infield", "2B", 90, BASE_RHP_SHARE),
    23770: ("Everyday 3B", "3B", 550, BASE_RHP_SHARE),
    25253: ("Everyday SS", "SS", 530, BASE_RHP_SHARE),
    25314: ("Defensive SS / emergency infield", "SS", 30, BASE_RHP_SHARE),
    25180: ("LF vs L", "LF", 206, .10),
    23672: ("LF vs R", "LF", 400, .95),
    24366: ("LF backup / PH / PR", "LF", 164, BASE_RHP_SHARE),
    25625: ("CF vs R", "CF", 400, .95),
    26097: ("CF vs L", "CF", 206, .10),
    27407: ("Everyday RF", "RF", 550, BASE_RHP_SHARE),
}

FIELD_MIX = {
    25260: {"1B": .40, "LF": .30, "RF": .30},
    26113: {"2B": .50, "3B": .50},
    25314: {"SS": .90, "2B": .05, "3B": .05},
}

RESPONSIBILITIES = {
    24747: "SP1; frontline starter, workload managed by fatigue.",
    25181: "SP2; frontline starter, lower stamina requires fatigue monitoring.",
    23856: "SP3; regular rotation work and innings length.",
    26188: "SP4; rotation depth and schedule-driven starts.",
    23718: "High-leverage MR; use more often. No fixed ninth-inning restriction.",
    25360: "Primary left-handed high-leverage MR; use more often.",
    23601: "MR; use more often, with setup/stopper flexibility.",
    23663: "MR; normal usage, with higher-leverage flexibility.",
    24627: "Primary LR; secondary MR and second left-handed bullpen option.",
    23937: "Low-leverage LR; avoid high leverage. Replaces Austin on the active roster.",
    23752: "Starting catcher vs R; backup vs L. Preserve catcher coverage when pinch hitting.",
    22403: "Starting catcher vs L; rests Key, otherwise backup catcher.",
    24700: "Everyday first baseman against both hands.",
    25260: "PH1 vs R / PH4 vs L; backup 1B, LF and RF; PR4 against either hand.",
    24790: "Everyday 2B; leadoff against both hands.",
    26113: "Primary backup 2B/3B; PH4 vs R / PH2 vs L; PR3 against either hand.",
    23770: "Everyday 3B; covers 1B vs L when Nate Miller rests, with Hartman at 3B.",
    25253: "Everyday shortstop; emergency second-base coverage.",
    25314: "Defensive SS replacement and backup; emergency 2B/3B. Not a regular PH.",
    25180: "Starting LF vs L; PH2 vs R; backup LF and primary RF backup vs L.",
    23672: "Starting LF vs R; PH3 vs L; reserve LF vs L.",
    24366: "Core LF backup; PH3 vs R / PH1 vs L; PR1 vs R / PR2 vs L.",
    25625: "Starting CF and eighth hitter vs R; CF defensive replacement and PR1 vs L.",
    26097: "Starting CF vs L; backup CF and PR2 vs R.",
    27407: "Everyday right fielder against both hands.",
}

# Position -> {player: (role, expected position share for reserves)}.
# Emergency coverage is described above; small shares do not imply scheduled starts.
BATTING_ROLES = {
    "C": {23752: ("platoon_vr", None), 22403: ("platoon_vl", None)},
    "1B": {24700: ("starter", None), 25260: ("bench", .06), 23770: ("bench", .01)},
    "2B": {24790: ("starter", None), 26113: ("bench", .08), 25314: ("bench", .02)},
    "3B": {23770: ("starter", None), 26113: ("bench", .07), 25314: ("bench", .02)},
    "SS": {25253: ("starter", None), 25314: ("bench", .05)},
    "LF": {23672: ("platoon_vr", None), 25180: ("platoon_vl", None),
           24366: ("bench", .06), 25260: ("bench", .05)},
    "CF": {25625: ("platoon_vr", None), 26097: ("platoon_vl", None)},
    "RF": {27407: ("starter", None), 25260: ("bench", .05), 25180: ("bench", .02)},
}


def pitcher_roles():
    """Pinned rotation/bullpen order with shares matching the WAR workload plan."""
    out = {}
    for position in ("SP", "RP"):
        players = [(pid, spec) for pid, spec in SEED.items() if spec[1] == position]
        total = sum(spec[2] for _, spec in players)
        out[position] = {
            pid: ("starter" if position == "SP" else
                  "long_relief" if pid in (24627, 23937) else "middle_relief",
                  spec[2] / total, slot)
            for slot, (pid, spec) in enumerate(players, 1)
        }
    return out


def responsibility_notes(team_id, league_dir):
    return RESPONSIBILITIES if team_id == 6 and league_dir.name.lower() == "ppl" else {}
