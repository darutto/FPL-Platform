"""A stated field is applied or refused, never dropped (composable answers, C9-0). Made-up league only."""
from __future__ import annotations

import dataclasses
import datetime as dt

import pytest

from fpl_grounded_assistant import query_tool
from fpl_grounded_assistant import query_tool_v2 as door
from fpl_grounded_assistant.composer import WORDS, compose
from fpl_grounded_assistant.query_spec import QuerySpecError
from fpl_grounded_assistant.query_spec_v2 import (PATHS, Computation, MatchSet, Selection, Subject, parse_spec_v2,
                                                  to_v1, unsayable)

from test_composer import block, world

BASE = {"v": 2, "selection": {"subject": {"kind": "player"}}, "computation": {"metric": "total_points"}}
MAPPED, REFUSED = "mapped", "refused"
WITH_SUBJECT = {"clubs": ["Alder Town"]}

#: Every field of a v2 spec -> (what must happen in to_v1, a patch that states it). ``base`` overrides BASE when
#: the field needs another grain or shape to be stated at all.
CASES: dict[str, tuple] = {
    "subject.kind": (MAPPED, {"selection": {"subject": {"kind": "team"}}, "computation": {"metric": "team_goals"}}),
    "subject.clubs": (MAPPED, {"selection": {"subject": {"kind": "player", "clubs": ["Alder Town"]}}}),
    "subject.positions": (MAPPED, {"selection": {"subject": {"kind": "player", "positions": ["DEF"]}}}),
    "subject.players": (REFUSED, {"selection": {"subject": {"kind": "player", "players": ["Someone"]}}}),
    "subject.my_squad": (REFUSED, {"selection": {"subject": {"kind": "player", "my_squad": True}}}),
    "selection.versus": (REFUSED, {"selection": {"versus": ["Alder Town", "Birch City"]}}),
    "selection.side": (REFUSED, {"selection": {"side": "against"}}),
    "selection.events": (REFUSED, {"selection": {"events": {"outcome": ["goal"]}}}),
    "selection.population": (MAPPED, {"selection": {"population": [{"field": "price", "op": "lt", "value": 7}]}}),
    "selection.compare_to": (MAPPED, {"selection": {"match_set": {"venue": "home"}, "compare_to": {"venue": "away"}},
                                      "computation": {"metric": "total_points", "shape": "comparison"}}),
    "match_set.window": (MAPPED, {"selection": {"match_set": {"window": {"kind": "last_n", "value": 3}}}}),
    "match_set.last_matches": (REFUSED, {"selection": {"match_set": {"last_matches": {"n": 5, "of": "all"}}}}),
    "match_set.opponent": (REFUSED, {"selection": {"match_set": {"opponent": ["Birch City"]}}}),
    "match_set.group": (REFUSED, {"selection": {"match_set": {"group": {"name": "top6"}}}}),
    "match_set.venue": (MAPPED, {"selection": {"match_set": {"venue": "home"}}}),
    "match_set.result": (MAPPED, {"selection": {"match_set": {"result": "win"}}}),
    "match_set.players": (MAPPED, {"selection": {"match_set": {"players": [{"condition": "absent",
                                                                            "player": "Someone"}]}}}),
    "computation.metric": (MAPPED, {"computation": {"metric": "goals_scored"}}),
    "computation.operator": (MAPPED, {"computation": {"metric": "total_points", "operator": "per_90"}}),
    "computation.metric_minus": (MAPPED, {"computation": {"metric": "goals_scored", "operator": "minus",
                                                          "metric_minus": "expected_goals"}}),
    "computation.metric_plus": (MAPPED, {"computation": {"metric": "goals_scored", "operator": "plus",
                                                         "metric_plus": "assists"}}),
    "computation.area": (MAPPED, {"selection": {"subject": {"kind": "team"}},
                                  "computation": {"metric": "team_zone_xg_conceded", "area": "flank_left"}}),
    "computation.shape": (MAPPED, {"selection": {"match_set": {"venue": "home"}, "compare_to": {"venue": "away"}},
                                   "computation": {"metric": "total_points", "shape": "comparison"}}),
    # C11b: side-by-side axes v1 has no way to say; composer_side applies them (test_composer_side).
    "computation.metrics": (REFUSED, {"computation": {"metric": "goals_scored", "shape": "comparison",
                                                      "metrics": ["expected_goals"]}}),
    "computation.split_by": (REFUSED, {"computation": {"metric": "goals_scored", "shape": "comparison",
                                                       "split_by": "body_part"}}),
    "computation.order": (MAPPED, {"computation": {"metric": "total_points", "order": "asc"}}),
    "computation.top_n": (MAPPED, {"computation": {"metric": "total_points", "top_n": 3}}),
}


@pytest.fixture(autouse=True)
def _composer_on(monkeypatch):
    monkeypatch.setenv("FPL_COMPOSER", "true")


