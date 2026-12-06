"""C11c: one off-shape key next to ``parts`` never drops the whole door v2 call. Synthetic data only."""
from __future__ import annotations

import json

import pytest

from fpl_grounded_assistant.query_spec_v2 import parse_spec_v2
from fpl_grounded_assistant.query_taps_v2 import followup

from test_query_door_v2 import _no_paid_call, club, part, run, states  # noqa: F401 -- the raiser stays on

TWO = "Alder Town shots. Cedar Rovers shots"


def two():
    return [part(club("Alder Town"), "Alder Town shots"), part(club("Cedar Rovers"), "Cedar Rovers shots")]


def envelope(out):
    return out["query_audit"].get("envelope")


def test_context_ignored_that_is_not_a_list_is_dropped_and_the_parts_run(monkeypatch):
    out = run(monkeypatch, TWO, two(), context_ignored={"quote": "SECRET-IGNORED"})
    assert states(out) == ["answered", "answered"]
    assert envelope(out) == [{"key": "context_ignored", "outcome": "dropped"}]
    assert out["query"]["context_ignored"] == []


@pytest.mark.parametrize("kind", ["made_up_kind", 7])
def test_an_unknown_report_kind_holds_back_only_the_part_it_points_at(monkeypatch, kind):
    out = run(monkeypatch, TWO, two(), not_expressible=[{"kind": kind, "quote": "SECRET-Q", "part": 0}])
    assert [(p["state"], p["reason"]) for p in out["query"]["parts"]] == [
        ("pending", "invalid_report:unknown_kind"), ("answered", None)]
    assert envelope(out) == [{"key": "not_expressible", "outcome": "unknown_kind_dropped"}]
    assert out["query"]["not_expressible"] == []


def test_an_unknown_report_kind_with_no_part_sinks_nothing_and_known_reports_stay(monkeypatch):
    out = run(monkeypatch, TWO, two(), not_expressible=[{"kind": "made_up_kind", "quote": "x"},
                                                       {"kind": "streak", "quote": "streaks", "part": 1}])
    assert [(p["state"], p["reason"]) for p in out["query"]["parts"]] == [
        ("answered", None), ("not_supported", "streak")]


def test_top_level_quotes_with_one_part_are_lifted_into_it(monkeypatch):
    out = run(monkeypatch, "Alder Town shots", [{"spec": club("Alder Town"), "quotes": []}],
              quotes=["Alder Town shots"])
    assert states(out) == ["answered"]
    assert out["query"]["parts"][0]["quotes"] == ["Alder Town shots"]
    assert envelope(out) == [{"key": "quotes", "outcome": "lifted"}]


def test_top_level_quotes_with_several_parts_are_dropped(monkeypatch):
    out = run(monkeypatch, TWO, two(), quotes=["SECRET-QUOTE"])
    assert states(out) == ["answered", "answered"]
    assert envelope(out) == [{"key": "quotes", "outcome": "dropped"}]


def _context():
    return parse_spec_v2({**club("Alder Town", opponent=["Birch City"]), "v": 2}).to_dict()


def test_a_legal_top_level_cleared_on_a_follow_up_with_one_part_is_lifted(monkeypatch):
    stated = {"selection": {"match_set": {"venue": "home"}}}
    out = run(monkeypatch, "At home, any opponent", [part(stated, "at home")], context=_context(),
              followup_of_card=True, cleared=["selection.match_set.opponent"])
    assert states(out) == ["answered"]
    assert out["query"]["parts"][0]["spec"] == followup(
        _context(), stated, ("selection.match_set.opponent",)).to_dict()
    assert envelope(out) == [{"key": "cleared", "outcome": "lifted"}]


@pytest.mark.parametrize("cleared", [["not.a.pill"], "selection.match_set.opponent"])
def test_an_illegal_top_level_cleared_is_dropped_and_the_delta_still_runs(monkeypatch, cleared):
    stated = {"selection": {"match_set": {"venue": "home"}}}
    out = run(monkeypatch, "And at home?", [part(stated, "at home")], context=_context(),
              followup_of_card=True, cleared=cleared)
    assert states(out) == ["answered"]
    assert out["query"]["parts"][0]["spec"] == followup(_context(), stated).to_dict()
    assert envelope(out) == [{"key": "cleared", "outcome": "dropped"}]


def test_top_level_cleared_with_several_parts_is_dropped_never_guessed(monkeypatch):
    out = run(monkeypatch, TWO, two(), cleared=["selection.match_set.opponent"])
    assert states(out) == ["answered", "answered"]
    assert envelope(out) == [{"key": "cleared", "outcome": "dropped"}]


def test_the_audit_holds_no_values(monkeypatch):
    out = run(monkeypatch, TWO, two(), context_ignored="SECRET-A", quotes=["SECRET-B"],
              not_expressible=[{"kind": "SECRET-C", "quote": "SECRET-D", "part": 1}], cleared=["SECRET-E"])
    assert states(out) == ["answered", "pending"]
    assert "SECRET" not in json.dumps(out["query_audit"])
    assert all(set(e) == {"key", "outcome"} for e in envelope(out))


@pytest.mark.parametrize("call", [
    {"parts": "nope", "context_ignored": 3, "not_expressible": "x", "quotes": 4},
    {"parts": [], "context_ignored": {}, "quotes": 1},
    {"parts": [part(club("Alder Town"), "Alder Town")], "something_else": 1},
])
def test_a_truly_malformed_call_still_asks_for_rephrasing(monkeypatch, call):
    parts = call.pop("parts")
    out = run(monkeypatch, "Alder Town shots", parts, **call)
    assert out["query"]["parts"] == []
    assert out["query"]["message"] == "I did not quite get that. Can you say it another way?"


@pytest.mark.parametrize("kind", ["single_value", "difference_list"])
def test_the_kinds_the_probe_saw_are_known_and_hold_back_their_part_as_not_supported(monkeypatch, kind):
    out = run(monkeypatch, TWO, two(), not_expressible=[{"kind": kind, "quote": "q", "part": 0}])
    assert [(p["state"], p["reason"]) for p in out["query"]["parts"]] == [("not_supported", kind), ("answered", None)]
    assert envelope(out) is None
