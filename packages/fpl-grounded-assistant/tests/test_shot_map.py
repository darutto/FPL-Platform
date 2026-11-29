"""A club's shot map: the phrase, the builder and both ask routes, with no model. Made-up league and shots.

The serialized /ask body is also the UI test's fixture (``UPDATE_SHOT_MAP_FIXTURES=1 pytest tests/test_shot_map.py``).
"""
from __future__ import annotations

import json
import os
import pathlib

import pandas as pd
import pytest
from fastapi.testclient import TestClient

import fpl_server
from fpl_grounded_assistant import shot_map
from fpl_grounded_assistant.quota import reset_quota
from fpl_grounded_assistant.zonal_weakness import PENALTY_SITUATION, zone_of
from fpl_grounded_assistant.zonal_weakness_tool import _team_to_store_name
from test_team_card import CLUB, league, team_of

UI_FIXTURE = pathlib.Path(__file__).resolve().parents[2] / "fpl-ui" / "__tests__" / "fixtures" / "shot-map" / "team.json"


def _row(match_id, date, shooting, conceding, player, x, y, xg, result, *, home=True, situation="Open Play",
         minute=10):
    return {"season": "2026-2027", "match_id": match_id, "date": date, "shooting_team": shooting,
            "conceding_team": conceding, "player": player, "is_home_shot": home, "minute": minute,
            "x": x, "y": y, "xg": xg, "situation": situation, "shot_type": "Right Foot", "result": result}


def _world():
    bootstrap, _ = league()
    team = team_of(bootstrap)
    others = [t for t in bootstrap["teams"] if t["id"] != team["id"]]
    me, one, two = (_team_to_store_name(t) for t in (team, others[0], others[1]))
    first, second = "2026-09-01T15:00:00", "2026-09-08T15:00:00"
    rows = [
        # match 2 is stored first: the strip must sort by date
        _row(2, second, two, me, "Them", 0.91, 0.50, 0.40, "Goal"),
        _row(1, first, me, one, "Right Sider", 0.90, 0.25, 0.30, "Goal", minute=23),
        _row(1, first, me, one, "Left Sider", 0.88, 0.75, 0.12, "Saved Shot"),
        _row(1, first, me, one, "Taker", 0.885, 0.50, 0.76, "Goal", situation=PENALTY_SITUATION),
        _row(1, first, me, one, "Taker", 0.72, 0.55, 0.04, "Shot On Post"),
        _row(1, first, me, one, "Left Sider", 0.78, 0.60, 0.03, "Blocked Shot"),
        _row(1, first, me, one, "Unlucky", 0.97, 0.50, 0.00, "OwnGoal"),
        _row(1, first, one, me, "Them", 0.80, 0.40, 0.05, "Missed Shot", home=False),
    ]
    bootstrap[shot_map.STORE_KEY] = pd.DataFrame(rows)
    return bootstrap, team, others


@pytest.mark.parametrize("text", [
    "mapa de tiros de {c}", "¿Mapa de tiros del {c}?", "muéstrame el mapa de tiros del {c} de esta temporada",
    "muéstrame el mapa de tiros del {c} de esta temporada y cómo se compara con su xG",
    "{c} shot map", "Show me the shot map for {c} this season", "shotmap of {c}",
])
def test_the_whole_input_asking_for_a_clubs_shot_map_matches(text):
    bootstrap, team, _ = _world()
    assert shot_map.shot_map_club(text.format(c=CLUB), bootstrap) == team


@pytest.mark.parametrize("text", [
    "{c}", "mapa de tiros", "mapa de tiros de Alder", "mapa de tiros de {c} contra otro", "who is {c}",
    "compara el mapa de tiros de {c} y otro",
])
def test_anything_else_is_not_a_shot_map_question(text):
    bootstrap, _, _ = _world()
    assert shot_map.shot_map_club(text.format(c=CLUB), bootstrap) is None


def test_totals_count_the_clubs_shots_with_penalties_and_without_own_goals():
    bootstrap, team, _ = _world()
    card = shot_map.team_shot_map(team["id"], bootstrap)
    assert card["totals"] == {"shots": 5, "goals": 2, "xg": 1.25, "penalties": 1}


def test_each_shot_has_one_of_four_types_and_the_woodwork_is_off_target():
    bootstrap, team, _ = _world()
    shots = shot_map.team_shot_map(team["id"], bootstrap)["shots"]
    assert [d["outcome"] for d in shots] == ["goal", "on_target", "goal", "off_target", "blocked"]


def test_a_dot_carries_only_what_its_hover_shows():
    """Player, minute, opponent, xG and type: no match id, date, situation or body part."""
    bootstrap, team, others = _world()
    shots = shot_map.team_shot_map(team["id"], bootstrap)["shots"]
    assert all(set(d) == {"x", "y", "xg", "outcome", "player", "minute", "opponent_short"} for d in shots)
    opponent = shot_map._short(_team_to_store_name(others[0]))
    assert {k: shots[0][k] for k in ("player", "minute", "opponent_short", "xg", "outcome")} == {
        "player": "Right Sider", "minute": 23, "opponent_short": opponent, "xg": 0.3, "outcome": "goal",
    }


