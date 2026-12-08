"""The composable-answers contract (PR 1): the v2 spec, its defaults and reading parts, groups, the block props
contract and the flag. Made-up league only (``query_golden/world.json``)."""
from __future__ import annotations

import pathlib
import re

import pytest

from fpl_grounded_assistant import block_contract as bc
from fpl_grounded_assistant.dataset_grains import GRAIN_FIELDS
from fpl_grounded_assistant.match_selection import (Context, BatchMinutes, Selected, TeamMatch, calendar_from_batch,
                                                    group_members, select_matches, table_today)
from fpl_grounded_assistant.query_reading_v2 import reading_line, reading_parts
from fpl_grounded_assistant.query_spec import QuerySpecError
from fpl_grounded_assistant.query_spec_v2 import DEFAULT_PATHS, composer_enabled, not_executable, parse_spec_v2
from test_query_engine import world

PKG = pathlib.Path(__file__).resolve().parents[1] / "fpl_grounded_assistant"
NEW = ("query_spec_v2", "match_selection", "dataset_grains", "block_contract", "query_reading_v2", "query_taps_v2")


def v2(match_set=None, **selection):
    sel = {"subject": {"kind": "team", "clubs": ["Alder Town"]}, "match_set": match_set or {}, **selection}
    return parse_spec_v2({"v": 2, "selection": sel})


def tm(fixture, gw):
    return TeamMatch(fixture, gw, f"2026-09-{gw:02d}T15:00:00Z", 1, 2, True, 1, 0, "finished")


# ------------------------------------------------------------------------------------------------- the spec

@pytest.mark.parametrize("raw, code", [
    ({"v": 2, "selection": {"match_set": {"windw": {}}}}, "unknown_key"),
    ({"v": 2, "selection": {"match_set": {"window": {"kind": "last_n"}}}}, "missing"),
    ({"v": 2, "selection": {"match_set": {"window": {"kind": "gw_range", "value": [6, 2]}}}}, "bad_value"),
    ({"v": 2, "selection": {"match_set": {"window": {"kind": "date_range", "value": ["10-01", "10-31"]}}}},
     "bad_value"),
    ({"v": 2, "selection": {"match_set": {"last_matches": {"n": 5.0}}}}, "bad_type"),
    ({"v": 2, "selection": {"match_set": {"opponent": ["X"], "group": {"name": "top6"}}}}, "conflict"),
    ({"v": 2, "selection": {"match_set": {"players": [{"condition": "absent", "player": "A"},
                                                      {"condition": "played_60", "player": "a"}]}}}, "conflict"),
    ({"v": 2, "selection": {"events": {"outcome": ["own_goal"]}}}, "bad_value"),
    ({"v": 2, "selection": {"population": [{"field": "price", "op": "lt", "value": 7}]}}, "conflict"),
    ({"v": 2, "selection": {}, "computation": {"metric": "team_goals", "shape": "comparison"}}, "missing"),
    ({"v": 3, "selection": {}}, "out_of_range"),
    ({"v": 2, "selection": {"match_set": {"venue": None}}}, "bad_type"),
])
def test_an_invalid_spec_is_refused_never_repaired(raw, code):
    with pytest.raises(QuerySpecError) as err:
        parse_spec_v2(raw)
    assert err.value.code == code


ROUND_TRIP = [
    {"v": 2, "selection": {"subject": {"kind": "team", "clubs": ["Alder Town"]},
                           "match_set": {"opponent": ["Birch City"]}}},
    {"v": 2, "selection": {"match_set": {"last_matches": {"of": "filtered"}, "group": {"name": "top6"}}},
     "presentation": {"template_hint": "series"}},
    {"v": 2, "selection": {"subject": {"kind": "player", "players": ["SubjectAld"]},
                           "match_set": {"window": {"kind": "date_range", "value": ["2026-10-01", "2026-10-31"]},
                                         "players": [{"condition": "started", "player": "SubjectAld"}]},
                           "events": {"outcome": ["goal"], "body_part": ["head"], "xg_range": [0.1, 0.9]},
                           "side": "for"},
     "presentation": {"template_hint": "map", "reading": "short"}},
    {"v": 2, "selection": {"match_set": {"window": {"kind": "last_n", "value": 5}, "venue": "home"},
                           "population": [{"field": "price", "op": "lt", "value": 7}]},
     "computation": {"metric": "expected_goals", "operator": "per_90"}},
    {"v": 2, "selection": {"subject": {"clubs": ["Alder Town"]},
                           "match_set": {"players": [{"condition": "played_60", "player": "SubjectAld"}]},
                           "compare_to": {"players": [{"condition": "absent", "player": "SubjectAld"}]}},
     "computation": {"metric": "team_goals", "shape": "comparison"}},
]


