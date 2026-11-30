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


def _row(match_id, date, shooting, conceding, player, x, y, xg, result, *, home=True, situation="Open Play"):
    return {"season": "2026-2027", "match_id": match_id, "date": date, "shooting_team": shooting,
            "conceding_team": conceding, "player": player, "is_home_shot": home, "minute": 10,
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
        _row(1, first, me, one, "Right Sider", 0.90, 0.25, 0.30, "Goal"),
        _row(1, first, me, one, "Left Sider", 0.88, 0.75, 0.12, "Saved Shot"),
        _row(1, first, me, one, "Taker", 0.885, 0.50, 0.76, "Goal", situation=PENALTY_SITUATION),
        _row(1, first, me, one, "Taker", 0.72, 0.55, 0.04, "Shot On Post"),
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
    assert card["totals"] == {"shots": 4, "goals": 2, "xg": 1.22, "penalties": 1}
    assert [d["outcome"] for d in card["shots"]] == ["goal", "on_target", "goal", "other"]


def test_dots_are_bare_coordinates_in_the_store_frame():
    """Known flanks: a right-sider has a LOW y in the store, a left-sider a HIGH one; neither is flipped."""
    bootstrap, team, _ = _world()
    shots = shot_map.team_shot_map(team["id"], bootstrap)["shots"]
    assert all(set(d) == {"x", "y", "xg", "outcome"} for d in shots)
    assert (shots[0]["x"], shots[0]["y"]) == (0.9, 0.25) and zone_of(0.9, 0.25) == "in-box / right"
    assert (shots[1]["x"], shots[1]["y"]) == (0.88, 0.75) and zone_of(0.88, 0.75) == "in-box / left"


def test_the_strip_is_by_date_with_a_real_zero_for_a_match_without_shots():
    bootstrap, team, others = _world()
    matches = shot_map.team_shot_map(team["id"], bootstrap)["matches"]
    assert [(m["opponent_short"], m["is_home"], m["shots"], m["goals"], m["xg"]) for m in matches] == [
        (shot_map._short(_team_to_store_name(others[0])), True, 4, 2, 1.22),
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
    original = orch.ask_orchestrated
    monkeypatch.setattr(orch, "ask_orchestrated", boom)
    monkeypatch.setattr(resolver, "resolve_reference", boom)
    monkeypatch.setattr(resolver, "resolve_comparison_followup_llm", boom)
    http = TestClient(fpl_server.app)
    http.bootstrap = bootstrap
    http.orchestrate = original
    return http


def _check(body, team):
    assert (body["intent"], body["outcome"], body["llm_used"]) == ("team_shot_map", "ok", False)
    assert body["final_text"] == team["name"]
    assert body["shot_map"]["totals"]["shots"] == len(body["shot_map"]["shots"]) == 4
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


@pytest.fixture
def arsenal(client):
    client.bootstrap["teams"] = [
        {"id": 1, "name": "Arsenal", "short_name": "ARS"},
        {"id": 2, "name": "Newcastle", "short_name": "NEW"},
        {"id": 3, "name": "Chelsea", "short_name": "CHE"},
    ]
    # Shot-store and FPL IDs are independent; calendar pairing also handles a displaced GW.
    client.bootstrap["team_fixtures"] = {1: [
        {"opponent_team": 2, "is_home": True, "gameweek": 2},
        {"opponent_team": 2, "is_home": False, "gameweek": 6},
        {"opponent_team": 3, "is_home": True, "gameweek": 4},
    ]}
    client.bootstrap[shot_map.STORE_KEY] = pd.DataFrame([
        _row(102, "2026-09-08T14:00:00", "Arsenal", "Newcastle United", "A", 0.9, 0.2, 0.3, "Goal"),
        _row(104, "2026-09-15T14:00:00", "Arsenal", "Chelsea", "B", 0.8, 0.7, 0.1, "Saved Shot"),
        _row(106, "2026-09-28T14:00:00", "Arsenal", "Newcastle United", "C", 0.7, 0.5, 0.2, "Missed Shot", home=False),
    ])
    return client


@pytest.mark.parametrize(("question", "gameweeks", "xg"), [
    ("Mapa de tiros de Arsenal vs Newcastle", [2, 6], 0.5),
    ("Mapa de tiros de Arsenal en el partido vs Newcastle", [6], 0.2),
    ("Mapa de tiros del Arsenal contra Newcastle y Chelsea entre GW2 y GW4", [2, 4], 0.4),
    ("Mapa de tiros del Arsenal entre 2026-09-08 y 2026-09-15 contra Chelsea", [4], 0.1),
    ("Arsenal shot map against Newcastle at home", [2], 0.3),
    ("Arsenal shot map in the last 3 gameweeks", [4, 6], 0.3),
    ("Mapa de tiros de Arsenal desde GW4", [4, 6], 0.3),
    ("Mapa de tiros de Arsenal hasta GW4", [2, 4], 0.4),
])
def test_one_match_scope_drives_dots_totals_and_bars(arsenal, question, gameweeks, xg):
    response = arsenal.post("/ask", json={"question": question}).json()
    assert response["outcome"] == "ok", response
    card = response["shot_map"]
    assert [row["gameweek"] for row in card["matches"]] == gameweeks
    assert len(card["shots"]) == card["totals"]["shots"] == sum(m["shots"] for m in card["matches"])
    assert len(card["shots"]) == len(gameweeks)
    assert sum(s["xg"] for s in card["shots"]) == pytest.approx(xg)
    assert card["totals"]["xg"] == pytest.approx(xg)


@pytest.mark.parametrize("surface", ["ask", "session"])
def test_followup_keeps_the_shooting_club_and_the_existing_window(arsenal, surface):
    path = "/ask" if surface == "ask" else f"/session/{arsenal.post('/session').json()['session_id']}/ask"
    card = arsenal.post(path, json={"question": "mapa de tiros de Arsenal entre GW2 y GW4"}).json()["shot_map"]
    body = {"question": "¿Y el partido vs Newcastle?"}
    if surface == "ask":
        body["shot_map_context"] = {"team_id": card["team"]["id"], "scope": card["scope"]}
    filtered = arsenal.post(path, json=body).json()["shot_map"]
    assert filtered["team"]["name"] == "Arsenal"
    assert [m["gameweek"] for m in filtered["matches"]] == [2]
    assert filtered["scope"]["opponents"] == ["Newcastle"]


def test_empty_scope_does_not_return_the_whole_season(arsenal):
    body = arsenal.post("/ask", json={"question": "mapa de tiros de Arsenal vs Chelsea en GW6"}).json()
    assert body["outcome"] == "not_found" and "shot_map" not in body


@pytest.mark.parametrize("loop", ["0", "1"])
@pytest.mark.parametrize("surface", ["ask", "session"])
@pytest.mark.parametrize("omitted_rival", [False, True])
def test_paragraph_uses_a_validated_card_plan(arsenal, monkeypatch, loop, surface, omitted_rival):
    from fpl_grounded_assistant import orchestrator
    from test_query_door import Script, calls

    monkeypatch.setenv("FPL_ORCH_LOOP_ENABLED", loop)
    monkeypatch.setenv("FPL_ORCH_PROVIDER", "anthropic")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test-key")
    monkeypatch.setattr(orchestrator, "ask_orchestrated", arsenal.orchestrate)
    scope = {"gw_from": 2, "gw_to": 4}
    if not omitted_rival:
        scope["opponents"] = ["Newcastle"]
    script = Script(calls((shot_map.SHOT_MAP_TOOL, {"team": "Arsenal", "scope": scope, "blocks": ["shot_map"]})))
    create = script.create

    def check_tool(**kwargs):
        assert shot_map.SHOT_MAP_TOOL in {tool["name"] for tool in kwargs["tools"]}
        return create(**kwargs)

    script.create = check_tool
    monkeypatch.setattr(orchestrator, "_get_anthropic_client", lambda **kwargs: script)
    path = "/ask" if surface == "ask" else f"/session/{arsenal.post('/session').json()['session_id']}/ask"
    payload = {"question": "Estoy repasando al Arsenal. Me interesa el mapa de tiros contra Newcastle entre GW2 y GW4. "
                           "Con la canchita sola me alcanza."}
    body = arsenal.post(path, json=payload).json()
    assert not script.queue and script.extra == 0
    assert body["intent"] == "team_shot_map", body
    if omitted_rival:
        assert body["outcome"] == "needs_clarification" and "shot_map" not in body
    else:
        assert body["outcome"] == "ok" and body["llm_used"] is False
        assert body["shot_map"]["blocks"] == ["shot_map"]
        assert [m["gameweek"] for m in body["shot_map"]["matches"]] == [2]
