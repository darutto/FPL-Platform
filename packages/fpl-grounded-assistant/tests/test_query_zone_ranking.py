"""«Which defence concedes most down the left?»: every club ranked by the xG it concedes in an area.

No network, no paid call: the model is a script, the shot store is made up. What a script proves is the path from a
``query`` call to the served body, not that a real model makes that call.
"""
from __future__ import annotations

import json

import pandas as pd
import pytest

from fpl_grounded_assistant import query_catalogue as cat
from fpl_grounded_assistant import query_tool
from fpl_grounded_assistant import zonal_weakness as zw
from fpl_grounded_assistant import zonal_weakness_tool as zonal
from fpl_grounded_assistant.query_spec import QuerySpecError, parse_spec

from test_query_door import Script, _offline, ask, calls, server, v  # noqa: F401  (fixtures)
from test_query_engine_over_gw_cache import served

LEFT, RIGHT, BOX, EDGE = 0.80, 0.20, 0.90, 0.75          # Understat y for the attacker's left / right; x depths
METRIC, VS_AVG = "team_zone_xg_conceded", "team_zone_xg_conceded_vs_avg"


def clubs() -> list[dict]:
    return served()[0]["teams"]


def shot(match, conceding, shooting, x, y, xg, situation="OpenPlay"):
    return {"season": zw.CURRENT_SEASON, "match_id": match, "date": "2026-09-12T15:00:00", "shooting_team": shooting,
            "conceding_team": conceding, "player": f"{shooting} nine", "is_home_shot": True, "minute": 10, "x": x,
            "y": y, "xg": xg, "situation": situation, "shot_type": "RightFoot", "result": "MissedShots"}


def league_shots() -> pd.DataFrame:
    """Two matches each. Down the left, club number k concedes k tenths in the box and 0.01 × k at the edge per
    match; down the right it is the other way round. Every club also gives away a penalty on the left."""
    names = [zonal._team_to_store_name(t) for t in clubs()]
    rows = []
    for k, name in enumerate(names, start=1):
        other = names[k % len(names)]
        for match in (2 * k - 1, 2 * k):
            rows += [shot(match, name, other, BOX, LEFT, 0.1 * k), shot(match, name, other, EDGE, LEFT, 0.01 * k),
                     shot(match, name, other, BOX, RIGHT, 0.1 * (len(names) + 1 - k))]
        rows.append(shot(2 * k, name, other, BOX, LEFT, 0.79 * 100, zw.PENALTY_SITUATION))
    return pd.DataFrame(rows)


@pytest.fixture
def store(tmp_path, monkeypatch):
    path = tmp_path / "understat_shots.parquet"
    league_shots().to_parquet(path, index=False)
    (tmp_path / "_tactical_latest.json").write_text(
        json.dumps({"season": zw.CURRENT_SEASON, "n_matches": 380, "newest_shot_date": "2026-09-12"}),
        encoding="utf-8")
    real = zw._load_shots
    monkeypatch.setattr(zw, "_load_shots", lambda s: real(path if s is None else s))
    pointer = zw._read_pointer
    monkeypatch.setattr(zw, "_read_pointer", lambda s: pointer(path if s is None else s))
    return path


def zone_call(area="flank_left", metric=METRIC, quote="por la banda izquierda", **extra):
    return {"metric": v(metric, "concede más ocasiones"), "grain": v("team", "defensa"),
            "filters": [{"field": "zone", "op": "eq", "value": area, "quote": quote}], **extra}


LEO = "¿qué defensa concede más ocasiones por la banda izquierda?"


def served_query(server, monkeypatch, question, call, surface="ask", locale="es"):
    script = Script(calls(("query", call)))
    body = ask(server, monkeypatch, question, script, surface=surface, locale=locale)
    assert script.extra == 0
    return body


@pytest.mark.parametrize("surface", ["ask", "session"])
def test_the_question_gets_a_ranking_without_naming_a_club(server, monkeypatch, store, surface):
    body = served_query(server, monkeypatch, LEO, zone_call(), surface=surface)
    block = body["query"]
    assert (body["outcome"], block["state"]) == ("ok", "complete"), block["message"]
    names = [row[0] for row in block["table"]["rows"]]
    expected = [t["name"] for t in reversed(clubs())]          # club k concedes 0.11 × k a match down the left
    assert names == expected[:len(names)] and len(names) == min(10, len(expected))
    count = len(clubs())
    assert float(block["table"]["rows"][0][1]) == pytest.approx(0.11 * count, abs=0.006)
    assert block["table"]["rows"][0][2] == "2"


