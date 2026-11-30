"""compose(): templates, the fallback ladder, never an empty card, POST /card kind compose (composable answers,
PR 4). Made-up league, made-up shots, made-up manifest: no licensed number anywhere."""
from __future__ import annotations

import itertools

import pandas as pd
import pytest

from fpl_grounded_assistant import card_route
from fpl_grounded_assistant.composer import ComposeData, compose
from fpl_grounded_assistant.dataset_grains import store_shot_source
from fpl_grounded_assistant.query_spec_v2 import parse_spec_v2
from fpl_grounded_assistant.query_taps_v2 import apply_tap_v2, followup

TEAMS = [{"id": i, "name": n, "short_name": c} for i, n, c in (
    (1, "Alder Town", "ALD"), (2, "Birch City", "BIR"), (3, "Cedar Rovers", "CED"), (4, "Dune United", "DUN"),
    (5, "Elm Park", "ELM"), (6, "Fir Athletic", "FIR"), (7, "Gorse FC", "GOR"))]
NAME = {t["id"]: t["name"] for t in TEAMS}
OPPONENTS = [2, 3, 4, 5, 6, 2]                    # Alder meets Birch in GW1 and GW6
FINISHED = 6                                       # GW7 is in progress, Alder's match not played


def _fixture(fid, gw, home, away, score):
    hs, as_ = score if score else (None, None)
    return {"id": fid, "event": gw, "team_h": home, "team_a": away, "team_h_score": hs, "team_a_score": as_,
            "finished": score is not None, "kickoff_time": f"2026-09-{gw * 3:02d}T15:00:00Z"}


def world(manifest=True):
    calendar, shots, entries = [], [], []
    for gw, opp in enumerate(OPPONENTS + [7], start=1):
        home = gw % 2 == 1
        h, a = (1, opp) if home else (opp, 1)
        played = gw <= FINISHED
        fid = 100 + gw
        calendar.append(_fixture(fid, gw, h, a, (2, 1) if played else None))
        if not played:
            continue
        mid = 9000 + gw
        rows = []
        for k in range(3):                         # three shots per side: one goal each for the home side's first
            for team, against, at_home in ((h, a, True), (a, h, False)):
                result = "Goal" if (k == 0 and team == h) or (k == 1 and at_home) else "Saved Shot"
                rows.append({"match_id": mid, "shooting_team": NAME[team], "conceding_team": NAME[against],
                             "is_home_shot": at_home, "player": f"P{team}{k}", "minute": 10 + 20 * k,
                             "x": 0.8 + k / 50, "y": 0.5, "xg": 0.1 * (k + 1), "situation": "Open Play",
                             "shot_type": "Right Foot", "result": result})
        a_goal = {"match_id": mid, "shooting_team": NAME[a], "conceding_team": NAME[h], "is_home_shot": False,
                  "player": f"P{a}g", "minute": 80, "x": 0.9, "y": 0.4, "xg": 0.3, "situation": "Open Play",
                  "shot_type": "Left Foot", "result": "Goal"}
        rows.append(a_goal)
        shots += rows
        entries.append({"match_id": mid, "fixture_id": fid, "home": NAME[h], "away": NAME[a], "date": "",
                        "ingested_at": "", "final": True,
                        "shots_home": sum(r["is_home_shot"] for r in rows),
                        "shots_away": sum(not r["is_home_shot"] for r in rows)})
    bootstrap = {"teams": TEAMS, "elements": [],
                 "events": [{"id": gw, "finished": gw <= FINISHED, "is_current": gw == FINISHED + 1}
                            for gw in range(1, 8)]}
    source = store_shot_source(pd.DataFrame(shots), {"matches": entries} if manifest else {},
                               {t["name"]: t["id"] for t in TEAMS})
    return ComposeData(bootstrap, calendar, shots=source, stamp="2026-27 · J1–J6")


def spec(match_set, subject=None, **extra):
    subject = subject or {"kind": "team", "clubs": ["Alder Town"]}
    raw = {"v": 2, "selection": {"subject": subject, "match_set": match_set, **extra.pop("selection", {})}, **extra}
    return parse_spec_v2(raw)


def block(card, block_id):
    return next(b for b in card["blocks"] if b["id"] == block_id)


# ----------------------------------------------------------------------------------- the map template

