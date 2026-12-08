"""A tap edits the card on screen: it never turns it into another kind of card (composable answers, C10c).
Synthetic v1 data (``query_golden/world.json``) and the composer's made-up shots."""
from __future__ import annotations

import pytest

from fpl_grounded_assistant.composer import ComposeData, compose
from fpl_grounded_assistant.match_selection import calendar_from_batch
from fpl_grounded_assistant.query_spec_v2 import parse_spec_v2, to_v1
from fpl_grounded_assistant.query_taps_v2 import apply_tap_v2

from test_composer import world as shots_world
from test_engine_on_selector import world


@pytest.fixture(autouse=True)
def _composer_on(monkeypatch):
    monkeypatch.setenv("FPL_COMPOSER", "true")


def data():
    bootstrap, batch = world()
    return ComposeData(bootstrap, calendar_from_batch(batch), batch=batch)


def club():
    return data().bootstrap["teams"][0]["name"]


def tap(card, path, value):
    """The UI's round trip: the card's own spec, one tap, composed again."""
    return apply_tap_v2(parse_spec_v2(card["spec"]), path, value)


def series_of_a_group():
    return compose(parse_spec_v2({"v": 2, "selection": {"subject": {"kind": "team", "clubs": [club()]},
                                                        "match_set": {"group": {"name": "top_half"}}},
                                  "computation": {"metric": "team_goals"}}), data(), "en")


def option(card, label):
    return next(a["tap"] for part in card["reading"]["parts"] for a in part["alternatives"] if a["label"] == label)


def test_all_opponents_on_a_series_stays_a_series_over_the_season_and_the_group_brings_the_card_back():
    first = series_of_a_group()
    assert (first["template"], first["spec"]["presentation"]["template_hint"]) == ("series", "series")
    taken = option(first, "All opponents")
    spec = tap(first, taken["path"], taken["value"])
    to_v1(spec)                                       # v1 can say it now: that is what used to change the card
    wide = compose(spec, data(), "en")
    assert wide["template"] == "series" and wide["fallback_level"] == first["fallback_level"]
    assert [b["id"] for b in wide["blocks"]] == [b["id"] for b in first["blocks"]]

    def bars(card):
        return next(b for b in card["blocks"] if b["id"] == "MatchBars")["props"]["points"]

    assert len(bars(wide)) > len(bars(first))         # every opponent now
    again = compose(tap(wide, "selection.match_set.group", {"name": "top_half"}), data(), "en")
    assert again == first


def test_a_team_ranking_of_one_club_never_turns_into_a_series():
    first = compose(parse_spec_v2({"v": 2, "selection": {"subject": {"kind": "team", "clubs": [club()]}},
                                   "computation": {"metric": "team_goals"}}), data(), "en")
    assert (first["template"], first["spec"]["presentation"]["template_hint"]) == ("ranking", "ranking")
    edited = compose(tap(first, "selection.match_set.last_matches", {"n": 5, "of": "all"}), data(), "en")
    assert (edited["template"], edited["fallback_level"]) == ("refusal", 4)


@pytest.mark.parametrize("path, value", [
    ("computation.metric", "team_expected_goals"),           # not a score metric
    ("selection.subject.clubs", []),                          # no single club
])
def test_an_edit_a_series_cannot_draw_is_refused_never_a_ranking(path, value):
    card = compose(tap(series_of_a_group(), path, value), data(), "en")
    assert (card["template"], card["fallback_level"]) == ("refusal", 4), card["reason"]
    assert card["chips"] and not [b for b in card["blocks"] if b["id"] in ("StatTable", "MatchBars")]


def test_a_shot_filter_tapped_on_a_series_stays_a_series_from_the_shot_store():
    """C12b: the shot filter now applies (the shot store's goals); it stays a series, never a ranking."""
    source = shots_world()
    first = compose(parse_spec_v2({"v": 2, "selection": {"subject": {"kind": "team", "clubs": ["Alder Town"]},
                                                         "match_set": {"last_matches": {"n": 5, "of": "all"}}},
                                   "computation": {"metric": "team_goals"},
                                   "presentation": {"template_hint": "series"}}), source, "en")
    assert first["template"] == "series"
    card = compose(tap(first, "selection.events.outcome", ["goal"]), source, "en")
    assert (card["template"], card["fallback_level"], card["reason"]) == ("series", 1, None)
    assert [b for b in card["blocks"] if b["id"] == "MatchBars"]
    assert not [b for b in card["blocks"] if b["id"] == "StatTable"]


def test_the_no_club_chip_offers_a_ranking_that_really_runs():
    refused = compose(tap(series_of_a_group(), "selection.subject.clubs", []), data(), "en")
    offered = compose(parse_spec_v2(refused["chips"][0]["spec"]), data(), "en")
    assert offered["template"] == "ranking" and offered["fallback_level"] == 1


def cards():
    club_name = club()
    team = {"kind": "team", "clubs": [club_name]}
    specs = {
        "series": {"selection": {"subject": team, "match_set": {"group": {"name": "top_half"}}},
                   "computation": {"metric": "team_goals"}},
        "ranking": {"selection": {"subject": {"kind": "player"}}, "computation": {"metric": "total_points"}},
        "team_ranking": {"selection": {"subject": {"kind": "team"}}, "computation": {"metric": "team_goals"}},
        "comparison": {"selection": {"subject": team, "match_set": {"window": {"kind": "gw_range", "value": [1, 3]}},
                                     "compare_to": {"window": {"kind": "gw_range", "value": [4, 6]}}},
                       "computation": {"metric": "team_goals", "shape": "comparison"}},
    }
    return {name: (raw, data) for name, raw in specs.items()} | {
        "map": ({"selection": {"subject": {"clubs": ["Alder Town"]}, "match_set": {"venue": "home"}}}, shots_world)}


@pytest.mark.parametrize("name", sorted(cards()))
def test_every_reading_line_alternative_keeps_the_cards_template_or_refuses(name):
    raw, source = cards()[name]
    first = compose(parse_spec_v2({"v": 2, **raw}), source(), "en")
    taps = [a["tap"] for part in first["reading"]["parts"] for a in part["alternatives"]]
    assert taps or name == "comparison"       # its reading line offers none today: a pill is tapped directly
    taps += [{"path": "selection.match_set.venue", "value": "home"},
             {"path": "selection.match_set.venue", "value": "away"}] if name == "comparison" else []   # a period tap
    # would set both sides alike, which the parser refuses
    for chosen in taps:
        edited = compose(tap(first, chosen["path"], chosen["value"]), source(), "en")
        assert edited["template"] in (first["template"], "refusal"), (chosen, edited["template"], edited["reason"])
        for again in [a["tap"] for part in edited["reading"]["parts"] for a in part["alternatives"]]:
            third = compose(tap(edited, again["path"], again["value"]), source(), "en")
            assert third["template"] in (first["template"], "refusal"), (chosen, again, third["template"])
