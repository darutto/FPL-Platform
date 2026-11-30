"""The shot grain on the store manifest (composable answers, PR 2), and consumers unchanged by it. Synthetic only.

Coverage comes from the manifest (``fpl_tactical.strikerapi_manifest``), never from rows and never from the score:
a 0–0 with shots is covered, an own goal with no shot is a confirmed zero, a match the manifest lacks is missing,
a match not played is pending, and a rescheduled match the join left unmapped is missing.
"""
from __future__ import annotations

import pandas as pd
import pytest

from fpl_grounded_assistant.dataset_grains import (CONFIRMED_ZERO, COVERED, MISSING, PENDING, shot_dataset,
                                                   store_shot_source)
from fpl_grounded_assistant.match_selection import Context, select_matches
from fpl_grounded_assistant.query_spec_v2 import parse_spec_v2
from fpl_grounded_assistant.shot_map import team_shot_map
from fpl_tool_runner import run_tool
from test_zonal_provenance import CURRENT_SEASON, _bootstrap_for, _make_store, _pointer

TEAMS = [{"id": 1, "name": "Alder Town", "short_name": "ALD"}, {"id": 2, "name": "Birch City", "short_name": "BIR"},
         {"id": 3, "name": "Cedar Rovers", "short_name": "CED"}, {"id": 4, "name": "Dune United", "short_name": "DUN"},
         {"id": 5, "name": "Elm Park", "short_name": "ELM"}]
IDS = {t["name"]: t["id"] for t in TEAMS}


def fixture(fid, gw, home, away, score, day):
    hs, as_ = score if score is not None else (None, None)
    return {"id": fid, "event": gw, "team_h": IDS[home], "team_a": IDS[away], "team_h_score": hs,
            "team_a_score": as_, "finished": score is not None, "kickoff_time": f"2026-09-{day:02d}T15:00:00Z"}


#   fixture  match  what it is
#   11       101    a 0-0 with shots on both sides                    -> covered
#   12       102    a 1-0 own goal: the "scoring" side took no shot    -> confirmed zero (for Alder)
#   13       --     finished, never ingested                           -> missing
#   14       104    finished and ingested, but the join left it        -> missing (rescheduled, unmapped)
#   15       --     not played yet                                      -> pending
CALENDAR = [
    fixture(11, 1, "Alder Town", "Birch City", (0, 0), 1),
    fixture(12, 2, "Cedar Rovers", "Alder Town", (0, 1), 8),
    fixture(13, 3, "Alder Town", "Dune United", (2, 1), 15),
    fixture(14, 4, "Elm Park", "Alder Town", (1, 1), 22),
    fixture(15, 5, "Alder Town", "Cedar Rovers", None, 29),
]
BOOTSTRAP = {"teams": TEAMS, "elements": [],
             "events": [{"id": gw, "finished": gw <= 4, "is_current": gw == 5} for gw in range(1, 6)]}


def shot(match_id, team, against, home, minute, result="Saved Shot"):
    return {"match_id": match_id, "shooting_team": team, "conceding_team": against, "is_home_shot": home,
            "player": f"P{minute}", "minute": minute, "x": 0.9, "y": 0.5, "xg": 0.1, "situation": "Open Play",
            "shot_type": "Right Foot", "result": result}


SHOTS = pd.DataFrame([
    shot(101, "Alder Town", "Birch City", True, 10), shot(101, "Birch City", "Alder Town", False, 20),
    shot(102, "Cedar Rovers", "Alder Town", True, 30),                           # Alder: none, won by own goal
    shot(104, "Elm Park", "Alder Town", True, 40, "Goal"), shot(104, "Alder Town", "Elm Park", False, 50, "Goal"),
])


def entry(match_id, fixture_id, home, away, sh, sa, final=True):
    return {"match_id": match_id, "fixture_id": fixture_id, "home": home, "away": away, "date": "2026-09-01",
            "ingested_at": "2026-09-03T06:00:00Z", "final": final, "shots_home": sh, "shots_away": sa}