@pytest.mark.parametrize("raw", ROUND_TRIP)
def test_to_dict_parses_back_to_the_same_spec(raw):
    spec = parse_spec_v2(raw)
    assert parse_spec_v2(spec.to_dict()) == spec
    assert parse_spec_v2(spec.to_dict()).to_dict() == spec.to_dict()


@pytest.mark.parametrize("match_set, expected", [
    ({"opponent": ["Birch City"]}, ("opponent_last_meeting",)),
    ({"last_matches": {"of": "all"}}, ("form_last_5",)),
    ({"group": {"name": "top6"}}, ("group_basis_table_today", "window_season")),
    ({}, ("window_season",)),
    ({"opponent": ["Birch City"], "window": {"kind": "season"}}, ()),
    ({"last_matches": {"n": 3, "of": "all"}}, ()),
])
def test_defaults_that_change_numbers_are_recorded(match_set, expected):
    spec = v2(match_set)
    assert spec.defaults_applied == expected
    assert spec.to_dict().get("defaults_applied", []) == list(expected)


def test_the_defaults_are_the_planned_values():
    ms = v2({"opponent": ["Birch City"]}).selection.match_set
    assert (ms.last_matches.n, ms.last_matches.of, ms.window.kind) == (1, "filtered", "season")
    assert v2({"last_matches": {}}).selection.match_set.last_matches.n == 5
    assert v2({"group": {"name": "top6"}}).selection.match_set.group.basis == "table_today"


# --------------------------------------------------------------------------------------------- reading parts

SEL_ALL = Selected((tm(31, 9),), last_gameweeks=(8, 9, 10, 11, 12))
SEL_FILTERED = Selected((tm(11, 2), tm(31, 9)))


@pytest.mark.parametrize("match_set, selected, es, en", [
    ({"last_matches": {"n": 5, "of": "all"}, "opponent": ["NEW"]}, SEL_ALL,
     "Últimos 5 (J8–J12) · de ellos vs NEW", "Last 5 (GW8–12) · of those, vs NEW"),
    ({"last_matches": {"n": 5, "of": "filtered"}, "opponent": ["NEW"]}, SEL_FILTERED,
     "Últimos 5 vs NEW (J2, J9)", "Last 5 vs NEW (GW2, GW9)"),
    ({"opponent": ["NEW"]}, Selected((tm(31, 9),)), "Último partido vs NEW (J9)", "Last meeting vs NEW (GW9)"),
    ({"last_matches": {"of": "all"}}, SEL_ALL, "Últimos 5 (J8–J12)", "Last 5 (GW8–12)"),
    ({}, None, "Temporada", "Season"),
    ({"group": {"name": "top6"}, "venue": "home"}, None,
     "Temporada · vs Top 6 (tabla de hoy) · En casa", "Season · vs the top 6 (today's table) · Home"),
])
def test_the_reading_line_words_each_filter_order_differently(match_set, selected, es, en):
    spec = v2(match_set)
    parts = reading_parts(spec, selected)
    assert reading_line(parts, "es") == es
    assert reading_line(parts, "en") == en


def test_the_two_orders_never_read_the_same():
    a = reading_parts(v2({"last_matches": {"n": 5, "of": "all"}, "opponent": ["NEW"]}), SEL_ALL)
    b = reading_parts(v2({"last_matches": {"n": 5, "of": "filtered"}, "opponent": ["NEW"]}), SEL_ALL)
    for lang in ("es", "en"):
        assert reading_line(a, lang) != reading_line(b, lang)


@pytest.mark.parametrize("default, match_set", [
    ("opponent_last_meeting", {"opponent": ["NEW"]}),
    ("form_last_5", {"last_matches": {}}),
    ("group_basis_table_today", {"group": {"name": "top6"}}),
    ("window_season", {}),
])
def test_every_default_applied_has_a_printed_part(default, match_set):
    spec = v2(match_set)
    assert default in spec.defaults_applied
    parts = reading_parts(spec)
    assert any(p.default for p in parts)
    for lang in ("es", "en"):
        assert reading_line(parts, lang)
    assert set(DEFAULT_PATHS) == {"opponent_last_meeting", "form_last_5", "group_basis_table_today",
                                  "window_season"}


