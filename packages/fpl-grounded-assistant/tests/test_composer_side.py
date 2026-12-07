"""C11b: side-by-side comparisons without compare_to. Synthetic clubs only; no model, no paid call."""
from __future__ import annotations

import pytest

from fpl_grounded_assistant.composer import ComposeData, compose
from fpl_grounded_assistant.query_engine import run_query
from fpl_grounded_assistant.query_spec import QuerySpecError, parse_spec
from fpl_grounded_assistant.query_spec_v2 import comparison_axis, parse_spec_v2, to_v1
from fpl_grounded_assistant.query_taps_v2 import apply_stated_v2

import test_composer as shots_world
from test_query_door_v2 import _no_paid_call  # noqa: F401 -- autouse raiser: no provider call can leave a test
import test_query_engine as engine_world


def v2(subject, computation, match_set=None, **selection):
    return {"v": 2, "selection": {"subject": subject, "match_set": match_set or {}, **selection},
            "computation": computation}


def block(card, block_id):
    return next(b for b in card["blocks"] if b["id"] == block_id)


def engine_data():
    bootstrap, batch = engine_world.world()
    return ComposeData(bootstrap, [], batch=batch), bootstrap, batch


def club_value(bootstrap, batch, metric, club):
    result = run_query(parse_spec({"metric": metric, "grain": "team",
                                   "filters": [{"field": "club", "op": "eq", "value": club}]}), bootstrap, batch)
    return result.rows[0].value


# ------------------------------------------------------------------------------------------- the contract

def test_a_comparison_names_its_one_axis():
    two_clubs = parse_spec_v2(v2({"kind": "team", "clubs": ["Alder Town", "Birch City"]},
                                 {"metric": "team_goals", "shape": "comparison"}))
    metrics = parse_spec_v2(v2({"kind": "team", "clubs": ["Alder Town"]},
                               {"metric": "team_goals", "metrics": ["team_expected_goals"], "shape": "comparison"}))
    split = parse_spec_v2(v2({"kind": "team", "clubs": ["Alder Town"]},
                             {"metric": "team_goals", "split_by": "body_part", "shape": "comparison"}))
    assert [comparison_axis(s) for s in (two_clubs, metrics, split)] == ["subjects", "metrics", "split_by"]
    for s in (two_clubs, metrics, split):
        assert parse_spec_v2(s.to_dict()) == s


@pytest.mark.parametrize("raw, error", [
    (v2({"kind": "team", "clubs": ["Alder Town"]}, {"metric": "team_goals", "shape": "comparison"}),
     ("missing", "computation.comparison_axis")),
    (v2({"kind": "team", "clubs": ["Alder Town"]},
        {"metric": "team_goals", "metrics": ["team_expected_goals"], "split_by": "outcome", "shape": "comparison"}),
     ("conflict", "computation.comparison_axis")),
    (v2({"kind": "team", "clubs": ["Alder Town"]}, {"metric": "team_goals", "metrics": ["team_expected_goals"]}),
     ("conflict", "computation.metrics")),
    (v2({"kind": "team", "clubs": ["Alder Town"]}, {"metric": "team_goals", "split_by": "body_part"}),
     ("conflict", "computation.split_by")),
    (v2({"kind": "team", "clubs": ["Alder Town"]},
        {"metric": "team_goals", "metrics": ["team_goals"], "shape": "comparison"}),
     ("conflict", "computation.metrics")),
])
def test_a_comparison_without_one_axis_is_a_precise_error(raw, error):
    with pytest.raises(QuerySpecError) as exc:
        parse_spec_v2(raw)
    assert (exc.value.code, exc.value.path) == error


def test_compare_to_cases_are_unchanged():
    raw = v2({"kind": "team", "clubs": ["Alder Town", "Birch City"]},
             {"metric": "team_goals", "shape": "comparison"}, {"venue": "home"}, compare_to={"venue": "away"})
    spec = parse_spec_v2(raw)                      # two clubs with compare_to stay row filters, as before
    assert comparison_axis(spec) == "compare_to"
    assert to_v1(spec).compare_to is not None
    with pytest.raises(QuerySpecError) as exc:
        parse_spec_v2({**raw, "selection": {**raw["selection"], "compare_to": {"venue": "home"}}})
    assert (exc.value.code, exc.value.path) == ("conflict", "selection.compare_to")


