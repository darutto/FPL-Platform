"""A player ranking over a v2 match set (composable answers, C9a): ``select_matches`` chooses the matches, the v1
engine does the arithmetic. Synthetic league only (``query_golden/world.json``)."""
from __future__ import annotations

import copy
import datetime as dt

import pytest

from fpl_grounded_assistant import query_tool
from fpl_grounded_assistant import query_tool_v2 as door
from fpl_grounded_assistant.composer import ComposeData, compose
from fpl_grounded_assistant.match_selection import BatchMinutes, Context, calendar_from_batch, select_matches
from fpl_grounded_assistant.query_engine import COMPLETE, run_query, selector_gameweeks
from fpl_grounded_assistant.query_spec import parse_spec
from fpl_grounded_assistant.query_spec_v2 import over_selector, parse_spec_v2

from test_engine_on_selector import world


@pytest.fixture(autouse=True)
def _composer_on(monkeypatch):
    monkeypatch.setenv("FPL_COMPOSER", "true")


def spec(match_set, metric="total_points", subject=None, **computation):
    return parse_spec_v2({"v": 2, "selection": {"subject": subject or {"kind": "player"}, "match_set": match_set},
                          "computation": {"metric": metric, "top_n": 20, **computation}})


def data():
    bootstrap, batch = world()
    return ComposeData(bootstrap, calendar_from_batch(batch), minutes=None, batch=batch)


def run(asked, given=None):
    given = given or data()
    v1, over = over_selector(asked)
    wanted = selector_gameweeks(over, given.bootstrap, given.calendar)
    return run_query(v1, given.bootstrap, given.batch, match_set=over, gameweeks=wanted)


def table(card):
    return next(b for b in card["blocks"] if b["id"] == "StatTable")["props"]


LAST_5 = {"last_matches": {"n": 5, "of": "all"}}


@pytest.mark.parametrize("metric", ["total_points", "assists", "goals_scored"])
def test_a_ranking_over_each_clubs_last_5_answers(metric):
    card = compose(spec(LAST_5, metric), data(), "en")
    assert (card["template"], card["fallback_level"], card["reason"]) == ("ranking", 1, None)
    assert table(card)["rows"]
    assert card["reading"]["text"].count("Last 5") == 1 and "Season" not in card["reading"]["text"]


def test_it_reads_exactly_the_matches_the_selector_names():
    given = data()
    asked = spec(LAST_5)
    expected = select_matches(asked.selection, Context(given.bootstrap, given.calendar, BatchMinutes(given.batch)))
    result = run(asked, given)
    assert result.state == COMPLETE and result.selected == expected
    assert result.gameweeks == tuple(sorted({m.gameweek for m in expected.matches}))


def test_each_players_total_is_the_sum_over_his_clubs_selected_matches():
    """By hand from the batch: his rows in the gameweeks whose match of his club the selector chose."""
    given = data()
    result = run(spec(LAST_5), given)
    chosen: dict[int, set[int]] = {}
    for m in result.selected.matches:
        chosen.setdefault(m.team, set()).add(m.gameweek)
    team_of = {e["id"]: e["team"] for e in given.bootstrap["elements"]}
    assert result.rows
    for row in result.rows:
        weeks = chosen[team_of[row.id]]
        total = sum(given.batch.gameweeks[gw].rows.get(row.id, {}).get("total_points", 0) for gw in weeks)
        assert row.value == total, row.name


def test_a_last_5_that_is_the_whole_season_gives_v1s_own_numbers():
    """With n at least the matches played, the set is the season: the same rows as v1 over the same venue-like
    club-side counting (``result`` has no rows of its own, so season v1 is the yardstick)."""
    given = data()
    over = run(spec({"last_matches": {"n": 38, "of": "all"}}), given)
    plain = run_query(parse_spec({"metric": "total_points", "top_n": 20}), given.bootstrap, given.batch)
    assert over.state == plain.state == COMPLETE
    assert [(r.id, r.value) for r in over.rows] == [(r.id, r.value) for r in plain.rows]


@pytest.mark.parametrize("operator", ["per_match", "per_90", "per_million"])
def test_v1s_operators_apply(operator):
    result = run(spec(LAST_5, "total_points", operator=operator))
    assert result.state == COMPLETE and result.rows and result.spec.operator == operator


def test_the_subjects_club_and_position_still_filter():
    given = data()
    team = given.bootstrap["teams"][0]
    result = run(spec(LAST_5, subject={"kind": "player", "clubs": [team["name"]], "positions": ["MID"]}), given)
    assert result.state == COMPLETE and result.rows
    assert {(r.club, r.position) for r in result.rows} == {(team["short_name"], "MID")}


