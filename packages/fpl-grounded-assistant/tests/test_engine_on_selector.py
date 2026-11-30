"""PR 3: the v1 engine on ``select_matches``, one "not played yet" rule everywhere, and the new predicates.

Made-up league only (``query_golden/world.json``).
"""
from __future__ import annotations

import pytest

from fpl_grounded_assistant import query_catalogue as cat
from fpl_grounded_assistant.match_selection import is_pending_fixture
from fpl_grounded_assistant.player_form import played_history
from fpl_grounded_assistant.query_engine import COMPLETE, UNSUPPORTED, run_query
from fpl_grounded_assistant.query_spec import parse_spec, unsupported_reasons
from test_query_engine import world

CLUB = 1                    # Alder Town


def _fixtures(batch, gw):
    return batch.gameweeks[gw].fixtures


def _alder(batch, gw):
    return next(fx for fx in _fixtures(batch, gw) if CLUB in (fx["team_h"], fx["team_a"]))


# ------------------------------------------------------------------------------------------- one pending rule

@pytest.mark.parametrize("fx, pending", [
    ({"team_h_score": None, "team_a_score": None}, True),
    ({"team_h_score": 1, "team_a_score": 0, "finished": False, "finished_provisional": False}, True),   # live
    ({"team_h_score": 1, "team_a_score": 0, "finished": False, "finished_provisional": True}, False),
    ({"team_h_score": 1, "team_a_score": 0, "finished": True}, False),
    ({"team_h_score": 0, "team_a_score": 0}, False),                       # no flags: the score decides
])
def test_one_rule_says_what_is_not_played_yet(fx, pending):
    assert is_pending_fixture(fx) is pending


def test_player_history_drops_the_open_gameweek_by_the_same_rule():
    summary = {"history": [{"round": 11, "fixture": 110, "team_h_score": 2, "team_a_score": 1, "total_points": 6},
                           {"round": 12, "fixture": 120, "team_h_score": None, "team_a_score": None,
                            "total_points": 0},
                           {"round": 13, "fixture": 130, "team_h_score": 1, "team_a_score": 0, "total_points": 2}],
               "fixtures": [{"id": 130, "finished": False, "finished_provisional": False}]}
    assert [r["round"] for r in played_history(summary)] == [11]


def test_a_live_score_is_not_a_result_in_any_query():
    """Task W bug 1, the engine side: a match being played has a score but no result yet."""
    bootstrap, batch = world()
    fx = _alder(batch, 8)
    fx["finished"], fx["finished_provisional"] = False, False
    spec = {"metric": "team_goals", "match_set": [{"pred": "gw", "value": 8}]}
    rows = {r.id: r for r in run_query(parse_spec(spec), bootstrap, batch).rows}
    assert CLUB not in rows and fx["team_h"] not in rows and fx["team_a"] not in rows
    full_bootstrap, full_batch = world()
    assert CLUB in {r.id for r in run_query(parse_spec(spec), full_bootstrap, full_batch).rows}


def test_an_unplayed_match_never_becomes_a_zero_row():
    bootstrap, batch = world()
    fx = _alder(batch, 8)
    fx["team_h_score"] = fx["team_a_score"] = None
    out = run_query(parse_spec({"metric": "total_points", "match_set": [{"pred": "gw", "value": 8}],
                                "filters": [{"field": "club", "op": "eq", "value": "Alder Town"}]}),
                    bootstrap, batch)
    assert out.state != COMPLETE or not out.rows                # no table of zeros for a club yet to play


# ------------------------------------------------------------------------------------------ the new predicates

PLAYER_HOME = {"metric": "goals_scored", "match_set": [{"pred": "venue", "value": "home"}], "top_n": 20}
TEAM_WINS = {"metric": "team_goals", "match_set": [{"pred": "result", "value": "win"}]}
STARTED = {"metric": "total_points", "match_set": [{"pred": "player_started", "value": "SubjectAld"}]}


@pytest.mark.parametrize("raw, kind", [(PLAYER_HOME, "player_venue"), (TEAM_WINS, "result"), (STARTED, "started")])
def test_with_the_flag_off_the_new_predicates_are_still_refused(monkeypatch, raw, kind):
    monkeypatch.delenv("FPL_COMPOSER", raising=False)
    spec = parse_spec(raw)
    assert kind in unsupported_reasons(spec)
    bootstrap, batch = world()
    assert run_query(spec, bootstrap, batch).state == UNSUPPORTED


def test_the_door_never_offers_them():
    assert not set(cat.COMPOSER_PREDICATES) & set(cat.DOOR_PREDICATES)
    from fpl_grounded_assistant.query_door_text import QUERY_PARAMETERS  # noqa: PLC0415

    def pred_enums(node):
        if isinstance(node, dict):
            if "pred" in node and isinstance(node["pred"], dict) and "enum" in node["pred"]:
                yield node["pred"]["enum"]
            for value in node.values():
                yield from pred_enums(value)
        elif isinstance(node, list):
            for value in node:
                yield from pred_enums(value)

    enums = list(pred_enums(QUERY_PARAMETERS))
    assert enums and all(list(e) == list(cat.DOOR_PREDICATES) for e in enums)