def test_the_reading_line_names_the_area_the_attackers_frame_and_the_data(server, monkeypatch, store):
    block = served_query(server, monkeypatch, LEO, zone_call())["query"]
    text = block["reading"]["text"]
    for part in ("Equipos", "Más ocasiones concedidas (xG por partido)", "Banda izquierda del atacante", "Temporada"):
        assert part in text
    assert "Sin penaltis." in block["notes"]
    stamp = zw._provenance_for(store, None, "es", zw.gw_events_of(served()[0]))
    assert stamp["data_through_gw"] and f"J{stamp['data_through_gw']}" in text
    assert any(note for note in block["notes"] if note != "Sin penaltis.")
    zone = next(p for p in block["reading"]["parts"] if p["kind"] == "zone")
    assert zone["editable"] and len(zone["alternatives"]) == len(cat.ZONE_AREAS) - 1
    assert next(p for p in block["reading"]["parts"] if p["kind"] == "window")["alternatives"] == []


def test_in_english_against_the_average(server, monkeypatch, store):
    question = "Which defences concede most down the left compared with the average?"
    call = {"metric": v(VS_AVG, "concede most"), "grain": v("team", "defences"),
            "filters": [{"field": "zone", "op": "eq", "value": "flank_left", "quote": "down the left"}]}
    block = served_query(server, monkeypatch, question, call, locale="en")["query"]
    assert block["state"] == "complete", block["message"]
    assert "Attacker's left flank" in block["reading"]["text"] and "vs the league average" in block["reading"]["text"]
    assert "Penalties excluded." in block["notes"]
    first, last = block["table"]["rows"][0][1], block["table"]["rows"][-1][1]
    count = len(clubs())
    assert first == f"{100 * (count / ((count + 1) / 2) - 1):+.0f}%"
    assert float(first.rstrip("%")) > float(last.rstrip("%"))


def test_a_single_box_zone_leaves_the_edge_out_and_penalties_never_count(server, monkeypatch, store):
    block = served_query(server, monkeypatch, LEO, zone_call("box_left"))["query"]
    assert float(block["table"]["rows"][0][1]) == pytest.approx(0.1 * len(clubs()), abs=0.006)


def test_the_right_flank_ranks_the_other_way(server, monkeypatch, store):
    question = "peores defensas por la derecha"
    block = served_query(server, monkeypatch, question, zone_call("flank_right", quote="por la derecha"))["query"]
    assert block["table"]["rows"][0][0] == clubs()[0]["name"]


@pytest.mark.parametrize("quote", ["por la banda izquierda", ["banda", "izquierda"], "defensa concede por la izquierda"])
def test_the_area_filed_as_flank_or_shots_too_does_not_stop_the_ranking(server, monkeypatch, store, quote):
    call = zone_call(not_expressible=[{"kind": "flank_or_shots", "quote": quote}])
    block = served_query(server, monkeypatch, LEO, call)["query"]
    assert block["state"] == "complete" and block["table"]["rows"], block["message"]
    # the area was applied: nothing is said to be unused
    assert not any(p["kind"] == "unused" for p in block["reading"]["parts"])
    assert "Sin usar" not in block["reading"]["text"] and "Banda izquierda del atacante" in block["reading"]["text"]


@pytest.mark.parametrize("quote", ["tiros por la banda izquierda", "de cabeza por la izquierda", ""])
def test_a_report_about_shots_still_stops_it(server, monkeypatch, store, quote):
    call = zone_call(not_expressible=[{"kind": "flank_or_shots", "quote": quote}])
    block = served_query(server, monkeypatch, LEO, call)["query"]
    assert (block["state"], block["reason"], block["table"]) == ("unsupported_constraint", "flank_or_shots", None)


def test_any_other_kind_beside_a_zone_ranking_still_stops_it(server, monkeypatch, store):
    call = zone_call(not_expressible=[{"kind": "opponent", "quote": "por la banda izquierda"}])
    assert served_query(server, monkeypatch, LEO, call)["query"]["state"] == "unsupported_constraint"


def test_a_players_flank_is_still_unsupported(server, monkeypatch, store):
    call = {"metric": v("goals_scored", "goles"),
            "not_expressible": [{"kind": "flank_or_shots", "quote": "por la banda izquierda"}]}
    block = served_query(server, monkeypatch, "goles por la banda izquierda", call)["query"]
    assert (block["state"], block["table"]) == ("unsupported_constraint", None)