def test_an_opponent_and_a_group_run_too():
    given = data()
    rival = given.bootstrap["teams"][1]["name"]
    for match_set in ({"opponent": [rival]}, {"group": {"name": "top_half"}}):
        card = compose(spec(match_set), given, "es")
        assert (card["template"], card["fallback_level"]) == ("ranking", 1), (match_set, card["reason"])
        assert rival in card["reading"]["text"] or "mitad de arriba" in card["reading"]["text"]


def test_players_whose_club_has_no_match_in_the_set_are_not_listed_with_zeros():
    given = data()
    rival = given.bootstrap["teams"][1]
    result = run(spec({"opponent": [rival["name"]]}, top_n=20), given)
    playing = {m.team for m in result.selected.matches}
    team_of = {e["id"]: e["team"] for e in given.bootstrap["elements"]}
    assert result.rows and rival["id"] not in playing
    assert {team_of[r.id] for r in result.rows} <= playing


def test_a_player_condition_takes_its_minutes_from_the_engines_batch():
    """The card's own minutes source is empty here (as on the server): the engine's batch answers."""
    given = data()
    asked = spec({"last_matches": {"n": 5, "of": "filtered"},
                  "players": [{"condition": "played_60", "player": "SubjectAld"}]})
    result = run(asked, given)
    assert result.state == COMPLETE and result.selected.matches
    card = compose(asked, given, "en")
    assert card["fallback_level"] == 1 and "SubjectAld" in card["reading"]["text"]


@pytest.mark.parametrize("asked", [
    {"metric": "team_expected_goals", "kind": "team"},            # team grain: out of this slice
    {"metric": "total_points", "kind": "player", "shape": "comparison"},
    {"metric": "now_cost", "kind": "player"},                     # today's value has no match set
])
def test_what_is_outside_the_slice_is_still_refused(asked):
    selection = {"subject": {"kind": asked["kind"]}, "match_set": dict(LAST_5)}
    computation = {"metric": asked["metric"]}
    if asked.get("shape") == "comparison":
        computation["shape"] = "comparison"
        selection["compare_to"] = {"venue": "home"}
    card = compose(parse_spec_v2({"v": 2, "selection": selection, "computation": computation}), data(), "en")
    assert card["fallback_level"] >= 3 and not [b for b in card["blocks"] if b["id"] == "StatTable"]


def test_the_v1_path_is_untouched_without_a_v2_set():
    given = data()
    asked = parse_spec({"metric": "total_points", "match_set": [{"pred": "last_n", "value": 5}]})
    before = run_query(asked, given.bootstrap, given.batch)
    assert before.selected is None
    assert over_selector(spec({"venue": "home"})) is None        # v1 can say it: to_v1 stays the path
    assert before == run_query(asked, copy.deepcopy(given.bootstrap), given.batch, match_set=None)


def test_the_engine_refuses_a_v2_set_for_anything_else():
    given = data()
    with pytest.raises(ValueError):
        run_query(parse_spec({"metric": "team_goals"}), given.bootstrap, given.batch,
                  match_set=spec(LAST_5).selection.match_set, gameweeks=(1,))


def test_through_the_door_the_ranking_is_answered(monkeypatch):
    monkeypatch.setenv("FPL_QUERY_DOOR_V2", "1")
    given = data()
    text = "Most assists in the last 5"
    out = query_tool.answer_call(
        {"parts": [{"spec": {"selection": {"subject": {"kind": "player"}, "match_set": LAST_5},
                             "computation": {"metric": "assists"}}, "quotes": [text]}]},
        {**given.bootstrap, "_question": text, "_query_today": dt.date(2026, 10, 10), door.DATA_KEY: given,
         "_query_locale": "en"})
    found = out["query"]["parts"][0]
    assert (found["state"], found["card"]["template"]) == ("answered", "ranking")


def test_a_double_gameweek_the_v2_set_cuts_in_half_is_unavailable_never_split():
    """The world's double gameweek: home-only keeps one of a club's two matches in it, and the batch has one row
    for both. Through the selector path the answer is v1's own refusal, with no table."""
    given = data()
    asked = spec({"last_matches": {"n": 38, "of": "all"}, "venue": "home"})
    result = run(asked, given)
    assert (result.state, result.reason) == ("data_unavailable", "double_gameweek_split") and not result.rows
    doubled = {gw for gw in result.missing_gameweeks
               for team in {m.team for m in result.selected.matches}
               if sum(team in (f["team_h"], f["team_a"]) for f in given.batch.gameweeks[gw].fixtures) > 1}
    assert result.missing_gameweeks and doubled == set(result.missing_gameweeks)
    card = compose(asked, given, "en")
    assert (card["fallback_level"], card["reason"]) == (3, "double_gameweek_split")
    assert not [b for b in card["blocks"] if b["id"] == "StatTable"]
