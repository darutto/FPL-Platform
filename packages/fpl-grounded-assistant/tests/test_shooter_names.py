"""A shooter's name reaches the store's spelling through the shared resolvers (composable answers, C10a).
Made-up players and shots only: the clubs are real names because the zonal bridge maps store club names."""
from __future__ import annotations

import datetime as dt

import pandas as pd
import pytest

from fpl_grounded_assistant import query_tool
from fpl_grounded_assistant import query_tool_v2 as door
from fpl_grounded_assistant.composer import ComposeData, compose
from fpl_grounded_assistant.dataset_grains import store_shot_source
from fpl_grounded_assistant.query_spec_v2 import parse_spec_v2
from fpl_grounded_assistant.shooter_names import roster_of

TEAMS = [{"id": 1, "name": "Arsenal", "short_name": "ARS"}, {"id": 2, "name": "Chelsea", "short_name": "CHE"}]


def player(element_id, first, second, web, team):
    return {"id": element_id, "first_name": first, "second_name": second, "web_name": web, "team": team,
            "element_type": 4, "total_points": 10, "now_cost": 60, "selected_by_percent": "1.0"}


PLAYERS = [
    player(11, "Tarquin", "Vellamont", "Vellamont", 1),        # store writes his full name; 4 shots
    player(12, "Ignatius", "Quorrel", "Quorrel", 1),           # one shot: under the zonal card's minimum
    player(13, "Barnaby", "Thistlewood", "Thistlewood", 1),    # in FPL, no shot in the store
    player(21, "Cedric", "Ombrage", "Ombrage", 2),             # moved: the store has him at Arsenal only
    player(31, "Lucan", "Pemberly", "Pemberly", 1),            # two Pemberlys
    player(32, "Osric", "Pemberly", "Pemberly", 2),
]
SHOOTERS = [("Tarquin Vellamont", "Arsenal", 4), ("Ignatius Quorrel", "Arsenal", 1),
            ("Cedric Ombrage", "Arsenal", 2), ("Lucan Pemberly", "Arsenal", 2), ("Osric Pemberly", "Chelsea", 2),
            ("Only In Store", "Chelsea", 1)]


def world():
    calendar = [{"id": 101, "event": 1, "team_h": 1, "team_a": 2, "team_h_score": 1, "team_a_score": 0,
                 "finished": True, "kickoff_time": "2026-09-01T15:00:00Z"}]
    rows = [{"match_id": 9001, "shooting_team": team, "conceding_team": "Chelsea" if team == "Arsenal" else "Arsenal",
             "is_home_shot": team == "Arsenal", "player": name, "minute": 10 + k, "x": 0.85, "y": 0.5, "xg": 0.1,
             "situation": "Open Play", "shot_type": "Right Foot", "result": "Saved Shot"}
            for name, team, n in SHOOTERS for k in range(n)]
    frame = pd.DataFrame(rows)
    pointer = {"matches": [{"match_id": 9001, "fixture_id": 101, "home": "Arsenal", "away": "Chelsea", "date": "",
                            "ingested_at": "", "final": True,
                            "shots_home": int(frame["is_home_shot"].sum()),
                            "shots_away": int((~frame["is_home_shot"]).sum())}]}
    bootstrap = {"teams": TEAMS, "elements": PLAYERS, "events": [{"id": 1, "finished": True}]}
    return ComposeData(bootstrap, calendar, shots=store_shot_source(frame, pointer, {"Arsenal": 1, "Chelsea": 2}),
                       roster=roster_of(frame))


@pytest.fixture(autouse=True)
def _composer_on(monkeypatch):
    monkeypatch.setenv("FPL_COMPOSER", "true")


def shot_map(shooter, clubs=()):
    return compose(parse_spec_v2({"v": 2, "selection": {"subject": {"clubs": list(clubs)},
                                                        "events": {"shooter": shooter}}}), world(), "en")


def block(card, block_id):
    return next(b for b in card["blocks"] if b["id"] == block_id)


def shooters_on(card):
    return [s["player"] for s in block(card, "ShotMap")["props"]["shots"]]


@pytest.mark.parametrize("written", ["Vellamont", "vellamont", "Tarquin Vellamont", "11"])
def test_a_typed_name_or_an_id_draws_the_stores_player(written):
    card = shot_map(written)
    assert card["fallback_level"] == 1 and shooters_on(card) == ["Tarquin Vellamont"] * 4


def test_a_player_under_the_zonal_cards_minimum_still_has_his_shot():
    assert shooters_on(shot_map("Quorrel")) == ["Ignatius Quorrel"]


def test_a_player_with_no_shot_on_record_is_said_so_with_the_matches_named():
    card = shot_map("Thistlewood")
    assert (card["fallback_level"], card["reason"]) == (4, "shooter_no_profile")
    assert [b["id"] for b in card["blocks"]] == ["ReadingLine", "SummaryLine", "CoverageLine"]
    assert block(card, "SummaryLine")["fallback_text"] == "No shots on record for Thistlewood in these gameweeks"
    assert "GW1" in block(card, "CoverageLine")["fallback_text"] and parse_spec_v2(card["chips"][0]["spec"])


