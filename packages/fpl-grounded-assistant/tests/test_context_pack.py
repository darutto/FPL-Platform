"""The context pack and the short reading (composable answers, PR 8). Made-up league (``test_composer.world``) with
made-up scorers: no real number anywhere. The model is a stub; a paid provider raises."""
from __future__ import annotations

import copy
import dataclasses
import datetime as dt
import json

import pytest
import requests
from fastapi.testclient import TestClient

import fpl_server
from fpl_grounded_assistant import card_route, query_tool
from fpl_grounded_assistant import orchestrator as orch_mod
from fpl_grounded_assistant import query_tool_v2 as door
from fpl_grounded_assistant import short_reading as sr
from fpl_grounded_assistant.audit import _token_components
from fpl_grounded_assistant.card_reading import new_budget
from fpl_grounded_assistant.composer import compose
from fpl_grounded_assistant.context_pack import POPULAR_OWNERSHIP_PCT, build_pack
from fpl_grounded_assistant.query_spec_v2 import parse_spec_v2
from fpl_grounded_assistant.quota import reset_quota

from test_composer import world
from test_query_door import Script, calls, says

FLAGS = ("FPL_QUERY_DOOR_V2", "FPL_QUERY_LAYER", "FPL_COMPOSER", "FPL_CARD_READING",
         "FOOTBALL_INTELLIGENCE_ENABLED")


@pytest.fixture(autouse=True)
def _no_paid_call(monkeypatch):
    def raiser(*_a, **_k):
        raise AssertionError("a test reached a paid provider")

    monkeypatch.setattr(requests, "post", raiser)
    monkeypatch.setattr(requests.Session, "request", raiser)
    for name in ("OPENAI_API_KEY", "ANTHROPIC_API_KEY", "GOOGLE_API_KEY", "GEMINI_API_KEY", "TYPESAFE_API_KEY",
                 "FPL_ORCH_LOOP_ENABLED", "FPL_ORCH_LOOP_PROMPT_ENABLED", "FPL_JEV_MODE") + FLAGS:
        monkeypatch.delenv(name, raising=False)


def on(monkeypatch):
    for name in ("FPL_QUERY_DOOR_V2", "FPL_COMPOSER", "FPL_CARD_READING"):
        monkeypatch.setenv(name, "1")


def player(element_id, name, team, owned, element_type=4):
    return {"id": element_id, "web_name": name, "first_name": "", "second_name": name, "team": team,
            "selected_by_percent": str(owned), "element_type": element_type, "now_cost": 60}


def league():
    """The composer's world, each score (2-1 to the home club) told by its scorers."""
    data = world()
    data.bootstrap["elements"] = [
        player(11, "Quillon", 1, 40.0), player(12, "Rosmund", 1, POPULAR_OWNERSHIP_PCT - 0.1),
        player(21, "Tavish", 2, 3.0), player(31, "Umber", 3, 2.0), player(41, "Wendel", 4, 2.0),
        player(51, "Yarrow", 5, 2.0), player(61, "Zephyr", 6, 2.0)]
    star = {1: 11, 2: 21, 3: 31, 4: 41, 5: 51, 6: 61}
    for f in data.calendar:
        if f["team_h_score"] is None:
            f["stats"] = []
            continue
        home, away = star[f["team_h"]], star[f["team_a"]]
        f["stats"] = [
            {"identifier": "goals_scored", "h": [{"element": home, "value": 2}], "a": [{"element": away, "value": 1}]},
            {"identifier": "assists", "h": [{"element": 12 if f["team_h"] == 1 else home, "value": 1}], "a": []},
            {"identifier": "own_goals", "h": [], "a": []}]
    return data


def spec(reading="short", subject=None, **match_set):
    subject = subject or {"kind": "team", "clubs": ["Alder Town"]}
    return parse_spec_v2({"v": 2, "selection": {"subject": subject, "match_set": match_set},
                          "presentation": {"reading": reading}})


def pack(data=None, lang="en", **match_set):
    data = data or league()
    asked = spec(**(match_set or {"last_matches": {"n": 2, "of": "all"}}))
    return build_pack(asked, compose(asked, data, lang), data, lang)


def texts(facts, kind):
    return [f.text for f in facts if f.kind == kind]


# ------------------------------------------------------------------------------------------------------ the pack