def test_a_clubs_last_5_answers_with_its_shots():
    card = compose(spec({"last_matches": {"n": 5, "of": "all"}}, presentation={"template_hint": "map"}),
                   world(), "es")
    assert (card["template"], card["fallback_level"]) == ("map", 1)
    shots = block(card, "ShotMap")["props"]["shots"]
    assert len(shots) == 3 * 4 + 2 * 3            # Alder: 4 shots away (GW2, 4, 6), 3 at home (GW3, 5)
    gws = {p["gameweek"] for p in block(card, "MatchBars")["props"]["points"]}
    assert {"J2", "J3", "J4", "J5", "J6"} <= gws
    assert len(card["coverage"]["covered"]) == 5
    assert card["reading"]["text"].startswith("Últimos 5 (J2–J6)")
    assert "J7 en curso, aún fuera" in card["reading"]["text"]          # the open GW, named
    assert {"player", "minute", "opponent_short", "xg", "outcome"} <= set(shots[0])
    assert block(card, "ProvenanceStamp")["props"]["provenance"]["label"]


def test_the_stat_grid_counts_the_stated_selection_and_names_a_subset():
    full = compose(spec({"last_matches": {"n": 5, "of": "all"}}), world(), "es")
    goals = compose(spec({"last_matches": {"n": 5, "of": "all"}}, selection={"events": {"outcome": ["goal"]}}),
                    world(), "es")
    full_stats = {s["label"]: s["value"]["display"] for s in block(full, "StatGrid")["props"]["stats"]}
    goal_stats = {s["label"]: s["value"]["display"] for s in block(goals, "StatGrid")["props"]["stats"]}
    assert full_stats["Goles"] == goal_stats["Goles de los tiros que acabaron en gol"]
    assert "xG de los tiros que acabaron en gol" in goal_stats                # labelled by its subset
    # presentation never changes a number: a different hint or extras give the same grid
    hinted = compose(spec({"last_matches": {"n": 5, "of": "all"}}, presentation={"template_hint": "map",
                                                                                 "extras": ["FootNote"]}),
                     world(), "es")
    assert block(hinted, "StatGrid") == block(full, "StatGrid")


def test_a_club_v_a_rival_is_their_last_meeting():
    card = compose(spec({"opponent": ["Birch City"]}), world(), "en")
    assert card["fallback_level"] == 1
    assert [p["gameweek"] for p in block(card, "MatchBars")["props"]["points"]] == ["GW6"]
    assert card["reading"]["text"].startswith("Last meeting vs Birch City (GW6)")


def test_a_rival_changed_by_pill_and_by_typing_gives_the_same_spec_and_card(monkeypatch):
    monkeypatch.setenv("FPL_COMPOSER", "true")
    data = world()
    base = spec({"opponent": ["Birch City"]})
    by_pill = apply_tap_v2(base, "selection.match_set.opponent", ["Cedar Rovers"])
    by_text = followup(base.to_dict(), {"selection": {"match_set": {"opponent": ["Cedar Rovers"]}}})
    assert by_pill == by_text
    tap = card_route.ComposeTap(path="selection.match_set.opponent", value=["Cedar Rovers"])
    from_route = card_route.compose_card_body(base.to_dict(), tap, data.bootstrap, "es", data=data)
    typed = card_route.compose_card_body(by_text.to_dict(), None, data.bootstrap, "es", data=data)
    assert from_route["card"] == typed["card"] == compose(by_pill, data, "es")


# --------------------------------------------------------------------------------------------- the ladder

def test_without_a_manifest_the_map_names_what_is_missing_never_zeros():
    card = compose(spec({"last_matches": {"n": 5, "of": "all"}}), world(manifest=False), "es")
    assert (card["fallback_level"], card["reason"]) == (3, "not_covered")
    assert [b["id"] for b in card["blocks"]] == ["ReadingLine", "CoverageLine"]
    assert "J2–J6 sin datos aún" in block(card, "CoverageLine")["fallback_text"]
    assert card["chips"]


def test_a_spec_not_executable_yet_is_a_refusal_with_the_nearest_chip():
    card = compose(spec({"group": {"name": "top6", "basis": "last_season_final"}}), world(), "es")
    assert (card["template"], card["fallback_level"]) == ("refusal", 4)
    assert card["reason"] == "group_basis_last_season_final"
    assert card["chips"] and "aún no disponible" in card["reading"]["text"]


def test_a_score_metric_over_a_v2_selection_composes_by_shape():
    card = compose(spec({"group": {"name": "top_half"}}, computation={"metric": "team_goals"}), world(), "es")
    assert card["fallback_level"] == 2 and card["template"] == "series"
    assert block(card, "StatGrid")["props"]["stats"][0]["value"]["display"].isdigit()


VOCAB = [
    {}, {"window": {"kind": "last_n", "value": 3}}, {"window": {"kind": "gw", "value": 7}},
    {"window": {"kind": "gw_range", "value": [2, 4]}}, {"last_matches": {"n": 3, "of": "filtered"}},
    {"opponent": ["Birch City"]}, {"opponent": ["Gorse FC"]}, {"venue": "home"}, {"result": "win"},
    {"group": {"name": "top6"}}, {"group": {"name": "promoted"}},
    {"group": {"name": "bottom3", "basis": "table_before_match"}},
]
COMPUTATIONS = [None, {"metric": "team_goals"}, {"metric": "team_clean_sheets"}, {"metric": "total_points"}]


