"""One table builder (composable answers, C9b): the top-N groups, the team card and the reading's facts order clubs
the same way, ties included. Made-up clubs and scores only."""
from __future__ import annotations

from fpl_grounded_assistant import team_card
from fpl_grounded_assistant.composer import ComposeData, compose
from fpl_grounded_assistant.context_pack import build_pack
from fpl_grounded_assistant.match_selection import Context, group_members, select_matches, table_today
from fpl_grounded_assistant.query_spec_v2 import parse_spec_v2

#: Ids run against the alphabet: by id Zinc comes before Ash, by name after it.
NAMES = ("Zinc City", "Yew Town", "Fern United", "Elder FC", "Dock Rovers", "Cove Albion", "Bay Athletic",
         "Ash Park")
TEAMS = [{"id": i, "name": n, "short_name": n[:3].upper()} for i, n in enumerate(NAMES, start=1)]


def fixture(fid, home, away, score=(2, 1), **flags):
    return {"id": fid, "event": 1, "team_h": home, "team_a": away, "team_h_score": score[0],
            "team_a_score": score[1], "kickoff_time": f"2026-09-01T1{fid}:00:00Z", **(flags or {"finished": True})}


#: Four identical 2-1 home wins: the winners (ids 1-4) are exactly level, and so are the losers (ids 5-8).
CALENDAR = [fixture(n, n, n + 4) for n in range(1, 5)]
EXPECTED = ["Elder FC", "Fern United", "Yew Town", "Zinc City", "Ash Park", "Bay Athletic", "Cove Albion",
            "Dock Rovers"]


def names(ids):
    return [NAMES[i - 1] for i in ids]


def test_clubs_level_on_points_difference_and_goals_are_listed_by_name():
    rows = team_card.league_table(CALENDAR, TEAMS)
    assert len({(r["points"], r["gd"], r["gf"]) for r in rows[:4]}) == 1            # an exact tie
    assert [r["name"] for r in rows] == EXPECTED
    assert [r["position"] for r in rows] == list(range(1, 9))


def test_the_groups_order_is_the_same_one():
    ids = table_today(CALENDAR, TEAMS)
    assert names(ids) == EXPECTED and ids != sorted(ids)
    assert sorted(names(group_members("top_half", ids))) == sorted(EXPECTED[:4])


def test_a_top_6_selection_the_team_card_and_the_reading_agree(monkeypatch):
    monkeypatch.setenv("FPL_COMPOSER", "true")
    bootstrap = {"teams": TEAMS, "elements": [], "events": [{"id": 1, "finished": True}],
                 "_all_fixtures": CALENDAR}
    spec = parse_spec_v2({"v": 2, "selection": {"match_set": {"group": {"name": "top6"}}}})
    selected = select_matches(spec.selection, Context(bootstrap, CALENDAR))
    top6 = {NAMES.index(n) + 1 for n in EXPECTED[:6]}
    assert {m.opponent for m in selected.matches} == top6
    for club in TEAMS:
        place = team_card.build_team_card(club["id"], bootstrap)["table"]["position"]
        assert place == EXPECTED.index(club["name"]) + 1
        assert (club["id"] in top6) == (place <= 6)
    asked = parse_spec_v2({"v": 2, "selection": {"subject": {"clubs": ["Zinc City"]}}})
    data = ComposeData(bootstrap, CALENDAR)
    facts = build_pack(asked, compose(asked, data, "en"), data, "en")
    assert next(f.text for f in facts if f.kind == "table").startswith("Zinc City are 4th today")


def test_played_is_the_one_not_played_yet_rule_everywhere():
    """A provisionally finished match counts; a live score and a match with no gameweek do not."""
    calendar = [fixture(1, 1, 5, finished=False, finished_provisional=True),
                fixture(2, 2, 6, finished=False, finished_provisional=False),
                {**fixture(3, 3, 7), "event": None}]
    rows = {r["name"]: r for r in team_card.league_table(calendar, TEAMS)}
    assert (rows["Zinc City"]["points"], rows["Zinc City"]["played"]) == (3, 1)
    assert rows["Yew Town"]["played"] == 0 and rows["Fern United"]["played"] == 0
    assert table_today(calendar, TEAMS)[0] == 1
    card = team_card.build_team_card(1, {"teams": TEAMS, "elements": [], "events": [{"id": 1}],
                                         "_all_fixtures": calendar})["table"]
    assert card["played"] == 1 and len(card["form"]) == 1                # the form is the table's own matches