def test_a_shot_without_a_minute_keeps_its_dot():
    bootstrap, team, _ = _world()
    bootstrap[shot_map.STORE_KEY]["minute"] = bootstrap[shot_map.STORE_KEY]["minute"].astype(float)
    bootstrap[shot_map.STORE_KEY].loc[1, "minute"] = float("nan")
    shots = shot_map.team_shot_map(team["id"], bootstrap)["shots"]
    assert shots[0]["minute"] is None and shots[1]["minute"] == 10


def test_a_result_outside_the_store_vocabulary_gives_no_map_rather_than_a_guessed_type():
    bootstrap, team, _ = _world()
    bootstrap[shot_map.STORE_KEY].loc[2, "result"] = "Something New"
    assert shot_map.team_shot_map(team["id"], bootstrap) is None


def test_dots_are_coordinates_in_the_store_frame():
    """Known flanks: a right-sider has a LOW y in the store, a left-sider a HIGH one; neither is flipped."""
    bootstrap, team, _ = _world()
    shots = shot_map.team_shot_map(team["id"], bootstrap)["shots"]
    assert (shots[0]["x"], shots[0]["y"]) == (0.9, 0.25) and zone_of(0.9, 0.25) == "in-box / right"
    assert (shots[1]["x"], shots[1]["y"]) == (0.88, 0.75) and zone_of(0.88, 0.75) == "in-box / left"


def test_the_strip_is_by_date_with_a_real_zero_for_a_match_without_shots():
    bootstrap, team, others = _world()
    matches = shot_map.team_shot_map(team["id"], bootstrap)["matches"]
    assert [(m["opponent_short"], m["is_home"], m["shots"], m["goals"], m["xg"]) for m in matches] == [
        (shot_map._short(_team_to_store_name(others[0])), True, 5, 2, 1.25),
        # the opponent shot at home, so the club was away
        (shot_map._short(_team_to_store_name(others[1])), False, 0, 0, 0.0),
    ]


def test_a_broken_row_gives_no_map_rather_than_partial_totals():
    bootstrap, team, _ = _world()
    bootstrap[shot_map.STORE_KEY].loc[1, "xg"] = float("nan")
    assert shot_map.team_shot_map(team["id"], bootstrap) is None


def test_a_club_without_stored_shots_has_no_map():
    bootstrap, _, others = _world()
    assert shot_map.team_shot_map(others[-1]["id"], bootstrap) is None


@pytest.fixture
def client(monkeypatch, tmp_path):
    reset_quota()
    bootstrap, _, _ = _world()
    monkeypatch.setattr(fpl_server, "_bootstrap", bootstrap)
    monkeypatch.setenv("AUDIT_LOG_DIR", str(tmp_path))
    monkeypatch.setenv("FPL_ORCH_ENABLED", "true")

    def boom(*a, **k):
        raise AssertionError("a shot-map phrase must not reach a model")

    import fpl_grounded_assistant.orchestrator as orch
    import fpl_grounded_assistant.reference_resolver as resolver
    monkeypatch.setattr(orch, "ask_orchestrated", boom)
    monkeypatch.setattr(resolver, "resolve_reference", boom)
    monkeypatch.setattr(resolver, "resolve_comparison_followup_llm", boom)
    http = TestClient(fpl_server.app)
    http.bootstrap = bootstrap
    return http


def _check(body, team):
    assert (body["intent"], body["outcome"], body["llm_used"]) == ("team_shot_map", "ok", False)
    assert body["final_text"] == team["name"]
    assert body["shot_map"]["totals"]["shots"] == len(body["shot_map"]["shots"]) == 5
    assert "team_card" not in body


def test_ask_serves_the_shot_map(client):
    team = team_of(client.bootstrap)
    body = client.post("/ask", json={"question": f"mapa de tiros de {CLUB}", "locale": "es"}).json()
    _check(body, team)
    recorded = {k: v for k, v in body.items() if k != "debug"}
    if os.environ.get("UPDATE_SHOT_MAP_FIXTURES"):
        UI_FIXTURE.parent.mkdir(parents=True, exist_ok=True)
        UI_FIXTURE.write_text(json.dumps(recorded, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    assert json.loads(UI_FIXTURE.read_text(encoding="utf-8")) == recorded


def test_session_serves_the_shot_map_even_with_context_to_resolve(client, monkeypatch):
    team = team_of(client.bootstrap)
    session_id = client.post("/session").json()["session_id"]
    from fpl_grounded_assistant.conversation_state import ConversationState
    monkeypatch.setattr(ConversationState, "has_resolvable_context", lambda self: True)
    body = client.post(f"/session/{session_id}/ask", json={"question": f"mapa de tiros de {CLUB}"}).json()
    _check(body, team)


def test_other_answers_carry_no_shot_map_key(client):
    body = client.post("/ask", json={"question": CLUB}).json()
    assert body["intent"] == "team_card" and "shot_map" not in body, body