def test_every_field_of_the_contract_has_a_case():
    """A new field in the contract fails here until someone says whether to_v1 applies it or refuses it."""
    declared = ({f"subject.{f.name}" for f in dataclasses.fields(Subject)}
                | {f"selection.{f.name}" for f in dataclasses.fields(Selection) if f.name not in ("subject",
                                                                                                  "match_set")}
                | {f"match_set.{f.name}" for f in dataclasses.fields(MatchSet)}
                | {f"computation.{f.name}" for f in dataclasses.fields(Computation)})
    assert declared == set(CASES)


def _spec(patch):
    selection = {**BASE["selection"], **patch.get("selection", {})}
    return parse_spec_v2({"v": 2, "selection": selection, "computation": patch.get("computation", BASE["computation"])})


@pytest.mark.parametrize("name", sorted(CASES))
def test_to_v1_applies_a_stated_field_or_refuses_it(name):
    wanted, patch = CASES[name]
    spec = _spec(patch)
    if wanted == REFUSED:
        with pytest.raises(QuerySpecError):
            to_v1(spec)
        return
    assert to_v1(spec) != to_v1(parse_spec_v2(BASE))          # it left a mark on what runs


def test_the_subjects_clubs_and_positions_are_v1s_row_filters():
    spec = parse_spec_v2({"v": 2, "selection": {"subject": {"kind": "player", "clubs": ["Birch City", "Alder Town"],
                                                            "positions": ["DEF"]}},
                          "computation": {"metric": "total_points"}})
    assert [f.to_dict() for f in to_v1(spec).filters] == [
        {"field": "position", "op": "eq", "value": "DEF"},
        {"field": "club", "op": "in", "value": ["Alder Town", "Birch City"]}]


# ------------------------------------------------------------------------------------------- every path of a card

MAP_LOST = {
    "subject.players": {"subject": {"kind": "player", "players": ["P10", "P21"]}},
    "subject.positions": {"subject": {"clubs": ["Alder Town"], "positions": ["DEF"]}},
    "compare_to": {"subject": WITH_SUBJECT, "compare_to": {"venue": "away"}},
}
#: side and events are the shot store's since C12b (test_composer_shots): a computation that states them is answered.
SERIES_LOST = {
    "population": {"population": [{"field": "club", "op": "eq", "value": "Alder Town"}]},
    "subject.players": {"subject": {"kind": "team", "players": ["Someone"]}},
}


def _refused(card, lost, lang="en"):
    assert (card["fallback_level"], card["reason"], card["template"]) == (4, "not_expressible", "refusal")
    assert [b["id"] for b in card["blocks"]] == ["ReadingLine", "SummaryLine"]        # no number at all
    assert WORDS[lang]["fields"][lost] in block(card, "SummaryLine")["fallback_text"]
    assert card["chips"] and parse_spec_v2(card["chips"][0]["spec"])


@pytest.mark.parametrize("lost", sorted(MAP_LOST))
def test_a_map_never_draws_over_a_field_it_cannot_apply(lost):
    spec = parse_spec_v2({"v": 2, "selection": MAP_LOST[lost]})
    assert lost in unsayable(spec, "map")
    _refused(compose(spec, world(), "en"), lost)


@pytest.mark.parametrize("lost", sorted(SERIES_LOST))
def test_a_team_series_never_sums_over_a_field_it_cannot_apply(lost):
    selection = {"subject": {"kind": "team"}, "match_set": {"opponent": ["Birch City"]}, **SERIES_LOST[lost]}
    spec = parse_spec_v2({"v": 2, "selection": selection, "computation": {"metric": "team_goals"}})
    _refused(compose(spec, world(), "en"), lost)


# ----------------------------------------------------------------------------------- a map's player is its shooter

def _map(selection):
    return compose(parse_spec_v2({"v": 2, "selection": selection}), world(), "en")


def test_a_maps_subject_player_is_the_shooter_filter():
    by_subject = _map({"subject": {"kind": "player", "clubs": ["Alder Town"], "players": ["P10"]}})
    by_events = _map({"subject": WITH_SUBJECT, "events": {"shooter": "P10"}})
    every = _map({"subject": WITH_SUBJECT})
    assert by_subject["fallback_level"] == 1
    shots = block(by_subject, "ShotMap")["props"]["shots"]
    assert shots and {s["player"] for s in shots} == {"P10"}
    assert len(shots) < len(block(every, "ShotMap")["props"]["shots"])
    for block_id in ("ShotMap", "StatGrid", "MatchBars"):
        assert block(by_subject, block_id) == block(by_events, block_id)
    assert by_subject["spec"]["selection"]["subject"]["players"] == ["P10"]      # the spec stays as stated
    both = _map({"subject": {"clubs": ["Alder Town"], "players": ["p10"]}, "events": {"shooter": "P10"}})
    assert both["fallback_level"] == 1


def test_a_maps_subject_player_and_another_shooter_are_refused():
    _refused(_map({"subject": {"clubs": ["Alder Town"], "players": ["P10"]}, "events": {"shooter": "P11"}}),
             "subject.players")