def test_a_not_executable_part_is_named_never_dropped():
    spec = v2({"group": {"name": "top6", "basis": "last_season_final"}})
    assert not_executable(spec) == ("group_basis_last_season_final",)
    line = reading_line(reading_parts(spec), "es")
    assert "tabla final de la temporada pasada" in line and "aún no disponible" in line
    bootstrap, batch = world()
    selected = select_matches(spec.selection, Context(bootstrap, calendar_from_batch(batch), BatchMinutes(batch)))
    assert selected.matches == () and selected.not_executable == ("group_basis_last_season_final",)


# -------------------------------------------------------------------------------------------------- groups

def test_top_half_today_is_read_from_the_finished_table():
    bootstrap, batch = world()
    calendar = calendar_from_batch(batch)
    team_ids = [t["id"] for t in bootstrap["teams"]]
    table = table_today(calendar, bootstrap["teams"])
    top = group_members("top_half", table)
    assert len(top) == len(team_ids) // 2 and top == frozenset(table[: len(team_ids) // 2])
    selected = select_matches(v2({"group": {"name": "top_half"}}).selection,
                              Context(bootstrap, calendar, BatchMinutes(batch)))
    assert selected.matches and all(m.opponent in top for m in selected.matches)


# ---------------------------------------------------------------------------------------------- the blocks

def test_numbers_are_server_formatted_with_dot_decimals():
    assert bc.formatted(1.256, 2).display == "1.26"
    assert bc.formatted(-0.001, 1).display == "0.0"
    assert bc.formatted(82, 1, " %").display == "82.0 %"
    with pytest.raises(ValueError):
        bc.formatted(float("nan"))


def test_a_block_breaks_the_contract_with_a_bare_number_an_unknown_id_or_no_fallback():
    good = bc.Block("HeroStat", {"label": "xG", "value": bc.formatted(1.2, 2)}, "xG 1.20")
    assert bc.block_errors(good) == ()
    assert good.to_dict()["props"]["value"] == {"value": 1.2, "display": "1.20"}
    assert "bare_number:props.value" in bc.block_errors(bc.Block("HeroStat", {"value": 1.2}, "x"))
    assert "unknown_block" in bc.block_errors(bc.Block("Nope", {}, "x"))
    assert "empty_fallback" in bc.block_errors(bc.Block("HeroStat", {}, " "))
    assert "unknown_prop" in bc.block_errors(bc.Block("HeroStat", {"colour": "red"}, "x"))


def test_the_registry_holds_todays_blocks_and_what_each_accepts():
    for name in ("HeroStat", "StatGrid", "FootNote", "ProvenanceStamp", "MatchBars", "PairedBars", "ShotMap",
                 "ZonePitch", "StatTable", "CoverageLine", "ReadingSlot", "CardShell"):
        assert name in bc.REGISTRY
    assert bc.accepts("ShotMap", "shot") and not bc.accepts("ShotMap", "team_match")
    assert bc.accepts("MatchBars", "team_match")
    for block in bc.REGISTRY.values():
        for grain in block.accepts.grains:
            assert block.accepts.fields <= GRAIN_FIELDS[grain], (block.id, grain)


# ------------------------------------------------------------------------------------------------ the flag

def test_the_flag_is_off_by_default(monkeypatch):
    monkeypatch.delenv("FPL_COMPOSER", raising=False)
    assert composer_enabled() is False
    monkeypatch.setenv("FPL_COMPOSER", "true")
    assert composer_enabled() is True


#: PR 3 put the contract to work: the v1 engine selects through it, the v1 taps wrap it, the one "not played yet"
#: rule serves every per-GW surface. Anything else reaching it is a new adopter and must be named here.
ADOPTERS = {"query_engine", "query_taps", "query_spec", "player_form", "composer", "card_route",
            "query_alternatives_v2",
            # PR 6, door v2
            "query_door_v2_text", "query_brakes_v2", "query_tool_v2", "query_turn_v2", "orch_config",
            # PR 8, the context pack and the short reading
            "context_pack", "short_reading", "card_reading",
            # C9b: the one table builder reads the one "not played yet" rule
            "team_card",
            # C11b: side-by-side comparisons without compare_to
            "composer_side",
            # C12b: shots / xG / goals for or against, and the shot filter, from the shot store
            "composer_shots"}


def test_only_the_named_adopters_import_the_contract():
    pattern = re.compile(r"\b(?:%s)\b" % "|".join(NEW))
    users = {path.stem for path in PKG.rglob("*.py")
             if path.stem not in NEW and pattern.search(path.read_text(encoding="utf-8"))}
    assert users == ADOPTERS