def test_the_pack_golden():
    """Alder Town's last two: GW5 at home (won 2-1), GW6 away (lost 1-2)."""
    facts = pack()
    assert [f.id for f in facts] == [f"f{i}" for i in range(1, len(facts) + 1)]
    assert [(f.kind, f.text) for f in facts] == [
        ("card", "Shots: 7 (Alder Town, in this selection)"),
        ("card", "Goals: 3 (Alder Town, in this selection)"),
        ("card", "xG: 1.50 (Alder Town, in this selection)"),
        ("table", "Alder Town are 1st today with 9 points (table computed from results)"),
        ("result", "Alder Town beat Fir Athletic 2-1 in GW5"),
        ("result", "Alder Town lost 1-2 to Birch City in GW6"),
        ("position", "Alder Town stayed 1st after GW5 (table computed from results)"),
        ("position", "Alder Town stayed 1st after GW6 (table computed from results)"),
        ("gap", "after GW6, Alder Town led the table by 6 points from Cedar Rovers"),
        ("streak", "Alder Town have conceded in 6 matches in a row up to GW6"),
        ("scorer", "in GW5, the scorers for Alder Town were: Quillon (2)"),
        ("scorer", "in GW6, the scorers for Alder Town were: Quillon"),
        ("popular", "Quillon (owned by 40.0% today) had 3 goals in GW5–6")]


def test_the_same_input_gives_the_same_pack_and_spanish_has_the_same_facts():
    data = league()
    assert pack(data) == pack(data)
    assert [(f.id, f.kind, f.club) for f in pack(data, "es")] == [(f.id, f.kind, f.club) for f in pack(data, "en")]
    assert "de propiedad hoy" in texts(pack(data, "es"), "popular")[0]


def test_under_the_threshold_a_player_is_not_popular():
    assert not [t for t in texts(pack(), "popular") if "Rosmund" in t]
    data = league()
    data.bootstrap["elements"][1]["selected_by_percent"] = str(POPULAR_OWNERSHIP_PCT)
    assert [t for t in texts(pack(data), "popular") if t.startswith("Rosmund")]


def test_streaks_run_over_the_season_not_the_cards_subset():
    """Alder won GW1, 3, 5 and lost GW2, 4, 6. At home only, the card holds three wins; the season holds no run."""
    facts = pack(venue="home")
    assert [t for t in texts(facts, "result") if " beat " in t] == texts(facts, "result")
    assert not [t for t in texts(facts, "streak") if "unbeaten" in t]
    assert [t for t in texts(facts, "streak") if "conceded in" in t]


def test_stats_that_do_not_add_up_to_the_score_give_no_scorer():
    data = league()
    for f in data.calendar:
        f["stats"] = []
    facts = pack(data)
    assert not texts(facts, "scorer") and not texts(facts, "popular") and texts(facts, "result")


def test_an_own_goal_is_said_as_one():
    data = league()
    gw5 = next(f for f in data.calendar if f["event"] == 5)
    gw5["stats"] = [{"identifier": "goals_scored", "h": [{"element": 11, "value": 1}], "a": []},
                    {"identifier": "own_goals", "h": [], "a": [{"element": 51, "value": 1}]}]
    assert "in GW5, the scorers for Alder Town were: Quillon, Yarrow (own goal)" in texts(pack(data), "scorer")


def test_the_table_before_a_match_leaves_that_kickoff_out():
    facts = pack(last_matches={"n": 5, "of": "all"})
    moved = texts(facts, "position")
    assert len(moved) == 5 and all("GW" in t and "table computed from results" in t for t in moved)
    assert not [t for t in moved if "GW1" in t]            # before GW1 the club had played nothing


def test_a_card_about_no_club_has_no_pack():
    asked = parse_spec_v2({"v": 2, "selection": {"subject": {"kind": "team"}},
                           "computation": {"metric": "team_goals"}, "presentation": {"reading": "short"}})
    assert build_pack(asked, {"blocks": []}, league(), "es") == ()


# ----------------------------------------------------------------------------------------------------- the check

FACTS = pack()
RESULT = next(f for f in FACTS if f.kind == "result")


def check(raw):
    return sr.check(raw, FACTS, league().bootstrap)


def test_a_reading_gets_the_facts_whole_phrases():
    text, outcome = check(f"A good sign: {{{RESULT.id}}}. There is a chance to build on it.")
    assert outcome == "ok" and RESULT.text in text and "{" not in text


def test_a_fact_that_opens_a_sentence_is_capitalised_and_chips_are_allowed():
    text, outcome = check(f"{{{RESULT.id}}}, so the Bench Boost could pay off.")
    assert outcome == "ok" and text.startswith("Alder Town")


