"""C12a: a match_set key the model wrote straight under ``selection`` is moved into ``selection.match_set``.
Synthetic data only; the provider raiser stays on."""
from __future__ import annotations

import json

import pytest

from fpl_grounded_assistant import query_tool_v2 as door

from test_query_door_v2 import _no_paid_call, club, part, run, states  # noqa: F401 -- the raiser stays on

TEAM = {"kind": "team", "clubs": ["Alder Town"]}

VALUES = {
    "window": {"kind": "season"},
    "last_matches": {"n": 5, "of": "all"},
    "opponent": ["Birch City"],
    "group": {"name": "top6"},
    "venue": "home",
    "result": "win",
    "players": [{"condition": "absent", "player": "SECRET-PLAYER"}],
}


def flat(**keys):
    return {"selection": {"subject": TEAM, **keys}}


def logged(out, index=0):
    return out["query_audit"]["parts"][index]["normalized_keys"]


def test_the_list_is_the_match_set_schema():
    assert set(door.MATCH_SET_KEYS) == set(VALUES)


@pytest.mark.parametrize("key", list(VALUES))
def test_each_listed_key_is_moved_and_checked_where_it_lands(monkeypatch, key):
    out = run(monkeypatch, "Alder Town shots", [part(flat(**{key: VALUES[key]}), "Alder Town shots")])
    p = out["query"]["parts"][0]
    assert {"key": f"match_set.{key}", "outcome": "moved"} in logged(out)
    assert not (p["reason"] or "").startswith("invalid_spec"), p["reason"]
    if key != "players":                          # a player condition is checked by its own rules, after the move
        assert p["state"] == "answered"
        assert key in p["spec"]["selection"]["match_set"]


def test_the_same_value_in_both_places_is_deduped(monkeypatch):
    spec = {"selection": {"subject": TEAM, "venue": "home", "match_set": {"venue": "home"}}}
    out = run(monkeypatch, "Alder Town shots at home", [part(spec, "Alder Town shots at home")])
    assert states(out) == ["answered"]
    assert logged(out) == [{"key": "match_set.venue", "outcome": "deduped"}]


def test_a_conflict_blocks_only_its_part(monkeypatch):
    bad = {"selection": {"subject": TEAM, "venue": "home", "match_set": {"venue": "away"}}}
    out = run(monkeypatch, "Alder Town shots. Cedar Rovers shots",
              [part(bad, "Alder Town shots"), part(club("Cedar Rovers"), "Cedar Rovers shots")])
    assert [(p["state"], p["reason"]) for p in out["query"]["parts"]] == [
        ("pending", "invalid_spec:conflicting_key"), ("answered", None)]
    assert logged(out) == [{"key": "match_set.venue", "outcome": "conflict"}]


def test_a_root_match_set_collects_a_key_left_under_selection_in_one_pass(monkeypatch):
    spec = {"match_set": {"opponent": ["Birch City"]}, "selection": {"subject": TEAM, "venue": "home"}}
    out = run(monkeypatch, "Alder Town shots at home against Birch City", [part(spec, "Alder Town shots")])
    assert states(out) == ["answered"]
    match_set = out["query"]["parts"][0]["spec"]["selection"]["match_set"]
    assert match_set["venue"] == "home" and match_set["opponent"] == ["Birch City"]
    assert logged(out) == [{"key": "match_set", "outcome": "moved"}, {"key": "match_set.venue", "outcome": "moved"}]


def test_a_key_outside_the_list_is_still_rejected(monkeypatch):
    out = run(monkeypatch, "Alder Town shots", [part(flat(weather="rain"), "Alder Town shots")])
    assert [(p["state"], p["reason"]) for p in out["query"]["parts"]] == [("pending", "invalid_spec:unknown_key")]
    assert logged(out) == []


def test_the_audit_holds_no_values(monkeypatch):
    out = run(monkeypatch, "Alder Town shots", [part(flat(players=VALUES["players"], venue="home"), "x")])
    assert "SECRET" not in json.dumps(out["query_audit"]) and "home" not in json.dumps(logged(out))
    assert all(set(e) == {"key", "outcome"} for e in logged(out))


def test_an_invalid_moved_value_is_rejected_where_it_lands_and_sinks_only_its_part(monkeypatch):
    bad = flat(venue="moon")
    normalized, log, problem = door._normalize_part(part(bad, "x"))
    assert problem is None and log == [{"key": "match_set.venue", "outcome": "moved"}]
    with pytest.raises(door.QuerySpecError) as error:
        door.parse_spec_v2({**normalized["spec"], "v": 2})
    assert error.value.path == "selection.match_set.venue"
    out = run(monkeypatch, "Alder Town shots. Cedar Rovers shots",
              [part(bad, "Alder Town shots"), part(club("Cedar Rovers"), "Cedar Rovers shots")])
    assert [(p["state"], p["reason"]) for p in out["query"]["parts"]] == [
        ("pending", f"invalid_spec:{error.value.code}"), ("answered", None)]
