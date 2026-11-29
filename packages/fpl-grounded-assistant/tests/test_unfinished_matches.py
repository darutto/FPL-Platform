"""A match that has not finished is not a 0: form, history, trend and a one-gameweek ranking."""
from __future__ import annotations

from fpl_grounded_assistant.player_form import get_player_form, played_history

from fpl_grounded_assistant.conversation_fixtures import STANDARD_BOOTSTRAP


def row(gw, fixture, points, minutes=90, score=1):
    return {"round": gw, "fixture": fixture, "total_points": points, "minutes": minutes, "goals_scored": 0,
            "assists": 0, "bonus": 0, "team_h_score": score}


def pending(fixture, finished=False, provisional=False):
    return {"id": fixture, "finished": finished, "finished_provisional": provisional}


def test_a_match_not_kicked_off_is_left_out():
    summary = {"history": [row(11, 108, 2), row(12, 111, 0, 0, None)], "fixtures": [pending(111)]}
    assert [r["round"] for r in played_history(summary)] == [11]


def test_a_match_in_play_is_left_out_and_a_provisionally_finished_one_counts():
    live = {"history": [row(11, 108, 2), row(12, 111, 5, 40)], "fixtures": [pending(111)]}
    assert [r["round"] for r in played_history(live)] == [11]
    over = {"history": [row(12, 111, 5)], "fixtures": [pending(111, provisional=True)]}
    assert [r["round"] for r in played_history(over)] == [12]


def test_a_double_gameweek_keeps_its_finished_match():
    summary = {"history": [row(12, 110, 6), row(12, 111, 0, 0, None)], "fixtures": [pending(111)]}
    assert [r["fixture"] for r in played_history(summary)] == [110]


def test_rows_without_a_fixture_or_score_are_kept():
    assert played_history({"history": [{"round": 3, "total_points": 4}]}) == [{"round": 3, "total_points": 4}]


def test_form_counts_the_last_finished_matches():
    history = [row(gw, 100 + gw, gw) for gw in (9, 10, 11)] + [row(12, 112, 0, 0, None)]
    bootstrap = {**STANDARD_BOOTSTRAP, "_element_summaries": {"1": {"history": history}}}
    out = get_player_form("Haaland", bootstrap, n_games=2)
    assert [h["gameweek"] for h in out["history"]] == [11, 10]