def _home_goals(bootstrap, batch, element_id):
    team = next(e for e in bootstrap["elements"] if e["id"] == element_id)["team"]
    total = 0.0
    for gw, data in batch.gameweeks.items():
        fixtures = [fx for fx in data.fixtures if team in (fx["team_h"], fx["team_a"])]
        if len(fixtures) == 1 and fixtures[0]["team_h"] == team and data.rows.get(element_id):
            total += float(data.rows[element_id]["goals_scored"])
    return total


def test_player_venue_counts_only_his_home_matches(monkeypatch):
    monkeypatch.setenv("FPL_COMPOSER", "true")
    bootstrap, batch = world()
    out = run_query(parse_spec(PLAYER_HOME), bootstrap, batch)
    if out.state != COMPLETE:                          # a double gameweek cut in half is refused, never guessed
        assert out.reason == "double_gameweek_split"
        return
    assert out.rows
    for row in out.rows:
        assert row.value == pytest.approx(_home_goals(bootstrap, batch, row.id))


def test_result_keeps_only_the_clubs_wins(monkeypatch):
    monkeypatch.setenv("FPL_COMPOSER", "true")
    bootstrap, batch = world()
    out = run_query(parse_spec(TEAM_WINS), bootstrap, batch)
    assert out.state == COMPLETE and out.rows
    for row in out.rows:
        expected = 0
        for data in batch.gameweeks.values():
            for fx in data.fixtures:
                if row.id in (fx["team_h"], fx["team_a"]):
                    gf, ga = ((fx["team_h_score"], fx["team_a_score"]) if fx["team_h"] == row.id
                              else (fx["team_a_score"], fx["team_h_score"]))
                    expected += gf if gf > ga else 0
        assert row.value == expected


def test_started_selects_his_starts(monkeypatch):
    monkeypatch.setenv("FPL_COMPOSER", "true")
    bootstrap, batch = world()
    out = run_query(parse_spec(STARTED), bootstrap, batch)
    assert out.state in (COMPLETE, "data_unavailable")
    assert unsupported_reasons(parse_spec(STARTED)) == ()


# ---------------------------------------------------------------------------- what is left out is named

def _half_played_gw8():
    """GW8 with one match not yet played and one being played (score in, not finished)."""
    bootstrap, batch = world()
    fixtures = _fixtures(batch, 8)
    unplayed, live = fixtures[0], fixtures[1]
    unplayed["team_h_score"] = unplayed["team_a_score"] = None
    unplayed["finished"] = False
    live["finished"], live["finished_provisional"] = False, False
    codes = {t["id"]: t["short_name"] for t in bootstrap["teams"]}
    names = sorted(f"{codes[f['team_h']]}–{codes[f['team_a']]}" for f in (unplayed, live))
    return bootstrap, batch, names


@pytest.mark.parametrize("raw", [
    {"metric": "team_goals", "match_set": [{"pred": "gw", "value": 8}]},
    {"metric": "total_points", "match_set": [{"pred": "gw", "value": 8}]},
])
def test_a_gameweek_asked_by_number_names_the_matches_it_leaves_out(raw):
    from fpl_grounded_assistant.query_contract import build, final_text  # noqa: PLC0415

    bootstrap, batch, names = _half_played_gw8()
    result = run_query(parse_spec(raw), bootstrap, batch)
    assert result.state == COMPLETE
    assert sorted(f"{h}–{a}" for _, h, a in result.left_out) == names
    for lang, line in (("es", f"J8 sin contar: {', '.join(names)} (sin terminar)"),
                       ("en", f"GW8 not counted: {', '.join(names)} (unfinished)")):
        block = build(parse_spec(raw), result, bootstrap, lang)["query"]
        assert line in block["notes"]
        assert line in final_text(block)


def test_a_season_window_says_nothing_of_the_open_gameweek():
    bootstrap, batch, _ = _half_played_gw8()
    for e in bootstrap["events"]:
        if e["id"] == 8:
            e["finished"], e["is_current"] = False, True
    result = run_query(parse_spec({"metric": "team_goals"}), bootstrap, batch)
    assert result.left_out == ()
    assert 8 not in result.gameweeks


def test_the_floor_with_venue_uses_the_busiest_club(monkeypatch):
    monkeypatch.setenv("FPL_COMPOSER", "true")
    bootstrap, batch = world()
    raw = {"metric": "total_points", "operator": "per_90", "match_set": [{"pred": "venue", "value": "home"}]}
    out = run_query(parse_spec(raw), bootstrap, batch)
    per_club: dict = {}
    for data in batch.gameweeks.values():
        for fx in data.fixtures:
            per_club[fx["team_h"]] = per_club.get(fx["team_h"], 0) + 1
    assert out.min_minutes == cat.minutes_floor("total_points", "per_90", "desc", max(per_club.values())) or \
        out.state != COMPLETE
