"""Captain-candidates table: availability, ownership slots, the unavailable list. Synthetic players only; no network."""
from __future__ import annotations

import importlib.util
from pathlib import Path

import pytest

_SCRIPT = Path(__file__).resolve().parents[3] / "scripts" / "captain_candidates.py"
_spec = importlib.util.spec_from_file_location("_captain_candidates", _SCRIPT)
cc = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(cc)


def _el(i, status="a", chance=None, news="", own=10.0, team=1):
    return {"id": i, "web_name": f"P{i}", "team": team, "status": status, "chance_of_playing_next_round": chance,
            "news": news, "selected_by_percent": str(own)}


@pytest.mark.parametrize("status, chance, state", [
    ("a", None, "ok"), ("a", 100, "ok"), ("d", 75, "doubt"), ("a", 75, "doubt"), ("d", 50, "doubt"),
    ("i", 0, "out"), ("s", 0, "out"), ("u", None, "out"), ("a", 0, "out"),
])
def test_availability_state_follows_fpls_status_and_chance(status, chance, state):
    assert cc.availability(_el(1, status, chance))["state"] == state


@pytest.mark.parametrize("status, chance, shown", [
    ("a", None, "ok"), ("d", 75, "duda 75%"), ("i", 0, "fuera"), ("s", 0, "suspendido"),
])
def test_the_label_says_out_suspended_or_the_chance(status, chance, shown):
    assert cc._availability_label(cc.availability(_el(1, status, chance))) == shown


@pytest.mark.parametrize("status, chance, ok", [("a", None, True), ("d", 75, True), ("d", 50, False), ("i", 0, False), ("d", None, False)])
def test_only_ok_or_a_doubt_of_75_or_more_is_offered(status, chance, ok):
    assert cc.offered(cc.availability(_el(1, status, chance))) is ok


def _cand(i, own, score=None):
    return {"player_id": i, "web_name": f"P{i}", "team_short": "AAA", "selected_by_percent": own,
            "captain_score": score if score is not None else 100 - i, "rank": i}


def test_four_rows_by_score_and_two_by_ownership():
    pool = [_cand(i, own) for i, own in enumerate([5, 6, 7, 8, 9, 55, 10, 70, 11, 12, 13, 14], start=1)]
    table = cc.pick_table(pool)
    assert [r["player_id"] for r in table] == [1, 2, 3, 4, 8, 6]  # most owned first: 70 %, then 55 %
    assert [r["pick_reason"] for r in table] == ["score"] * 4 + ["posesión"] * 2


def test_a_popular_player_already_in_the_score_rows_does_not_use_an_ownership_slot():
    pool = [_cand(i, own) for i, own in enumerate([78, 6, 7, 8, 9, 40, 10, 11, 12, 13, 14, 15], start=1)]
    table = cc.pick_table(pool)
    assert [r["player_id"] for r in table] == [1, 2, 3, 4, 6, 5]  # one ownership row (40 %), then the next by score
    assert [r["pick_reason"] for r in table] == ["score"] * 4 + ["posesión", "score"]


def test_players_outside_the_best_twelve_never_take_an_ownership_slot():
    pool = [_cand(i, 5.0) for i in range(1, 13)] + [_cand(13, 90.0)]
    assert 13 not in {r["player_id"] for r in cc.pick_table(pool)}


def test_a_short_pool_still_gives_a_table():
    assert [r["player_id"] for r in cc.pick_table([_cand(1, 5), _cand(2, 5)])] == [1, 2]


def test_the_unavailable_list_has_owned_flagged_players_most_owned_first():
    bootstrap = {"teams": [{"id": 1, "short_name": "AAA"}], "elements": [
        _el(1, "i", 0, "Thigh injury - Unknown return date", own=22.0),
        _el(2, "d", 50, "Knee injury - 50% chance of playing", own=40.0),
        _el(3, "s", 0, "Suspended until 5 Dec", own=3.0),   # too little ownership to list
        _el(4, "a", 100, "", own=70.0),                     # available
    ]}
    listed = cc.unavailable_relevant(bootstrap)
    assert [r["player_id"] for r in listed] == [2, 1]
    assert "fuera: Thigh injury" in cc._unavailable_line(listed[1])


def _data(hours):
    row = {**_cand(1, 50.0), "form": 5.0, "captain_score": 60.0, "fixtures": [], "pick_reason": "score",
           "availability": cc.availability(_el(1, "d", 75, "Illness - 75% chance of playing"))}
    out = {**_cand(2, 5.0), "captain_score": 50.0, "availability": cc.availability(_el(2, "i", 0, "Calf"))}
    return {"gameweek": 16, "deadline_time": "2026-12-19T11:00:00Z", "generated_at": "x", "hours_to_deadline": hours,
            "table": [row], "candidates": [row], "not_offered": [out],
            "unavailable": [{"player_id": 2, "web_name": "P2", "team_short": "AAA", "selected_by_percent": 22.0,
                             "availability": out["availability"]}]}


def test_the_markdown_shows_state_reason_and_the_bajas():
    md = cc.to_markdown(_data(72))
    assert "| Estado | Motivo |" in md and "| duda 75% | score |" in md
    assert "No se ofrecen" in md and "P2 (AAA, fuera)" in md and "Bajas y dudas" in md
    assert "revisar bajas" not in md


def test_a_close_deadline_asks_for_a_last_look_at_the_news():
    assert "Cierre en 20 h: revisar bajas" in cc.to_markdown(_data(20))


def test_a_derived_tier_of_avoid_is_not_offered_even_when_available():
    ok = cc.availability(_el(1))
    assert cc.offered(ok) and cc.offered(ok, "strong") and not cc.offered(ok, "avoid")
    assert cc._not_offered_reason({"availability": ok}) == "riesgo de minutos"
    assert cc._not_offered_reason({"availability": cc.availability(_el(1, "i", 0))}) == "fuera"
    assert cc._not_offered_reason({"availability": cc.availability(_el(1, "d", 75))}) == "riesgo de minutos"  # offered on chance alone


def test_the_poll_pool_is_midfielders_and_forwards_only():
    """End to end over the checked-in offline bootstrap: no goalkeepers or defenders anywhere in the output."""
    import json
    path = Path(__file__).resolve().parents[3] / "field-notes" / "artifacts" / "captaincy-scoring-bootstrap-complete-fixtures-2026-09-03.json"
    bootstrap = json.loads(path.read_text(encoding="utf-8"))
    data = cc.build(bootstrap, 3)
    assert data["candidates"] and len(data["table"]) == cc.TOP_N_TABLE
    shown = data["table"] + data["candidates"] + data["not_offered"]
    positions = {r["position"] for r in shown}
    assert positions <= {"MID", "FWD"}, positions
    assert len(data["candidates"]) <= cc.POOL_SIZE
    assert all(r["selected_by_percent"] >= cc.RELEVANT_OWNERSHIP for r in data["not_offered"])
    assert [r["rank"] for r in data["candidates"]] == list(range(1, len(data["candidates"]) + 1))
