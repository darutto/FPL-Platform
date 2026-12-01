"""Real minutes on the map and the team series; an unknown minute is unknown, never 0 (composable answers, C10b).
Made-up league (``test_composer.world``): Alder Town plays GW1-6."""
from __future__ import annotations

import dataclasses
import datetime as dt

import pytest

from fpl_grounded_assistant import composer, query_tool
from fpl_grounded_assistant import query_tool_v2 as door
from fpl_grounded_assistant.composer import compose
from fpl_grounded_assistant.match_selection import BatchMinutes, Context, select_matches
from fpl_grounded_assistant.query_spec_v2 import parse_spec_v2

from test_composer import block, world


@pytest.fixture(autouse=True)
def _composer_on(monkeypatch):
    monkeypatch.setenv("FPL_COMPOSER", "true")


def league(minutes=None, **extra):
    data = world()
    data.bootstrap["elements"] = [{"id": 1, "web_name": "Quillon", "first_name": "", "second_name": "Quillon",
                                   "team": 1, "element_type": 4, "now_cost": 60, "selected_by_percent": "1.0"}]
    return dataclasses.replace(data, minutes=minutes, **extra)


class ByGameweek:
    """His minutes per gameweek; a gameweek not listed is unknown (None)."""

    def __init__(self, minutes, starts=None):
        self.of, self.starts = minutes, starts or {}

    def minutes(self, element_id, fixture_id, gameweek):
        return self.of.get(gameweek)

    def started(self, element_id, fixture_id, gameweek):
        return self.starts.get(gameweek)


#: GW5 is unknown. He played GW2, 4 and 6; he sat out GW1 and GW3.
KNOWN = {1: 0, 2: 90, 3: 0, 4: 90, 6: 90}


def spec(condition, **match_set):
    return parse_spec_v2({"v": 2, "selection": {"subject": {"clubs": ["Alder Town"]}, "match_set": {
        "players": [{"condition": condition, "player": "Quillon"}], **match_set}}})


def chosen(asked, minutes=ByGameweek(KNOWN)):
    data = league(minutes)
    found = select_matches(asked.selection, Context(data.bootstrap, data.calendar, minutes))
    return [m.gameweek for m in found.matches], [m.gameweek for m in found.unknown]


@pytest.mark.parametrize("condition, matches", [("played_60", [2, 4, 6]), ("absent", [1, 3])])
def test_an_unknown_match_is_in_neither_with_nor_without(condition, matches):
    assert chosen(spec(condition)) == (matches, [5])


def test_an_unknown_start_is_unknown():
    assert chosen(spec("started"), ByGameweek(KNOWN, {2: True, 4: False, 6: True})) == ([2, 6], [1, 3, 5])


def test_of_all_the_unknown_match_keeps_its_slot_and_nothing_older_is_reached():
    """«The last 3, then with him»: GW4-6. GW5 is one of the three, so GW2 is not brought in."""
    assert chosen(spec("played_60", last_matches={"n": 3, "of": "all"})) == ([4, 6], [5])


def test_of_filtered_the_unknown_match_takes_no_slot_and_every_one_skipped_is_named():
    """«The last 3 where he played»: GW5 cannot be judged, so the selection reaches back to GW2 and says GW5."""
    assert chosen(spec("played_60", last_matches={"n": 3, "of": "filtered"})) == ([2, 4, 6], [5])
    # an unknown match older than the span is not part of the answer
    older = {2: 90, 3: 0, 4: 90, 5: 90, 6: 90}
    assert chosen(spec("played_60", last_matches={"n": 3, "of": "filtered"}), ByGameweek(older)) == ([4, 5, 6], [])
    # fewer than n could be chosen: the whole history was reached past
    thin = {2: 90, 4: 0, 6: 90}
    assert chosen(spec("played_60", last_matches={"n": 3, "of": "filtered"}), ByGameweek(thin)) == (
        [2, 6], [1, 3, 5])


def test_a_condition_that_fails_settles_it_even_beside_an_unknown_one():
    asked = parse_spec_v2({"v": 2, "selection": {"subject": {"clubs": ["Alder Town"]}, "match_set": {
        "players": [{"condition": "absent", "player": "Quillon"}], "venue": "away"}}})
    assert chosen(asked, ByGameweek({2: 90, 4: 0, 6: 90})) == ([4], [])       # home matches are out regardless


def test_without_him_names_the_unknown_match_as_missing_and_never_draws_it():
    card = compose(spec("absent"), league(ByGameweek(KNOWN)), "en")
    assert card["fallback_level"] == 1
    assert "GW5 no data yet" in block(card, "CoverageLine")["fallback_text"]
    points = {p["gameweek"]: (p["status"], p["text"]) for p in block(card, "MatchBars")["props"]["points"]}
    assert points["GW5"] == ("missing", "—") and points["GW1"][0] == "covered"
    stats = {s["label"]: s["value"]["display"] for s in block(card, "StatGrid")["props"]["stats"]}
    two = compose(parse_spec_v2({"v": 2, "selection": {"subject": {"clubs": ["Alder Town"]}, "match_set": {
        "window": {"kind": "gw", "value": 1}}}}), league(), "en")
    per_match = {s["label"]: s["value"]["display"] for s in block(two, "StatGrid")["props"]["stats"]}
    assert int(stats["Shots"]) == int(per_match["Shots"]) + 3          # GW1 at home and GW3, nothing of GW5