def test_v1_never_receives_a_new_axis():
    spec = parse_spec_v2(v2({"kind": "team", "clubs": ["Alder Town", "Birch City"]},
                            {"metric": "team_goals", "shape": "comparison"}))
    with pytest.raises(QuerySpecError) as exc:
        to_v1(spec)
    assert exc.value.path == "v1.computation.comparison_axis"


@pytest.mark.parametrize("stated", [{"computation": {"metrics": ["team_expected_goals"]}},
                                    {"computation": {"split_by": "outcome"}},
                                    {"selection": {"compare_to": {"venue": "away"}}}])
def test_an_edit_never_adds_a_comparison_axis(stated):
    spec = parse_spec_v2(v2({"kind": "team", "clubs": ["Alder Town"]}, {"metric": "team_goals"}))
    with pytest.raises(QuerySpecError):
        apply_stated_v2(spec, stated)


# ------------------------------------------------------------------------------------------- the cards

def test_two_clubs_side_by_side_are_the_rankings_numbers():
    data, bootstrap, batch = engine_data()
    card = compose(parse_spec_v2(v2({"kind": "team", "clubs": ["Birch City", "Alder Town"]},
                                    {"metric": "team_goals", "shape": "comparison"})), data, "es")
    assert (card["template"], card["fallback_level"]) == ("comparison", 1)
    rows = block(card, "StatTable")["props"]["rows"]
    assert [r[0] for r in rows] == ["Alder Town", "Birch City"]           # the spec's own order, not by value
    assert [r[1] for r in rows] == [f"{club_value(bootstrap, batch, 'team_goals', c):.0f}"
                                    for c in ("Alder Town", "Birch City")]
    assert [p["label"] for p in block(card, "PairedBars")["props"]["pairs"]] == ["Alder Town", "Birch City"]


def test_two_metrics_with_different_units_are_a_table_without_bars():
    data, bootstrap, batch = engine_data()
    card = compose(parse_spec_v2(v2({"kind": "team", "clubs": ["Alder Town"]},
                                    {"metric": "team_goals", "metrics": ["team_expected_goals"],
                                     "shape": "comparison"})), data, "en")
    assert (card["template"], card["fallback_level"]) == ("comparison", 1)
    rows = block(card, "StatTable")["props"]["rows"]
    assert rows[0][1] == f"{club_value(bootstrap, batch, 'team_goals', 'Alder Town'):.0f}"
    assert rows[1][1] == f"{club_value(bootstrap, batch, 'team_expected_goals', 'Alder Town'):.2f}"
    assert not any(b["id"] == "PairedBars" for b in card["blocks"])       # count vs xG: not one scale


def test_two_metrics_with_one_unit_get_bars():
    data, _, _ = engine_data()
    card = compose(parse_spec_v2(v2({"kind": "team", "clubs": ["Alder Town"]},
                                    {"metric": "team_goals", "metrics": ["team_goals_conceded"],
                                     "shape": "comparison"})), data, "es")
    assert len(block(card, "PairedBars")["props"]["pairs"]) == 2


def test_metrics_for_several_clubs_is_refused_by_name():
    data, _, _ = engine_data()
    card = compose(parse_spec_v2(v2({"kind": "team"}, {"metric": "team_goals", "metrics": ["team_expected_goals"],
                                                        "shape": "comparison"})), data, "es")
    assert (card["fallback_level"], card["reason"]) == (4, "comparison_metrics_one_subject")