def test_the_description_says_what_flank_or_shots_is_for():
    text = query_tool.QUERY_DESCRIPTION
    assert "flank_or_shots is only for a PLAYER's flank" in text and "use the team_zone_ metrics" in text


def test_a_window_is_refused_as_season_only(server, monkeypatch, store):
    call = zone_call(match_set=[{"pred": "last_n", "value": 3, "quote": "últimas 3"}])
    block = served_query(server, monkeypatch, LEO + " en las últimas 3", call)["query"]
    assert (block["state"], block["reason"], block["table"]) == ("unsupported_constraint", "zone_season_only", None)
    assert "temporada completa" in block["message"]


def test_without_a_store_it_says_so(server, monkeypatch, store):
    monkeypatch.setattr(zw, "_load_shots", lambda s: None)
    block = served_query(server, monkeypatch, LEO, zone_call())["query"]
    assert (block["state"], block["reason"]) == ("data_unavailable", "zones_unavailable")


def test_a_club_missing_from_the_bridge_means_no_ranking(server, monkeypatch, store):
    extra = pd.concat([league_shots(), pd.DataFrame([shot(999, "Nowhere", "Elsewhere", BOX, LEFT, 0.1)])])
    monkeypatch.setattr(zw, "_load_shots", lambda s: extra)
    assert served_query(server, monkeypatch, LEO, zone_call())["query"]["reason"] == "zones_unavailable"


def test_the_numbers_are_the_zonal_cards_own(store):
    """One engine: the ranking's per-zone figure is the card's ``xga_per_game`` for the same club and zone."""
    shots = league_shots()
    name = zonal._team_to_store_name(clubs()[0])
    card = next(z for z in zw.get_zonal_weakness(name, store=shots)["weakest_zones"] if z["zone"] == "in-box / right")
    profile = zw.compute_team_zone_profiles(shots)[name]["in-box / right"]
    assert card["xga_per_game"] == pytest.approx(profile["xga"] / profile["games"], abs=1e-4)


@pytest.mark.parametrize("raw,path", [
    ({"metric": METRIC}, "filters.zone"),
    ({"metric": "team_goals", "filters": [{"field": "zone", "op": "eq", "value": "flank_left"}]}, "filters.zone"),
    ({"metric": METRIC, "filters": [{"field": "zone", "op": "eq", "value": "left"}]}, "filters.zone"),
    ({"metric": METRIC, "grain": "player",
      "filters": [{"field": "zone", "op": "eq", "value": "flank_left"}]}, "grain"),
])
def test_the_area_is_required_and_belongs_to_the_zone_metrics_only(raw, path):
    with pytest.raises(QuerySpecError) as error:
        parse_spec(raw)
    assert error.value.path == path


def test_per_match_is_what_a_zone_metric_already_is():
    spec = parse_spec({"metric": METRIC, "operator": "per_match",
                       "filters": [{"field": "zone", "op": "eq", "value": "flank_left"}]})
    assert (spec.operator, spec.grain, spec.order) == ("sum", "team", "desc")
    assert parse_spec(spec.to_dict()) == spec


def test_the_wire_offers_the_metrics_the_filter_and_the_attackers_frame():
    parameters = query_tool.QUERY_PARAMETERS["properties"]
    assert {METRIC, VS_AVG} <= set(parameters["metric"]["properties"]["value"]["enum"])
    filters = parameters["filters"]["items"]["properties"]
    assert "zone" in filters["field"]["enum"]
    assert "left and right are the ATTACKER's" in filters["value"]["description"]
    assert all(area in filters["value"]["description"] for area in cat.ZONE_AREAS)


@pytest.mark.parametrize("values,printed", [
    ((0.044, 0.041, 0.036), ["0.044", "0.041", "0.036"]),       # two of them would both read 0.04
    ((0.31, 0.24, 0.12), ["0.31", "0.24", "0.12"]),
    ((0.04, 0.04, 0.02), ["0.04", "0.04", "0.02"]),             # a true tie needs no third decimal
])
def test_a_zone_column_takes_a_third_decimal_only_to_tell_values_apart(values, printed):
    from types import SimpleNamespace

    from fpl_grounded_assistant import query_contract
    from fpl_grounded_assistant.query_reading import value_text

    spec = parse_spec({"metric": METRIC, "grain": "team",
                       "filters": [{"field": "zone", "op": "eq", "value": "box_centre"}]})
    result = SimpleNamespace(rows=[SimpleNamespace(value=value) for value in values])
    decimals = query_contract._value_decimals(spec, result)
    assert [value_text(value, None, decimals) for value in values] == printed
