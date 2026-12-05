"""Door v2 (C6f): selection keys the model flattens to the spec root, normalised at the model-input boundary only.
Synthetic clubs; the provider raiser of test_query_door_v2 stays on (autouse fixture imported below)."""
from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from fpl_grounded_assistant import card_route
from fpl_grounded_assistant import composer as composer_mod
from fpl_grounded_assistant import query_tool_v2 as door
from fpl_grounded_assistant.query_door_v2_text import QUERY_V2_PARAMETERS
from fpl_grounded_assistant.query_spec_v2 import parse_spec_v2
from fpl_grounded_assistant.query_taps_v2 import followup

from test_composer import world
from test_query_door_v2 import _no_paid_call, club, part, run, states  # noqa: F401 -- autouse raiser

NESTED = {"selection": {"subject": {"kind": "team", "clubs": ["Alder Town"]}, "match_set": {"venue": "home"}}}
FLAT = {"selection": {"subject": {"kind": "team", "clubs": ["Alder Town"]}}, "match_set": {"venue": "home"}}


def audit_keys(out, index=0):
    return out["query_audit"]["parts"][index]["normalized_keys"]


def test_a_flattened_key_is_moved_and_answers_as_the_nested_spec(monkeypatch):
    flat = run(monkeypatch, "Alder Town shots at home", [part(FLAT, "Alder Town shots at home")])
    nested = run(monkeypatch, "Alder Town shots at home", [part(NESTED, "Alder Town shots at home")])
    assert states(flat) == ["answered"]
    assert flat["query"]["parts"][0]["spec"] == nested["query"]["parts"][0]["spec"]
    assert audit_keys(flat) == [{"key": "match_set", "outcome": "moved"}]
    assert audit_keys(nested) == []


def test_the_same_value_in_both_places_is_kept_once(monkeypatch):
    spec = {**NESTED, "match_set": {"venue": "home"}}
    out = run(monkeypatch, "Alder Town shots at home", [part(spec, "Alder Town shots at home")])
    assert states(out) == ["answered"]
    assert audit_keys(out) == [{"key": "match_set", "outcome": "deduped"}]


def test_different_values_in_both_places_block_the_part_and_pick_neither(monkeypatch):
    spec = {**NESTED, "match_set": {"venue": "away"}}
    out = run(monkeypatch, "Alder Town shots", [part(spec, "Alder Town shots"), part(club("Cedar Rovers"),
                                                                                       "Cedar Rovers")])
    found = out["query"]["parts"][0]
    assert (found["state"], found["reason"], found["spec"]) == ("pending", "invalid_spec:conflicting_key", None)
    assert states(out)[1] == "answered"
    assert audit_keys(out) == [{"key": "match_set", "outcome": "conflict"}]


@pytest.mark.parametrize("key", ["subject", "window", "metric", "nonsense"])
def test_a_root_key_off_the_closed_list_is_still_unknown(monkeypatch, key):
    spec = {**NESTED, key: {"x": 1}}
    out = run(monkeypatch, "Alder Town shots", [part(spec, "Alder Town shots")])
    assert out["query"]["parts"][0]["reason"] == "invalid_spec:unknown_key"
    assert audit_keys(out) == []


def test_quotes_inside_the_spec_are_merged_into_the_part(monkeypatch):
    spec = {**NESTED, "quotes": ["at home", "Alder Town shots"]}
    out = run(monkeypatch, "Alder Town shots at home", [part(spec, "Alder Town shots")])
    found = out["query"]["parts"][0]
    assert found["state"] == "answered" and found["quotes"] == ["Alder Town shots", "at home"]
    assert audit_keys(out) == [{"key": "quotes", "outcome": "merged"}]


def test_unclear_inside_the_spec_is_lifted_and_a_different_one_conflicts(monkeypatch):
    spec = {"selection": {"subject": {"kind": "team"}}, "computation": {"metric": "team_zone_xg_conceded"},
            "unclear": {"field": "zone"}}
    lifted = run(monkeypatch, "Which defence concedes most from there", [part(spec, "from there")])
    assert lifted["query"]["parts"][0]["reason"] == "unclear_zone"
    assert audit_keys(lifted) == [{"key": "unclear", "outcome": "lifted"}]
    clash = run(monkeypatch, "Which defence concedes most from there",
                [part(spec, "from there", unclear={"field": "subject"})])
    assert clash["query"]["parts"][0]["reason"] == "invalid_spec:conflicting_key"


ZONE = [{"field": "zone", "op": "eq", "value": "flank_left"}]
RANKING = {"selection": {"subject": {"kind": "team"}}, "computation": {"metric": "team_zone_xg_conceded"}}


@pytest.mark.parametrize("spec", [
    {**RANKING, "population": ZONE},                                                      # moved
    {**RANKING, "selection": {**RANKING["selection"], "population": ZONE}},               # already nested
])
def test_a_zone_in_the_population_is_never_turned_into_an_area(monkeypatch, spec):
    out = run(monkeypatch, "Which defence concedes most down the left", [part(spec, "down the left")])
    found = out["query"]["parts"][0]
    assert (found["state"], found["reason"], found["spec"]) == ("pending", "invalid_spec:bad_value", None)