@pytest.mark.parametrize("split_by", ["body_part", "outcome"])
def test_goals_split_by_category_count_the_maps_shots(split_by):
    data = shots_world.world()
    raw = v2({"kind": "team", "clubs": ["Alder Town"]},
             {"metric": "team_goals", "split_by": split_by, "shape": "comparison"},
             {"last_matches": {"n": 5, "of": "all"}})
    card = compose(parse_spec_v2(raw), data, "es")
    assert (card["template"], card["fallback_level"]) == ("comparison", 1)
    rows = dict(block(card, "StatTable")["props"]["rows"])
    map_card = compose(shots_world.spec({"last_matches": {"n": 5, "of": "all"}},
                                        selection={"events": {"outcome": ["goal"]}},
                                        presentation={"template_hint": "map"}), data, "es")
    goals = len(block(map_card, "ShotMap")["props"]["shots"])
    assert sum(int(v) for v in rows.values()) == goals                   # the same shots as the map
    if split_by == "body_part":
        assert set(rows) == {"Cabeza", "Pie izquierdo", "Pie derecho", "Otra"}
    else:
        assert rows["Gol"] == str(goals) and rows["Fuera"] == "0"
    assert block(card, "CoverageLine")


def test_a_split_without_a_shot_store_names_the_missing_matches():
    data = shots_world.world()
    data.shots = None
    card = compose(parse_spec_v2(v2({"kind": "team", "clubs": ["Alder Town"]},
                                    {"metric": "team_expected_goals", "split_by": "body_part",
                                     "shape": "comparison"})), data, "es")
    assert (card["fallback_level"], card["reason"]) == (3, "not_covered")
    assert not any(b["id"] == "StatTable" for b in card["blocks"])       # missing is never drawn as zero


def test_a_split_of_a_metric_shots_cannot_hold_is_refused_by_name():
    card = compose(parse_spec_v2(v2({"kind": "team", "clubs": ["Alder Town"]},
                                    {"metric": "team_clean_sheets", "split_by": "body_part",
                                     "shape": "comparison"})), shots_world.world(), "en")
    assert (card["fallback_level"], card["reason"]) == (4, "split_metric_not_shot")


def test_a_club_with_no_rows_is_named(monkeypatch):
    data, _, _ = engine_data()
    import fpl_grounded_assistant.composer_side as side

    real = side._run

    def without_birch(spec, d):
        result = real(spec, d)
        return type(result)(**{**result.__dict__, "rows": tuple(r for r in result.rows if r.club != "BIR")})

    monkeypatch.setattr(side, "_run", without_birch)
    card = compose(parse_spec_v2(v2({"kind": "team", "clubs": ["Alder Town", "Birch City"]},
                                    {"metric": "team_goals", "shape": "comparison"})), data, "en")
    assert (card["fallback_level"], card["reason"]) == (3, "comparison_club_no_rows")
    assert "Birch City" in block(card, "SummaryLine")["props"]["text"]


# ------------------------------------------------------------------------------------------- named players

import test_composer_player_subject as players_world  # noqa: E402


def player_spec(players, computation, match_set=None, **selection):
    return parse_spec_v2(v2({"kind": "player", "players": players}, computation,
                            match_set or {"window": {"kind": "season"}}, **selection))


def by_hand(given, pid, metric):
    return players_world.by_hand(given.batch, pid, metric, players_world.GWS)


def test_two_named_players_side_by_side_are_c11as_numbers():
    given = players_world.data()
    card = compose(player_spec(["SubjectAld", "StrikerAld"], {"metric": "goals_scored", "shape": "comparison"}),
                   given, "en")
    assert (card["template"], card["fallback_level"], card["reason"]) == ("comparison", 1, None)
    rows = block(card, "StatTable")["props"]["rows"]
    assert [r[0] for r in rows] == ["StrikerAld", "SubjectAld"]          # the spec's own order (names sorted)
    assert [float(r[1]) for r in rows] == [by_hand(given, players_world.STRIKER, "goals_scored"),
                                           by_hand(given, players_world.SUBJECT, "goals_scored")]
    assert len(block(card, "PairedBars")["props"]["pairs"]) == 2


@pytest.mark.parametrize("metric, extra, bars", [("goals_scored", "expected_goals", False),   # count vs xg
                                                 ("total_points", "bonus", True)])           # points vs points