@pytest.mark.parametrize("match_set, computation", list(itertools.product(VOCAB, COMPUTATIONS)))
def test_every_spec_of_the_vocabulary_gives_a_card_that_is_never_empty(match_set, computation):
    extra = {"computation": computation} if computation else {}
    player_metric = computation is not None and not computation["metric"].startswith("team_")
    subject = {"kind": "player"} if player_metric else None
    card = compose(spec(match_set, subject, **extra), world(), "es")
    assert card["blocks"], card
    assert 1 <= card["fallback_level"] <= 5
    if card["fallback_level"] in (3, 4):
        assert card["reason"] and card["chips"]
    assert all(b["fallback_text"].strip() for b in card["blocks"])


# --------------------------------------------------------------------------------------------- the route

def test_the_route_is_off_without_the_flag(monkeypatch):
    monkeypatch.delenv("FPL_COMPOSER", raising=False)
    data = world()
    assert card_route.compose_card_body(spec({}).to_dict(), None, data.bootstrap, "es", data=data) is None


def test_a_compose_request_takes_a_path_tap_and_refuses_the_other_kinds_fields():
    req = card_route.CardRequest(kind="compose", spec={"v": 2, "selection": {}},
                                 tap={"path": "selection.match_set.venue", "value": "home"})
    assert isinstance(req.tap, card_route.ComposeTap)
    assert card_route.tap_enum(card_route.ComposeTap(path="free text here", value=1)) == "unknown_path"
    with pytest.raises(ValueError):
        card_route.CardRequest(kind="compose", spec={"v": 2}, team_id=1)


def test_no_route_serves_shots_outside_a_card_body():
    import fpl_server  # noqa: PLC0415

    paths = [getattr(r, "path", "") for r in fpl_server.app.routes]
    assert not [p for p in paths if "shot" in p.lower() or "export" in p.lower()]


# ------------------------------------------------------------------------------------------- C4b follow-ups

def test_a_club_that_does_not_resolve_is_a_level_4_card_with_the_nearest_chip():
    card = compose(spec({"opponent": ["Nowhere Wanderers"]}), world(), "es")
    assert (card["template"], card["fallback_level"]) == ("refusal", 4)
    assert block(card, "ReadingLine")
    assert "No encuentro: Nowhere Wanderers" in block(card, "SummaryLine")["fallback_text"]
    assert card["chips"][0]["label"] == "Sin los nombres no encontrados"
    chip = parse_spec_v2(card["chips"][0]["spec"])
    assert chip.selection.match_set.opponent == () and chip.selection.subject.clubs == ("Alder Town",)
    assert compose(chip, world(), "es")["fallback_level"] in (1, 2)


def test_a_composer_error_still_says_the_reading_line(monkeypatch):
    from fpl_grounded_assistant import composer  # noqa: PLC0415

    def boom(*a, **k):
        raise RuntimeError("synthetic failure")
    monkeypatch.setattr(composer, "_map", boom)
    card = compose(spec({"last_matches": {"n": 5, "of": "all"}}), world(), "es")
    assert card["fallback_level"] == 5
    assert card["reading"]["text"].startswith("Últimos 5")
    assert card["blocks"][0]["fallback_text"].startswith("Últimos 5")


def test_the_open_gameweek_is_named_only_when_the_subject_plays_in_it():
    data = world()
    played = next(f for f in data.calendar if f["event"] == 7)
    assert compose(spec({}), data, "es")["reading"]["text"].endswith("J7 en curso, aún fuera")
    # the open gameweek's Alder match moved away: nothing left to wait for
    data.calendar = [f for f in data.calendar if f is not played]
    assert "en curso" not in compose(spec({}), data, "es")["reading"]["text"]


def test_extras_this_pr_does_not_draw_are_listed_never_dropped():
    card = compose(spec({}, presentation={"extras": ["FixtureStrip"]}), world(), "es")
    assert card["extras_unused"] == ["FixtureStrip"]


def test_the_audit_line_carries_the_fallback_level(tmp_path, monkeypatch):
    import json  # noqa: PLC0415

    monkeypatch.setenv("AUDIT_LOG_DIR", str(tmp_path))
    card_route.audit_card(user_id="u", tier="free", kind="compose", outcome="ok", latency_ms=3, locale="es",
                          fallback_level=3)
    lines = [json.loads(l) for f in tmp_path.rglob("*") if f.is_file() for l in f.read_text().splitlines() if l]
    assert lines and lines[-1]["fallback_level"] == 3 and lines[-1]["card_kind"] == "compose"
