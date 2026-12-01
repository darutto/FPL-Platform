"""A player condition with no minutes source is not executable (composable answers, C9-1). Made-up league only."""
from __future__ import annotations

import dataclasses
import datetime as dt

import pytest

from fpl_grounded_assistant import query_tool
from fpl_grounded_assistant import query_tool_v2 as door
from fpl_grounded_assistant.composer import compose
from fpl_grounded_assistant.match_selection import Context, select_matches
from fpl_grounded_assistant.query_spec_v2 import parse_spec_v2

from test_composer import block, world

CONDITIONS = ("absent", "played_60", "started")


@pytest.fixture(autouse=True)
def _composer_on(monkeypatch):
    monkeypatch.setenv("FPL_COMPOSER", "true")


def league():
    """The composer's world with one player of Alder Town, and no minutes source (as the server builds it)."""
    data = world()
    data.bootstrap["elements"] = [{"id": 1, "web_name": "Quillon", "first_name": "", "second_name": "Quillon",
                                   "team": 1, "element_type": 4, "now_cost": 60, "selected_by_percent": "1.0"}]
    assert data.minutes is None
    return data


def selection(condition):
    return {"subject": {"clubs": ["Alder Town"]},
            "match_set": {"players": [{"condition": condition, "player": "Quillon"}]}}


class Played:
    """A minutes source: he played every match in full, and started."""

    def minutes(self, element_id, fixture_id, gameweek):
        return 90

    def started(self, element_id, fixture_id, gameweek):
        return True


@pytest.mark.parametrize("condition", CONDITIONS)
def test_the_selector_says_it_cannot_run_the_condition(condition):
    spec = parse_spec_v2({"v": 2, "selection": selection(condition)})
    data = league()
    selected = select_matches(spec.selection, Context(data.bootstrap, data.calendar, None))
    assert selected.not_executable == ("player_minutes_source",) and selected.matches == ()


@pytest.mark.parametrize("computation", [None, {"metric": "team_goals"}], ids=["map", "series"])
@pytest.mark.parametrize("condition", CONDITIONS)
def test_the_card_refuses_never_an_empty_or_a_full_selection(condition, computation):
    raw = {"v": 2, "selection": selection(condition)}
    if computation:
        raw["selection"]["match_set"]["opponent"] = ["Birch City"]      # v1 cannot say it: the series path
        raw["computation"] = computation
    card = compose(parse_spec_v2(raw), league(), "en")
    assert (card["fallback_level"], card["reason"]) == (4, "player_minutes_source")
    assert [b["id"] for b in card["blocks"]] == ["ReadingLine", "SummaryLine"]       # no number, no coverage
    assert "no matches" not in card["reading"]["text"]
    assert parse_spec_v2(card["chips"][0]["spec"]).selection.match_set.players == ()


@pytest.mark.parametrize("condition", CONDITIONS)
def test_through_the_door_it_is_not_supported_never_answered(monkeypatch, condition):
    monkeypatch.setenv("FPL_QUERY_DOOR_V2", "1")
    data, text = league(), "Alder Town Quillon"
    out = query_tool.answer_call(
        {"parts": [{"spec": {"selection": selection(condition)}, "quotes": [text]}]},
        {**data.bootstrap, "_question": text, "_query_today": dt.date(2026, 10, 10), door.DATA_KEY: data})
    found = out["query"]["parts"][0]
    assert (found["state"], found["reason"], found["reason_kind"]) == (
        "not_supported", "player_minutes_source", "unsupported_base")
    assert out["status"] != "ok"


def test_with_a_minutes_source_the_same_cards_are_answered():
    data = dataclasses.replace(league(), minutes=Played())
    with_him = compose(parse_spec_v2({"v": 2, "selection": selection("played_60")}), data, "en")
    without = compose(parse_spec_v2({"v": 2, "selection": selection("absent")}), data, "en")
    assert with_him["fallback_level"] == 1 and block(with_him, "ShotMap")["props"]["shots"]
    assert (without["fallback_level"], without["reason"]) == (3, "no_matches")       # a real empty set
