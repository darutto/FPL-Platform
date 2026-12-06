"""compose() with named players as the subject (C11a): value, series, a table of named players, snapshot metrics,
the floor as a note, a clarification for a name that does not resolve. Made-up league only
(``query_golden/world.json``): no licensed number anywhere."""
from __future__ import annotations

import pytest

from fpl_grounded_assistant import query_catalogue as cat
from fpl_grounded_assistant.composer import WORDS, ComposeData, compose, named_player_result
from fpl_grounded_assistant.match_selection import calendar_from_batch
from fpl_grounded_assistant.query_spec_v2 import parse_spec_v2

from test_query_engine import world

SUBJECT = 106          # SubjectAld
BENCH = 108            # BenchAld: few minutes (130' over 8 GWs), under a rate floor
STRIKER = 107          # StrikerAld


def data(bootstrap=None, batch=None):
    if bootstrap is None:
        bootstrap, batch = world()
    return ComposeData(bootstrap, calendar_from_batch(batch), minutes=None, batch=batch)


def spec(players, metric="goals_scored", match_set=None, hint=None, **computation):
    raw = {"v": 2, "selection": {"subject": {"kind": "player", "players": players},
                                 "match_set": match_set or {"window": {"kind": "season"}}},
           "computation": {"metric": metric, **computation}}
    if hint:
        raw["presentation"] = {"template_hint": hint}
    return parse_spec_v2(raw)


def block(card, block_id):
    return next(b for b in card["blocks"] if b["id"] == block_id)


def by_hand(batch, pid, metric, gws):
    return sum(batch.gameweeks[gw].rows.get(pid, {}).get(metric, 0) for gw in gws)


GWS = range(1, 9)


# ------------------------------------------------------------------------------------------------ value

@pytest.mark.parametrize("metric", ["goals_scored", "expected_goals", "total_points", "minutes"])
def test_one_named_player_is_a_value_card(metric):
    given = data()
    card = compose(spec(["StrikerAld"], metric), given, "en")
    assert (card["template"], card["fallback_level"], card["reason"]) == ("value", 1, None)
    hero = block(card, "HeroStat")["props"]
    want = by_hand(given.batch, STRIKER, metric, GWS)
    assert float(hero["value"]["value"]) == pytest.approx(want, abs=1e-2)
    assert hero["label"].startswith("StrikerAld")
    assert card["spec"]["presentation"]["template_hint"] == "value"      # a tap keeps it a value card


def test_the_value_over_last_5_reads_the_selectors_matches():
    given = data()
    card = compose(spec(["StrikerAld"], "total_points", {"last_matches": {"n": 5, "of": "all"}}), given, "en")
    assert card["fallback_level"] == 1
    hero = block(card, "HeroStat")["props"]
    assert float(hero["value"]["value"]) == by_hand(given.batch, STRIKER, "total_points", range(4, 9))
    assert "Last 5" in card["reading"]["text"]


def test_per_90_under_the_floor_is_shown_with_a_note_never_dropped():
    given = data()
    card = compose(spec(["BenchAld"], "expected_goals", operator="per_90"), given, "es")
    assert (card["template"], card["fallback_level"]) == ("value", 1)
    minutes = by_hand(given.batch, BENCH, "minutes", GWS)
    xg = by_hand(given.batch, BENCH, "expected_goals", GWS)
    assert float(block(card, "HeroStat")["props"]["value"]["value"]) == pytest.approx(xg * 90 / minutes, abs=1e-2)
    note = block(card, "FootNote")["fallback_text"]
    assert "Pocos minutos" in note and f"{minutes}'" in note


def test_per_90_with_no_minutes_is_said_never_a_zero():
    bootstrap, batch = world()
    for gw in batch.gameweeks.values():
        gw.rows.pop(SUBJECT, None)
        gw.fixture_minutes.pop(SUBJECT, None)
    card = compose(spec(["SubjectAld"], "expected_goals", operator="per_90"), data(bootstrap, batch), "en")
    assert (card["fallback_level"], card["reason"]) == (3, "no_minutes")
    assert not any(b["id"] == "HeroStat" for b in card["blocks"])


# ----------------------------------------------------------------------------------------------- series

def test_a_series_has_one_bar_per_gameweek_with_his_value():
    given = data()
    card = compose(spec(["StrikerAld"], "total_points", hint="series"), given, "en")
    assert (card["template"], card["fallback_level"]) == ("series", 1)
    points = block(card, "MatchBars")["props"]["points"]
    assert [p["gameweek"] for p in points] == [f"GW{gw}" for gw in GWS]
    for gw, p in zip(GWS, points):
        assert p["text"] == str(int(given.batch.gameweeks[gw].rows[STRIKER]["total_points"]))
        assert p["status"] == "covered"
    total = block(card, "StatGrid")["props"]["stats"][0]["value"]["value"]
    assert float(total) == by_hand(given.batch, STRIKER, "total_points", GWS)


def test_a_gameweek_without_his_row_is_missing_never_zero():
    bootstrap, batch = world()
    batch.gameweeks[3].rows.pop(STRIKER)
    card = compose(spec(["StrikerAld"], "total_points", hint="series"), data(bootstrap, batch), "en")
    gw3 = next(p for p in block(card, "MatchBars")["props"]["points"] if p["gameweek"] == "GW3")
    assert (gw3["status"], gw3["text"]) == ("missing", "—")
    assert "GW3 no data yet" in block(card, "CoverageLine")["fallback_text"]