def test_compare_to_moved_into_an_edit_is_still_refused(monkeypatch):
    context = parse_spec_v2({**club("Alder Town"), "v": 2}).to_dict()
    stated = {"selection": {}, "compare_to": {"venue": "away"}}
    out = run(monkeypatch, "And away?", [part(stated, "away")], context=context, followup_of_card=True)
    assert out["query"]["parts"][0]["reason"] == "invalid_spec:unknown_key"
    assert audit_keys(out) == [{"key": "compare_to", "outcome": "moved"}]


def test_an_edit_that_leaves_the_selection_alone_sends_an_empty_one(monkeypatch):
    context = parse_spec_v2({**club("Alder Town", venue="home"), "v": 2}).to_dict()
    stated = {"selection": {}, "presentation": {"reading": "short"}}
    out = run(monkeypatch, "Give me your take", [part(stated, "your take")], context=context, followup_of_card=True)
    assert states(out) == ["answered"]
    assert out["query"]["parts"][0]["spec"] == followup(context, stated).to_dict()


def test_card_rejects_a_flattened_spec_as_it_does_today(monkeypatch):
    import fpl_server  # noqa: PLC0415

    data = world()
    monkeypatch.setenv("FPL_COMPOSER", "true")
    monkeypatch.delenv("FPL_INTERNAL_TOKEN", raising=False)
    monkeypatch.setattr(fpl_server, "_bootstrap", dict(data.bootstrap))
    monkeypatch.setattr(fpl_server, "_CARD_LIMIT", card_route.WindowLimit(5, 60.0))
    monkeypatch.setattr(composer_mod, "server_data", lambda bootstrap, lang="es": data)
    client = TestClient(fpl_server.app)
    nested = client.post("/card", json={"kind": "compose", "locale": "en", "spec": {**NESTED, "v": 2}})
    flat = client.post("/card", json={"kind": "compose", "locale": "en", "spec": {**FLAT, "v": 2}})
    assert nested.status_code == 200, nested.text
    assert flat.status_code == 422


def test_the_spec_schema_closes_its_root_and_requires_the_selection():
    spec = QUERY_V2_PARAMETERS["properties"]["parts"]["items"]["properties"]["spec"]
    assert spec["additionalProperties"] is False and spec["required"] == ["selection"]
    assert set(spec["properties"]) == {"selection", "computation", "presentation", "cleared"}


def test_the_normaliser_never_writes_values_to_the_audit():
    _, log, _ = door._normalize_part({"spec": {**FLAT, "quotes": ["Alder Town secret"]}, "quotes": []})
    assert all(set(e) == {"key", "outcome"} for e in log)
    assert "Alder" not in repr(log)


# ------------------------------------------------------------------------------------- C6g: redundant position row

def ranked(population, positions=("DEF",)):
    return {"selection": {"subject": {"kind": "player", "positions": list(positions)}, "population": population},
            "computation": {"metric": "expected_assists"}}


@pytest.mark.parametrize("value, positions", [("DEF", ["DEF"]), (["DEF"], ["DEF"]), (["MID", "DEF"], ["DEF", "MID"])])
def test_a_position_row_that_repeats_the_subject_is_dropped(value, positions):
    raw = {"spec": ranked([{"field": "position", "op": "eq", "value": value},
                           {"field": "price", "op": "le", "value": 5.0}], positions), "quotes": []}
    part, log, problem = door._normalize_part(raw)
    assert problem is None
    assert part["spec"]["selection"]["population"] == [{"field": "price", "op": "le", "value": 5.0}]
    assert log == [{"key": "population", "outcome": "deduped_position"}]
    assert raw["spec"]["selection"]["population"][0]["field"] == "position"        # the input is never mutated


@pytest.mark.parametrize("row, positions", [
    ({"field": "position", "op": "eq", "value": "MID"}, ["DEF"]),                  # differs
    ({"field": "position", "op": "in", "value": ["DEF"]}, ["DEF"]),                # op not eq
    ({"field": "position", "op": "not", "value": "DEF"}, ["DEF"]),
    ({"field": "position", "op": "eq", "value": ["DEF", "MID"]}, ["DEF"]),         # partial overlap
    ({"field": "position", "op": "eq", "value": "DEF"}, []),                       # no subject positions
])
def test_any_other_position_row_is_kept_as_it_is(row, positions):
    raw = {"spec": ranked([row], positions), "quotes": []}
    part, log, _ = door._normalize_part(raw)
    assert part["spec"]["selection"]["population"] == [row] and log == []


def test_a_dropped_position_row_answers_as_the_spec_without_it(monkeypatch):
    spec = {"selection": {"subject": {"kind": "player", "positions": ["DEF"]},
                          "population": [{"field": "position", "op": "eq", "value": "DEF"}]},
            "computation": {"metric": "goals_scored"}}
    bare = {**spec, "selection": {**spec["selection"], "population": []}}
    out = run(monkeypatch, "Defenders with the most goals", [part(spec, "Defenders with the most goals")])
    plain = run(monkeypatch, "Defenders with the most goals", [part(bare, "Defenders with the most goals")])
    got, want = out["query"]["parts"][0], plain["query"]["parts"][0]
    assert (got["state"], got["reason"], got["spec"]) == (want["state"], want["reason"], want["spec"])
    assert not got["spec"]["selection"].get("population")
    assert "DEF" not in repr(audit_keys(out))