POINTER = {"matches": [
    entry(101, 11, "Alder Town", "Birch City", 1, 1),
    entry(102, 12, "Cedar Rovers", "Alder Town", 1, 0),
    entry(104, None, "Elm Park", "Alder Town", 1, 1),
]}


def alder_season():
    spec = parse_spec_v2({"v": 2, "selection": {"subject": {"clubs": ["Alder Town"]},
                                                "match_set": {"window": {"kind": "season"}}}})
    return select_matches(spec.selection, Context(BOOTSTRAP, CALENDAR))


def test_coverage_per_match_comes_from_the_manifest():
    selected = alder_season()
    data = shot_dataset(selected, store_shot_source(SHOTS, POINTER, IDS))
    assert data.coverage == {11: COVERED, 12: CONFIRMED_ZERO, 13: MISSING, 14: MISSING, 15: PENDING}
    assert data.fixture_ids == {11, 12, 13, 14}
    # rows only from mapped matches, on the side asked
    assert [(r.fixture_id, r.minute) for r in data.rows] == [(11, 10)]


def test_the_other_side_of_the_same_matches():
    data = shot_dataset(alder_season(), store_shot_source(SHOTS, POINTER, IDS), side="against")
    assert data.coverage[11] == COVERED and data.coverage[12] == COVERED
    assert sorted(r.fixture_id for r in data.rows) == [11, 12]


def test_without_a_manifest_nothing_is_covered_and_nothing_is_read_from_rows():
    data = shot_dataset(alder_season(), store_shot_source(SHOTS, {}, IDS))
    assert data.rows == ()
    assert all(state in (MISSING, PENDING) for state in data.coverage.values())


def test_a_match_not_yet_final_in_the_manifest_is_not_vouched_for():
    pointer = {"matches": [entry(101, 11, "Alder Town", "Birch City", 1, 1, final=False)]}
    assert shot_dataset(alder_season(), store_shot_source(SHOTS, pointer, IDS)).coverage[11] == MISSING


# --------------------------------------------------------------------------------- consumers unchanged

def _manifest_for(df):
    out = []
    for match_id, rows in df.groupby("match_id"):
        home = int(rows["is_home_shot"].sum())
        out.append(entry(int(match_id), None, "Home", "Away", home, len(rows) - home))
    return out


TOOLS = [("get_zonal_weakness", {"team": "Crystal Palace"}),
         ("get_zonal_opportunity", {"opponent": "Crystal Palace"}),     # carries the «Encaje» column
         ("get_player_zonal_outlook", {"player": "Right Poacher"})]


@pytest.mark.parametrize("tool,args", TOOLS)
def test_zonal_tools_answer_the_same_with_the_manifest_in_the_pointer(tmp_path, monkeypatch, tool, args):
    from test_zonal_provenance import _store_df
    boot = _bootstrap_for(CURRENT_SEASON, with_fixtures=True)
    _make_store(tmp_path / "without", monkeypatch, _pointer(CURRENT_SEASON))
    before = run_tool(tool, args, boot)
    _make_store(tmp_path / "with", monkeypatch, {**_pointer(CURRENT_SEASON), "matches": _manifest_for(_store_df())})
    after = run_tool(tool, args, _bootstrap_for(CURRENT_SEASON, with_fixtures=True))
    assert before["status"] == "ok"
    assert after == before


def test_the_team_shot_map_is_the_same_with_the_manifest_in_the_pointer(tmp_path, monkeypatch):
    from test_zonal_provenance import _store_df
    boot = _bootstrap_for(CURRENT_SEASON, with_fixtures=True)
    team = next(t for t in boot["teams"] if t["name"] == "Burnley")
    _make_store(tmp_path / "without", monkeypatch, _pointer(CURRENT_SEASON))
    before = team_shot_map(team["id"], boot)
    _make_store(tmp_path / "with", monkeypatch, {**_pointer(CURRENT_SEASON), "matches": _manifest_for(_store_df())})
    after = team_shot_map(team["id"], _bootstrap_for(CURRENT_SEASON, with_fixtures=True))
    assert before is not None and after == before