def test_a_team_series_does_not_count_the_unknown_match():
    asked = parse_spec_v2({"v": 2, "selection": {"subject": {"clubs": ["Alder Town"]}, "match_set": {
        "players": [{"condition": "absent", "player": "Quillon"}], "group": {"name": "top_half"}}},
        "computation": {"metric": "team_goals"}})
    card = compose(asked, league(ByGameweek({gw: 0 for gw in (1, 2, 3, 4, 6)})), "en")
    missing = [p for p in block(card, "MatchBars")["props"]["points"] if p["status"] == "missing"]
    total = block(card, "StatGrid")["props"]["stats"][0]["value"]["value"]
    counted = [p for p in block(card, "MatchBars")["props"]["points"] if p["status"] == "covered"]
    assert total == sum(p["size"]["value"] for p in counted) and all(p["text"] == "—" for p in missing)


@pytest.mark.parametrize("computation", [None, {"metric": "team_goals"}], ids=["map", "series"])
def test_when_every_candidate_is_unknown_the_card_is_not_covered_never_no_matches(computation):
    raw = spec("absent").to_dict()
    if computation:
        raw["selection"]["match_set"]["opponent"] = ["Birch City"]
        raw["computation"] = computation
    card = compose(parse_spec_v2(raw), league(ByGameweek({})), "en")
    assert (card["fallback_level"], card["reason"]) == (3, "not_covered")
    assert "no matches" not in card["reading"]["text"]
    assert "no data yet" in block(card, "CoverageLine")["fallback_text"]


def test_through_the_door_all_unknown_is_pending(monkeypatch):
    monkeypatch.setenv("FPL_QUERY_DOOR_V2", "1")
    data, text = league(ByGameweek({})), "Alder Town without Quillon"
    out = query_tool.answer_call(
        {"parts": [{"spec": {"selection": spec("absent").to_dict()["selection"]}, "quotes": [text]}]},
        {**data.bootstrap, "_question": text, "_query_today": dt.date(2026, 10, 10), door.DATA_KEY: data})
    assert out["query"]["parts"][0]["state"] == "pending"


# ------------------------------------------------------------------------------------------------ the loader

class Gw:
    def __init__(self, minutes):
        self.fixture_minutes = {1: minutes}
        self.rows = {}


class Batch:
    def __init__(self, gameweeks, bad=()):
        self.gameweeks, self.bad_metrics = gameweeks, frozenset(bad)


def batch(skip=(), bad=()):
    return Batch({gw: Gw({100 + gw: KNOWN.get(gw, 0)} if KNOWN.get(gw) else {}) for gw in range(1, 7)
                  if gw not in skip}, bad)


class Loader:
    def __init__(self, given):
        self.given, self.asked = given, []

    def __call__(self, gameweeks):
        self.asked.append(gameweeks)
        return BatchMinutes(self.given)


def test_the_engines_batch_is_loaded_for_the_card_and_a_gameweek_it_lacks_is_unknown():
    loader = Loader(batch(skip=(5,)))
    card = compose(spec("absent"), league(load_minutes=loader), "en")
    assert card["fallback_level"] == 1 and "GW5 no data yet" in block(card, "CoverageLine")["fallback_text"]
    assert len(loader.asked) == 1 and set(range(1, 7)) <= set(loader.asked[0])


def test_minutes_that_failed_the_sum_check_are_unknown():
    card = compose(spec("absent"), league(load_minutes=Loader(batch(bad=("minutes",)))), "en")
    assert (card["fallback_level"], card["reason"]) == (3, "not_covered")


def test_a_card_with_no_player_condition_loads_nothing():
    loader = Loader(batch())
    asked = parse_spec_v2({"v": 2, "selection": {"subject": {"clubs": ["Alder Town"]}}})
    assert compose(asked, league(load_minutes=loader), "en")["fallback_level"] == 1 and loader.asked == []


def test_a_source_that_cannot_be_had_stays_not_executable():
    def broken(_gameweeks):
        raise RuntimeError("down")

    card = compose(spec("absent"), league(load_minutes=broken), "en")
    assert (card["fallback_level"], card["reason"]) == (4, "player_minutes_source")


def test_the_server_loads_through_the_query_engines_cache(monkeypatch):
    asked = []

    class Cache:
        def load(self, gameweeks, bootstrap):
            asked.append(tuple(gameweeks))
            return batch()

    from fpl_grounded_assistant import player_snapshot_zonal, zonal_weakness
    monkeypatch.setattr(player_snapshot_zonal, "get_fixture_states", lambda _b: ([], "test"))
    monkeypatch.setattr(zonal_weakness, "_load_shots", lambda _s: None)
    data = composer.server_data({"teams": [], "events": [], query_tool.CACHE_KEY: Cache()}, "es")
    assert asked == [] and data.minutes is None
    assert data.load_minutes((1, 2)).minutes(1, 101, 1) is not None and asked == [(1, 2)]


def test_on_a_complete_batch_nothing_is_unknown():
    """v1 and the ranking over a v2 set require every gameweek: no None reaches them."""
    data = league()
    for condition in ("played_60", "absent"):
        found = select_matches(spec(condition).selection,
                               Context(data.bootstrap, data.calendar, BatchMinutes(batch())))
        assert found.unknown == () and found.matches