def test_one_players_metrics_follow_the_clubs_unit_rule(metric, extra, bars):
    given = players_world.data()
    card = compose(player_spec(["StrikerAld"], {"metric": metric, "metrics": [extra], "shape": "comparison"}),
                   given, "en")
    assert (card["template"], card["fallback_level"]) == ("comparison", 1)
    rows = block(card, "StatTable")["props"]["rows"]
    assert float(rows[0][1]) == pytest.approx(by_hand(given, players_world.STRIKER, metric), abs=1e-2)
    assert float(rows[1][1]) == pytest.approx(by_hand(given, players_world.STRIKER, extra), abs=1e-2)
    assert any(b["id"] == "PairedBars" for b in card["blocks"]) is bars


def test_the_unit_rule_is_one_for_clubs_and_players():
    club = compose(parse_spec_v2(v2({"kind": "team", "clubs": ["Alder Town"]},
                                    {"metric": "team_goals", "metrics": ["team_expected_goals"],
                                     "shape": "comparison"})), engine_data()[0], "en")
    player = compose(player_spec(["StrikerAld"], {"metric": "goals_scored", "metrics": ["expected_goals"],
                                                  "shape": "comparison"}), players_world.data(), "en")
    assert [b["id"] for b in club["blocks"]] == [b["id"] for b in player["blocks"]]


def test_an_unknown_player_in_a_comparison_is_a_clarification():
    card = compose(player_spec(["StrikerAld", "Nobodyxyz"], {"metric": "goals_scored", "shape": "comparison"}),
                   players_world.data(), "en")
    assert (card["template"], card["fallback_level"]) == ("clarification", 4)
    assert not any(b["id"] in ("StatTable", "PairedBars") for b in card["blocks"])


def test_compare_to_with_a_player_is_still_refused():
    card = compose(player_spec(["StrikerAld"], {"metric": "goals_scored", "shape": "comparison"},
                               {"venue": "home"}, compare_to={"venue": "away"}), players_world.data(), "en")
    assert (card["fallback_level"], card["reason"]) == (4, "player_comparison")


def test_one_players_goals_split_by_body_part_are_his_maps_goals():
    data = shots_world.world()
    card = compose(player_spec(["P10"], {"metric": "goals_scored", "split_by": "body_part", "shape": "comparison"},
                               {"last_matches": {"n": 5, "of": "all"}}), data, "es")
    assert (card["template"], card["fallback_level"]) == ("comparison", 1)
    rows = dict(block(card, "StatTable")["props"]["rows"])
    map_card = compose(parse_spec_v2({"v": 2, "selection": {
        "subject": {"kind": "player", "players": ["P10"]}, "match_set": {"last_matches": {"n": 5, "of": "all"}},
        "events": {"outcome": ["goal"]}}, "presentation": {"template_hint": "map"}}), data, "es")
    goals = len(block(map_card, "ShotMap")["props"]["shots"])
    assert goals > 0 and sum(int(v) for v in rows.values()) == goals


def test_a_named_player_with_no_minutes_is_named_never_a_number():
    bootstrap, batch = engine_world.world()
    base = next(e for e in bootstrap["elements"] if e["id"] == players_world.STRIKER)
    bootstrap["elements"].append({**base, "id": 999, "web_name": "Ghostly", "first_name": "Gus",
                                  "second_name": "Ghostly"})                 # no row in any gameweek: 0'
    given = players_world.data(bootstrap, batch)
    card = compose(player_spec(["Ghostly", "StrikerAld"], {"metric": "goals_scored", "operator": "per_90",
                                                           "shape": "comparison"}), given, "en")
    assert (card["fallback_level"], card["reason"]) == (3, "comparison_player_no_rows")
    assert "Ghostly" in block(card, "SummaryLine")["props"]["text"]
    assert not any(b["id"] in ("StatTable", "PairedBars", "HeroStat", "StatGrid") for b in card["blocks"])
    import re  # noqa: PLC0415
    assert not re.search(r"Ghostly\D{0,12}\d", block(card, "SummaryLine")["props"]["text"])