@pytest.mark.parametrize("selection", [
    {"subject": {"kind": "player", "players": ["Nobody Atall"]}},
    {"subject": WITH_SUBJECT, "events": {"shooter": "Nobody Atall"}},
], ids=["as_subject", "as_shooter"])
def test_a_name_the_shot_store_never_holds_is_said_never_drawn_as_zero_shots(monkeypatch, selection):
    card = _map(selection)
    assert (card["fallback_level"], card["reason"]) == (4, "shooter_not_found")
    assert [b["id"] for b in card["blocks"]] == ["ReadingLine", "SummaryLine"]
    assert "Nobody Atall" in block(card, "SummaryLine")["fallback_text"] and parse_spec_v2(card["chips"][0]["spec"])
    monkeypatch.setenv("FPL_QUERY_DOOR_V2", "1")
    data, text = world(), "Nobody Atall shots"
    out = query_tool.answer_call(
        {"parts": [{"spec": {"selection": selection}, "quotes": [text]}], "context_ignored": [{"quote": text}]},
        {**data.bootstrap, "_question": text, "_query_today": dt.date(2026, 10, 10), door.DATA_KEY: data})
    assert out["query"]["parts"][0]["state"] == "pending" and out["status"] != "ok"


def test_a_known_shooter_with_no_shot_in_the_selection_is_a_real_zero():
    card = _map({"subject": {"clubs": ["Alder Town"], "players": ["P2g"]}, "match_set": {"venue": "home"}})
    assert card["fallback_level"] == 1 and block(card, "ShotMap")["props"]["shots"] == []


# ------------------------------------------------------------------------------- a team series is one club's total

@pytest.mark.parametrize("clubs", [[], ["Alder Town", "Birch City"]], ids=["no_club", "two_clubs"])
def test_a_team_series_never_adds_clubs_into_one_total(clubs):
    spec = parse_spec_v2({"v": 2, "selection": {"subject": {"kind": "team", "clubs": clubs},
                                                "match_set": {"opponent": ["Cedar Rovers"]}},
                          "computation": {"metric": "team_goals"}})
    assert "subject.clubs" in unsayable(spec, "series")
    card = compose(spec, world(), "en")
    _refused(card, "subject.clubs")
    offered = [parse_spec_v2(c["spec"]) for c in card["chips"]]
    if clubs:
        assert [c["label"] for c in card["chips"]] == clubs
        assert all(len(s.selection.subject.clubs) == 1 and not unsayable(s, "series") for s in offered)
    else:
        assert to_v1(offered[0]).shape == "list"                    # every club apart, which v1 can rank


def test_what_a_card_can_apply_is_still_answered():
    plain = parse_spec_v2({"v": 2, "selection": {"subject": WITH_SUBJECT, "side": "against",
                                                 "events": {"outcome": ["goal"]}}})
    assert compose(plain, world(), "en")["fallback_level"] == 1
    series = parse_spec_v2({"v": 2, "selection": {"subject": WITH_SUBJECT,
                                                  "match_set": {"opponent": ["Birch City"]}},
                            "computation": {"metric": "team_goals"}})
    assert compose(series, world(), "en")["fallback_level"] == 2
    assert set(PATHS) == {"v1", "series", "map", "player"}


@pytest.mark.parametrize("spec, expected", [
    ({"selection": {"subject": {"kind": "player", "players": ["Nobody Atall", "P10"]}}},
     ("not_supported", "not_expressible", "not_expressible")),
    # C12b: a shot filter on a player ranking keeps its own reason (never answered)
    ({"selection": {"subject": {"kind": "player"}, "events": {"outcome": ["goal"]}},
      "computation": {"metric": "total_points"}},
     ("not_supported", "shot_filter_player_grain", "unsupported_metric")),
    # C12b: a row filter on a shot count
    ({"selection": {"subject": {"kind": "team", "clubs": ["Alder Town"]}, "side": "for",
                    "population": [{"field": "club", "op": "eq", "value": "Alder Town"}]},
      "computation": {"metric": "team_shots"}},
     ("not_supported", "shots_population", "not_expressible")),
], ids=["map_of_two_players", "ranking_over_a_shot_filter", "shot_count_with_a_row_filter"])
def test_through_the_door_a_dropped_field_is_not_supported_never_answered(monkeypatch, spec, expected):
    monkeypatch.setenv("FPL_QUERY_DOOR_V2", "1")
    data = world()
    text = "Nobody Atall goals"
    out = query_tool.answer_call(
        {"parts": [{"spec": spec, "quotes": [text]}], "context_ignored": [{"quote": text}]},
        {**data.bootstrap, "_question": text, "_query_today": dt.date(2026, 10, 10), door.DATA_KEY: data})
    found = out["query"]["parts"][0]
    assert (found["state"], found["reason"], found["reason_kind"]) == expected
    assert out["status"] != "ok"
