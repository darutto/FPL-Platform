"""Numeric bar sizes the card blocks draw from: the player form series and the comparison figures."""
from __future__ import annotations

import json
from pathlib import Path

from fpl_grounded_assistant import generic_card as gc
from fpl_grounded_assistant.final_response import PlayerFormEntry, PlayerFormMeta

FIXTURE = Path(__file__).parent / "fixtures" / "player_form_card.json"


def _meta(points=(2, 9, -1)):
    # newest first, as the tool sends it
    history = tuple(PlayerFormEntry(gameweek=8 - i, minutes=90, goals_scored=0, assists=0, bonus=0, total_points=p)
                    for i, p in enumerate(points))
    return PlayerFormMeta(web_name="Testman", team_short="ALD", position="MID", n_games=len(points), history=history)


def test_form_bars_are_the_points_column_oldest_first():
    card = gc.compose_player_form(_meta())
    points = card.match_bars["points"]
    assert [(p["label"], p["value_text"], p["size"]) for p in points] == [
        ("GW6", "-1", -1), ("GW7", "9", 9), ("GW8", "2", 2)]
    assert [p["value_text"] for p in reversed(points)] == [row[-1] for row in card.rows]


def test_no_history_serves_null_bars():
    assert gc.generic_card_to_dict(gc.compose_player_form(_meta(())))["match_bars"] is None


def test_the_committed_form_card_is_what_is_served():
    """The UI's tests render this file."""
    got = {lang: gc.generic_card_to_dict(gc.compose_player_form(_meta(), lang)) for lang in ("es", "en")}
    assert json.loads(json.dumps(got, ensure_ascii=False)) == json.loads(FIXTURE.read_text(encoding="utf-8"))