@pytest.mark.parametrize("raw, outcome", [
    ("They have 7 wins, {f1}.", sr.REJECT_DIGIT),                       # a forged number
    ("{f1}: that is 40% of it.", sr.REJECT_DIGIT),
    ("{f1}, seven in a row.", sr.REJECT_NUMBER_WORD),
    ("{f1}, el tercero seguido.", sr.REJECT_NUMBER_WORD),
    ("{f999} is a good sign.", sr.REJECT_UNKNOWN_FACT),
    ("A fine week for them.", sr.REJECT_NO_FACT),
    ("{f1}, and Tavish could gain.", sr.REJECT_NAME),                   # a player no fact was quoted for
    ("{f1}. Birch City next.", sr.REJECT_NAME),
    ("{f1}, unlike birch city.", sr.REJECT_NAME),
    ("{f1}, as Mbeki said.", sr.REJECT_CAPITALISED),                    # a name from outside the league
    ("{f1}. One. Two things. And more.", sr.REJECT_LENGTH),
    ("{f1} " + "very " * 100, sr.REJECT_LENGTH),
    ("**{f1}**", sr.REJECT_MARKUP),
    ("{f1}\n- more", sr.REJECT_MARKUP),
    ("{f1} {total}", sr.REJECT_MARKUP),
    ("", sr.REJECT_EMPTY),
])
def test_anything_the_model_adds_of_its_own_gives_no_reading(raw, outcome):
    assert check(raw) == (None, outcome)


def test_the_model_sees_the_card_and_the_pack_and_nothing_typed():
    data = league()
    asked = spec(last_matches={"n": 2, "of": "all"})
    card = compose(asked, data, "en")
    sent = json.loads(sr.user_message(card, FACTS))
    assert set(sent) == {"card", "facts"} and set(sent["facts"][0]) == {"id", "text"}
    assert "ShotMap" not in json.dumps(sent) and '"P1' not in json.dumps(sent)


# ----------------------------------------------------------------------------------------------- through the door

class Reader:
    def __init__(self, text="{f1}: something to build on.", **kw):
        self.reply, self.calls = sr.Reply(text, 120, 30, 0, **kw), []

    def __call__(self, system, user):
        self.calls.append((system, user))
        return self.reply


def part(reading="short", club="Alder Town"):
    return {"spec": {"selection": {"subject": {"kind": "team", "clubs": [club]},
                                   "match_set": {"last_matches": {"n": 2, "of": "all"}}},
                     "presentation": {"reading": reading}}, "quotes": [club]}


def run(monkeypatch, parts, reader, text="How are Alder Town and Birch City doing", flags=True):
    on(monkeypatch)
    if not flags:
        monkeypatch.delenv("FPL_CARD_READING")
    data = league()
    bootstrap = {**data.bootstrap, "_question": text, "_query_today": dt.date(2026, 10, 10), door.DATA_KEY: data,
                 "_query_locale": "en", door.READER_KEY: reader, door.READING_BUDGET_KEY: new_budget()}
    return query_tool.answer_call({"parts": parts, "context_ignored": [{"quote": text}]}, bootstrap), bootstrap


def slots(out):
    return [[b for b in p["card"]["blocks"] if b["id"] == "ReadingSlot"] for p in out["query"]["parts"]]


def test_short_puts_the_reading_under_the_reading_line(monkeypatch):
    reader = Reader()
    out, _ = run(monkeypatch, [part()], reader)
    blocks = out["query"]["parts"][0]["card"]["blocks"]
    assert [b["id"] for b in blocks[:2]] == ["ReadingLine", "ReadingSlot"] and len(reader.calls) == 1
    assert blocks[1]["props"]["text"] == blocks[1]["fallback_text"]
    assert blocks[1]["fallback_text"] in query_tool.contract.final_text(out["query"])
    budget = out["query_audit"]["budget"]
    assert budget["trace"]["emitted"] == 1
    assert {k: v for k, v in budget.items() if k != "trace"} == {
        "interpretation_calls": 1, "reading_calls": 1, "reading_outcome": "ok", "reading_input_tokens": 120,
        "reading_output_tokens": 30, "reading_cache_read_tokens": 0}


@pytest.mark.parametrize("reading, flags", [("none", True), ("short", False)])
def test_none_or_the_flag_off_never_calls_the_model(monkeypatch, reading, flags):
    reader = Reader()
    out, _ = run(monkeypatch, [part(reading)], reader, flags=flags)
    assert reader.calls == [] and slots(out) == [[]]
    budget = out["query_audit"]["budget"]
    assert budget["trace"]["emitted"] == 1
    assert {k: v for k, v in budget.items() if k != "trace"} == {"interpretation_calls": 1, "reading_calls": 0}


@pytest.mark.parametrize("reader, outcome", [
    (Reader("They have 9 wins."), sr.REJECT_NO_FACT), (Reader("{f1}, 9 wins."), sr.REJECT_DIGIT),
    (Reader(None), "error"), (Reader(None, timed_out=True), "timeout")])