def test_a_moved_player_the_store_only_has_at_his_old_club_says_why():
    card = shot_map("Ombrage")
    assert (card["fallback_level"], card["reason"]) == (4, "shooter_moved")
    assert "changed clubs" in block(card, "SummaryLine")["fallback_text"]
    assert not [b for b in card["blocks"] if b["id"] == "ShotMap"]


def test_once_a_moved_player_has_a_shot_at_his_new_club_both_clubs_shots_count():
    """His latest club in the store is then his current one, and the filter is by name: «his shots» are his."""
    data = world()
    rows = [{"match_id": match, "shooting_team": team, "conceding_team": other, "is_home_shot": team == home,
             "player": "Cedric Ombrage", "minute": 20, "x": 0.85, "y": 0.5, "xg": 0.1, "situation": "Open Play",
             "shot_type": "Right Foot", "result": "Saved Shot"}
            for match, home, team, other in ((9001, "Arsenal", "Arsenal", "Chelsea"),          # two at his old club
                                             (9001, "Arsenal", "Arsenal", "Chelsea"),
                                             (9002, "Chelsea", "Chelsea", "Arsenal"))]         # one at the new one
    frame = pd.DataFrame(rows)
    pointer = {"matches": [
        {"match_id": 9001, "fixture_id": 101, "home": "Arsenal", "away": "Chelsea", "date": "", "ingested_at": "",
         "final": True, "shots_home": 2, "shots_away": 0},
        {"match_id": 9002, "fixture_id": 102, "home": "Chelsea", "away": "Arsenal", "date": "", "ingested_at": "",
         "final": True, "shots_home": 1, "shots_away": 0}]}
    data.calendar.append({"id": 102, "event": 2, "team_h": 2, "team_a": 1, "team_h_score": 0, "team_a_score": 0,
                          "finished": True, "kickoff_time": "2026-09-08T15:00:00Z"})
    data.bootstrap["events"].append({"id": 2, "finished": True})
    data.shots = store_shot_source(frame, pointer, {"Arsenal": 1, "Chelsea": 2})
    data.roster = roster_of(frame)
    card = compose(parse_spec_v2({"v": 2, "selection": {"events": {"shooter": "Ombrage"}}}), data, "en")
    assert card["fallback_level"] == 1 and shooters_on(card) == ["Cedric Ombrage"] * 3


def test_a_name_of_nobody_is_not_found_and_a_store_only_name_still_matches():
    assert shot_map("Nobody Atall")["reason"] == "shooter_not_found"
    assert shooters_on(shot_map("Only In Store")) == ["Only In Store"]


def test_two_players_of_one_name_are_asked_about_and_each_chip_settles_it():
    card = shot_map("Pemberly")
    assert (card["fallback_level"], card["reason"]) == (4, "shooter_ambiguous")
    assert sorted(c["label"] for c in card["chips"]) == ["Pemberly (ARS)", "Pemberly (CHE)"]
    drawn = {c["label"]: shooters_on(compose(parse_spec_v2(c["spec"]), world(), "en")) for c in card["chips"]}
    assert drawn == {"Pemberly (ARS)": ["Lucan Pemberly"] * 2, "Pemberly (CHE)": ["Osric Pemberly"] * 2}


def test_the_subjects_club_settles_the_tie():
    assert shooters_on(shot_map("Pemberly", clubs=["Arsenal"])) == ["Lucan Pemberly"] * 2


def test_a_subject_player_goes_the_same_way():
    by_subject = compose(parse_spec_v2({"v": 2, "selection": {"subject": {"players": ["Vellamont"]}}}), world(), "en")
    assert shooters_on(by_subject) == ["Tarquin Vellamont"] * 4
    asked = compose(parse_spec_v2({"v": 2, "selection": {"subject": {"players": ["Pemberly"]}}}), world(), "en")
    settled = parse_spec_v2(asked["chips"][0]["spec"])
    assert settled.selection.subject.players == () and settled.selection.events.shooter in ("31", "32")


@pytest.mark.parametrize("written, state", [("Vellamont", "answered"), ("Pemberly", "clarification"),
                                            ("Thistlewood", "pending"), ("Nobody Atall", "pending")])
def test_through_the_door(monkeypatch, written, state):
    monkeypatch.setenv("FPL_QUERY_DOOR_V2", "1")
    data, text = world(), f"{written} shot map"
    out = query_tool.answer_call(
        {"parts": [{"spec": {"selection": {"events": {"shooter": written}}}, "quotes": [text]}]},
        {**data.bootstrap, "_question": text, "_query_today": dt.date(2026, 10, 10), door.DATA_KEY: data})
    found = out["query"]["parts"][0]
    assert found["state"] == state, found["reason"]
    assert state != "clarification" or len(found["chips"]) == 2
