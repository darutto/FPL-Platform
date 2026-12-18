"""Synthetic fresh asks, using the actual parser, player composer and door audit."""
import copy

import pytest

from fpl_grounded_assistant import query_tool_v2 as door
from fpl_grounded_assistant.query_spec import QuerySpecError
from fpl_grounded_assistant.query_spec_v2 import parse_spec_v2
from test_composer_side import players_world, v2
from test_query_door_v2 import _no_paid_call, on  # noqa: F401

GOALS, XG = "goals_scored", "expected_goals"
PLAYER = {"kind": "player", "players": ["StrikerAld"]}


@pytest.mark.parametrize("extras,shape,codes", [
    ([XG], {}, ["infer_comparison"]),
    ([GOALS, XG], {}, ["dedup_metrics", "infer_comparison"]),
    ([GOALS, XG], {"shape": "comparison"}, ["dedup_metrics"]),
    ([XG, XG], {}, ["dedup_metrics", "infer_comparison"]),
    ([XG], {"shape": "comparison"}, []),
])
def test_identical_card_and_spec(monkeypatch, extras, shape, codes):
    on(monkeypatch)
    data = players_world.data()

    def answer(comp):
        spec = v2(PLAYER, comp, {"window": {"kind": "season"}})
        out = door.answer_call_v2({"parts": [{"spec": spec, "quotes": ["StrikerAld"]}]},
                                  {**data.bootstrap, door.DATA_KEY: data, "_question": "StrikerAld"}, "en")
        trace = out["query_audit"]["budget"]["trace"]["parts"][0]
        assert trace["outcome"] == "answered"
        return out["query"]["parts"][0], trace["defaults"]

    expected, defaults = answer({"metric": GOALS, "metrics": [XG], "shape": "comparison"})
    assert defaults == [] and expected["card"]["template"] == "comparison"
    got, changes = answer({"metric": GOALS, "metrics": extras, **shape})
    assert got["spec"] == expected["spec"] and got["card"] == expected["card"]
    paths = {"infer_comparison": "computation.shape", "dedup_metrics": "computation.metrics"}
    assert changes == [{"code": c, "path": paths[c]} for c in codes]


@pytest.mark.parametrize("comp,selection", [
    ({"split_by": "outcome"}, {}),
    ({}, {"compare_to": {"venue": "home"}}),
])
def test_one_explicit_axis(comp, selection):
    raw = v2(PLAYER, {"metric": GOALS, **comp}, **selection)
    before = copy.deepcopy(raw)
    updated, changes = door.compile_measures(raw)
    assert raw == before and changes == [{"code": "infer_comparison", "path": "computation.shape"}]
    assert parse_spec_v2(updated).computation.shape == "comparison"


@pytest.mark.parametrize("subject,comp,error", [
    ({"players": ["A", "B"]}, {"metrics": [XG], "shape": "comparison"}, ("conflict", "computation.comparison_axis")),
    ({"players": ["A", "B"]}, {"metrics": [XG]}, ("conflict", "computation.metrics")),
    (PLAYER, {"metrics": [XG, "assists", "minutes"]}, ("bad_value", "computation.metrics")),
    (PLAYER, {"metrics": [GOALS, XG], "shape": "list"}, ("conflict", "computation.metrics")),
    (PLAYER, {"metrics": [XG], "split_by": "outcome"}, ("conflict", "computation.metrics")),
    (PLAYER, {"metrics": [GOALS], "shape": "comparison"}, ("conflict", "computation.metrics")),
])
def test_strict_errors_unchanged(subject, comp, error):
    raw = v2(subject, {"metric": GOALS, **comp})
    assert door.compile_measures(raw) == (raw, [])
    with pytest.raises(QuerySpecError) as exc:
        parse_spec_v2(raw)
    assert (exc.value.code, exc.value.path) == error


def test_subjects_alone_stay_a_list():
    raw = v2({"players": ["A", "B"]}, {"metric": GOALS})
    assert door.compile_measures(raw) == (raw, [])
    assert parse_spec_v2(raw).computation.shape == "list"