def test_a_reading_that_fails_leaves_the_card_as_it_was(monkeypatch, reader, outcome):
    out, _ = run(monkeypatch, [part()], reader)
    plain, _ = run(monkeypatch, [part("none")], Reader())
    a, b = out["query"]["parts"][0]["card"], plain["query"]["parts"][0]["card"]
    assert (a["blocks"], a["coverage"]) == (b["blocks"], b["coverage"])
    assert len(reader.calls) == 1 and out["query_audit"]["budget"]["reading_outcome"] == outcome


def test_a_reader_that_raises_changes_nothing(monkeypatch):
    def boom(*_a):
        raise RuntimeError("down")

    out, _ = run(monkeypatch, [part()], boom)
    assert out["query"]["parts"][0]["state"] == "answered" and slots(out) == [[]]
    assert out["query_audit"]["budget"]["reading_outcome"] == "error"


def test_one_reading_call_a_turn_across_parts_and_calls(monkeypatch):
    reader = Reader()
    out, bootstrap = run(monkeypatch, [part(), part(club="Birch City")], reader)
    assert [len(s) for s in slots(out)] == [1, 0] and len(reader.calls) == 1
    again = query_tool.answer_call({"parts": [part()]}, {**bootstrap, "_question": "Alder Town"})
    assert len(reader.calls) == 1 and slots(again) == [[]]
    assert again["query_audit"]["budget"]["reading_calls"] == 1


# ------------------------------------------------------------------------------------------------- the pill edit

def test_a_pill_edit_drops_the_reading_and_asks_for_none(monkeypatch):
    on(monkeypatch)
    data = league()
    tap = card_route.ComposeTap(path="selection.match_set.venue", value="home")
    body = card_route.compose_card_body(spec().to_dict(), tap, data.bootstrap, "es", data=data)
    assert body["card"]["spec"]["presentation"]["reading"] == "none"
    assert not [b for b in body["card"]["blocks"] if b["id"] == "ReadingSlot"]


def test_the_card_route_never_writes_a_reading(monkeypatch):
    on(monkeypatch)
    data = league()
    body = card_route.compose_card_body(spec().to_dict(), None, data.bootstrap, "es", data=data)
    assert not [b for b in body["card"]["blocks"] if b["id"] == "ReadingSlot"]


# ------------------------------------------------------------------------------------------------------ over HTTP

@pytest.mark.parametrize("flag", [True, False])
def test_over_http_the_readings_tokens_are_counted_apart_and_in_the_turn(monkeypatch, flag):
    on(monkeypatch)
    if not flag:
        monkeypatch.delenv("FPL_CARD_READING")
    for name, value in (("FPL_ORCH_ENABLED", "1"), ("FPL_ORCH_PROVIDER", "anthropic"),
                        ("ANTHROPIC_API_KEY", "test-key-never-used"), ("FPL_EVAL_DISABLED", "1")):
        monkeypatch.setenv(name, value)
    data = league()
    bootstrap = {**data.bootstrap, "element_types": [], door.DATA_KEY: dataclasses.replace(data),
                 "_query_today": dt.date(2026, 10, 10)}
    fpl_server._init_bootstrap(bootstrap)
    fpl_server._sessions.clear()
    reset_quota()
    audit, spent = [], []
    monkeypatch.setattr(fpl_server, "write_audit_entry", audit.append)
    monkeypatch.setattr(fpl_server, "_record_turn", lambda _u, tokens, _t: spent.append(tokens))
    script = Script(calls(("query", {"parts": [part()]})), *([says("{f1}: something to build on.")] if flag else []))
    monkeypatch.setattr(orch_mod, "_get_anthropic_client", lambda **_k: script)
    body = TestClient(fpl_server.app).post("/ask", json={"question": "How are Alder Town doing", "locale": "en"}).json()
    reset_quota()
    assert script.extra == 0 and not script.queue
    found = [b for b in body["query"]["parts"][0]["card"]["blocks"] if b["id"] == "ReadingSlot"]
    tokens = audit[-1].tokens
    budget = [c["query"] for c in audit[-1].tool_calls if c.get("query")][0]["budget"]
    assert len(spent) == 1                                             # one message, one quota turn
    if flag:
        assert found and budget["reading_calls"] == 1
        assert (tokens["reading_input"], tokens["reading_output"]) == (100, 10)
        assert tokens["primary_input"] == 100 and spent == [220] == [tokens["total"]]
        assert _token_components(tokens)[:2] == (200, 20)
    else:
        assert not found and "reading_input" not in tokens and spent == [110]