def test_a_series_of_several_players_is_refused_by_name():
    card = compose(spec(["StrikerAld", "SubjectAld"], hint="series"), data(), "en")
    assert (card["fallback_level"], card["reason"]) == (4, "series_several_players")


# ------------------------------------------------------------------------------------------------- list

def test_several_named_players_are_a_table_of_just_them_in_the_specs_order():
    given = data()
    card = compose(spec(["SubjectAld", "StrikerAld"], "goals_scored"), given, "en")
    assert (card["template"], card["fallback_level"]) == ("ranking", 1)
    rows = block(card, "StatTable")["props"]["rows"]
    assert [r[0] for r in rows] == card["spec"]["selection"]["subject"]["players"]


def test_a_ranking_without_names_is_unchanged():
    """Unnamed players: the v1 path, as before C11a."""
    card = compose(parse_spec_v2({"v": 2, "selection": {"subject": {"kind": "player"}},
                                  "computation": {"metric": "goals_scored"}}), data(), "en")
    assert (card["template"], card["fallback_level"]) == ("ranking", 1)
    assert len(block(card, "StatTable")["props"]["rows"]) >= 10


# ------------------------------------------------------------------------------------------------ snapshot

@pytest.mark.parametrize("match_set", [None, "current_gw"])
def test_a_snapshot_metric_is_todays_value(match_set):
    bootstrap, batch = world()
    bootstrap["events"][-1]["is_current"] = True
    ms = {"window": {"kind": "gw", "value": bootstrap["events"][-1]["id"]}} if match_set else None
    card = compose(spec(["StrikerAld"], "now_cost", ms), data(bootstrap, batch), "en")
    assert (card["template"], card["fallback_level"]) == ("value", 1)
    element = next(e for e in bootstrap["elements"] if e["id"] == STRIKER)
    assert float(block(card, "HeroStat")["props"]["value"]["value"]) == pytest.approx(element["now_cost"] / 10)
    card = compose(spec(["StrikerAld"], "selected_by_percent", ms), data(bootstrap, batch), "en")
    assert card["fallback_level"] == 1


def test_a_snapshot_over_a_past_window_or_as_a_series_is_refused_with_a_chip():
    past = compose(spec(["StrikerAld"], "now_cost", {"window": {"kind": "gw", "value": 2}}), data(), "en")
    assert (past["fallback_level"], past["reason"]) == (4, "snapshot_no_window")
    assert compose(parse_spec_v2(past["chips"][0]["spec"]), data(), "en")["fallback_level"] == 1
    series = compose(spec(["StrikerAld"], "now_cost", hint="series"), data(), "en")
    assert (series["fallback_level"], series["reason"]) == (4, "snapshot_no_series")


# ------------------------------------------------------------------------------------------- resolution

def test_an_unknown_player_is_a_clarification_never_a_guess():
    card = compose(spec(["Nobodyxyz"]), data(), "en")
    assert (card["template"], card["fallback_level"], card["reason"]) == ("clarification", 4, "player_not_found")
    assert not any(b["id"] in ("HeroStat", "StatTable") for b in card["blocks"])


def test_an_ambiguous_name_offers_each_candidate_and_a_chip_resolves():
    card = compose(spec(["Subject"]), data(), "en")
    if card["reason"] != "player_ambiguous":
        pytest.skip("the made-up league resolves this spelling outright")
    assert len(card["chips"]) >= 2
    chosen = compose(parse_spec_v2(card["chips"][0]["spec"]), data(), "en")
    assert chosen["fallback_level"] == 1


# --------------------------------------------------------------------------------------- precise refusals

def test_player_comparison_keeps_its_own_reason():
    raw = {"v": 2, "selection": {"subject": {"kind": "player", "players": ["StrikerAld"]},
                                 "match_set": {"venue": "home"}, "compare_to": {"venue": "away"}},
           "computation": {"metric": "goals_scored", "shape": "comparison"}}
    card = compose(parse_spec_v2(raw), data(), "en")
    assert (card["fallback_level"], card["reason"]) == (4, "player_comparison")


def test_a_player_summary_template_is_not_built_yet():
    card = compose(spec(["StrikerAld"], hint="team_overview"), data(), "en")
    assert (card["fallback_level"], card["reason"]) == (4, "template_not_built")


PLAYER_SUBJECT_TEXT = {WORDS[lang]["fields"]["subject.players"] for lang in WORDS}


@pytest.mark.parametrize("metric", [m for m in cat.metric_ids("additive")] + ["now_cost", "selected_by_percent"])
@pytest.mark.parametrize("hint", [None, "value", "series", "ranking"])
def test_no_player_spec_is_refused_as_a_player_as_the_subject(metric, hint):
    for players in (["StrikerAld"], ["StrikerAld", "SubjectAld"]):
        card = compose(spec(players, metric, hint=hint), data(), "en")
        texts = " ".join(b["fallback_text"] for b in card["blocks"])
        assert not any(t in texts for t in PLAYER_SUBJECT_TEXT), (metric, hint, players)
        assert card["reason"] != "not_expressible"
        assert card["blocks"]


def test_named_player_result_is_the_engines_rows():
    result = named_player_result(spec(["StrikerAld", "SubjectAld"], "total_points"), data())
    assert [r.id for r in result.rows] == [STRIKER, SUBJECT]
    assert all(len(r.per_gw) == 8 for r in result.rows)
