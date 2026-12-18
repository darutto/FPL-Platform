"""C12c: a paragraph Jev splits is answered one door v2 turn per ask. Synthetic only: the made-up league, Jev and
the model stubbed, every paid provider raises."""
from __future__ import annotations

import pytest
import requests

import fpl_server
from fpl_grounded_assistant import query_split_v2 as split
from fpl_grounded_assistant.jev_router import preroute as pre
from fpl_grounded_assistant.query_contract import final_text
from fpl_grounded_assistant.query_door_v2_text import SPLIT_NOTE
from fpl_grounded_assistant.quota import reset_quota

from test_query_door import Script, calls, says
from test_query_door_v2 import _no_paid_call, club, http, part  # noqa: F401 -- the raiser fixture

TWO = "Alder Town shots against Birch City. Also Cedar Rovers shots in their last 5"
THREE = "Alder Town shots. Birch City shots? Cedar Rovers shots"


class Recording(Script):
    def __init__(self, *responses) -> None:
        super().__init__(*responses)
        self.sent: list[str] = []

    def create(self, **kwargs):
        self.sent.append(str(kwargs["messages"][-1]["content"]))
        return super().create(**kwargs)


class Jev:
    """Answers the pre-route with *choice*, and the cut questions: ``new``/``request``/``depends`` by piece index."""

    def __init__(self, choice="split", new=(), background=(), depends=(), status=200):
        self.choice, self.new, self.background, self.depends, self.status = choice, new, background, depends, status
        self.requests: list[dict] = []

    def __call__(self, url, headers=None, json=None, timeout=None):
        assert url == pre.JEV_URL
        self.requests.append(json)
        answers = {"parts": {"type": "choice", "choice": self.choice, "confidence": 0.9}}
        for key in json["questions"]:
            if key == "parts":
                continue
            i = int(key[1:])
            yes = {"b": i in self.new, "r": i not in self.background, "d": i in self.depends}[key[0]]
            answers[key] = {"type": "noul", "noul": 0.9 if yes else 0.1}
        body = {"answers": answers, "usage": {"input_tokens": 100}}
        return type("R", (), {"status_code": self.status, "json": lambda _s: body})()


def turn(monkeypatch, text, script, jev, *, flag=True):
    if flag:
        monkeypatch.setenv(split.SPLIT_BY_CODE_ENV, "1")
    monkeypatch.setenv("TYPESAFE_API_KEY", "test-key-never-used")
    audit, client, url = http(monkeypatch, script, "ask")
    monkeypatch.setattr(requests, "post", jev)
    body = client.post(url, json={"question": text, "locale": "en"}).json()
    fpl_server._sessions.clear()
    reset_quota()
    logged = [c["query"] for e in audit for c in e.tool_calls if c.get("query")]
    return body, logged


def ask(name, quote, **match_set):
    return calls(("query", {"parts": [part(club(name, **match_set), quote)]}))


VS_BIRCH = {"opponent": ["Birch City"]}


# ------------------------------------------------------------------------------------------------- the cuts

@pytest.mark.parametrize("text", [TWO, THREE, "goals and xG for Alder Town", "hi", "", "?? and ¿qué tal Birch?",
                                  "Tengo a Haaland. Y los tiros de Alder Town; también Birch City"])
def test_the_pieces_cover_the_message_exactly(text):
    assert "".join(split.candidates(text)) == text


def test_a_single_sentence_carries_no_extra_questions():
    assert split.candidates("Alder Town shots") == ["Alder Town shots"]
    assert split.boundary_questions(["Alder Town shots"]) == {}


CURRENT_CUT = ("The message is cut right before `after`. Does `after` start a new, separate request that needs its "
               "own answer? No when it only continues the same request (another metric, filter or condition of the "
               "same analysis, such as 'goals and xG' or 'with and without him').")
V2_CUT = ("The message is cut right before `after`. Is `after` a new ask? It is a new ask when it has a new subject "
          "(another player or team), a new period or window (other gameweeks, home or away, another group of "
          "opponents), or a new kind of question (a table, a map, a ranking, a comparison). It is the same ask when "
          "it only adds more metrics for the same subject and period, such as 'goals and xG', or a condition of the "
          "same analysis, such as 'with and without him'.")


@pytest.mark.parametrize("value, wording", [(None, V2_CUT), ("v1", CURRENT_CUT), ("", CURRENT_CUT), ("v3", CURRENT_CUT),
                                            ("true", CURRENT_CUT), ("v2", V2_CUT)])
def test_the_flag_changes_only_the_cut_question(monkeypatch, value, wording):
    pieces = split.candidates(THREE)
    monkeypatch.delenv(split.CUT_WORDING_ENV, raising=False)
    unset = split.boundary_questions(pieces)
    if value is not None:
        monkeypatch.setenv(split.CUT_WORDING_ENV, value)
    asked = split.boundary_questions(pieces)
    assert list(asked) == list(unset)
    for key, judgment in asked.items():
        expected = unset[key]
        if key.startswith("b"):
            expected = {**expected, "instructions": {**expected["instructions"], "question": wording}}
        assert judgment == expected
    assert [asked[k]["instructions"]["question"] for k in ("b1", "b2")] == [wording, wording]


def test_the_v2_wording_is_sent_and_named_in_the_audit(monkeypatch):
    monkeypatch.setenv(split.CUT_WORDING_ENV, "v2")
    jev = Jev(new=(1,))
    script = Recording(ask("Alder Town", "Alder Town shots against Birch City", **VS_BIRCH),
                       ask("Cedar Rovers", "Cedar Rovers shots"))
    _, logged = turn(monkeypatch, TWO, script, jev)
    assert jev.requests[0]["questions"]["b1"]["instructions"]["question"] == V2_CUT
    assert logged[-1]["budget"]["split"]["cut_wording"] == "v2"


def test_with_the_flag_off_the_jev_request_is_byte_identical(monkeypatch):
    assert pre.build_request("q") == {"model": pre.JEV_MODEL, "state": "q", "questions": {"parts": pre.QUESTION}}
    jev = Jev(new=(1,))
    script = Recording(calls(("query", {"parts": [part(club("Alder Town"), "Alder Town shots against Birch City"),
                                                  part(club("Cedar Rovers"), "Cedar Rovers shots")]})))
    body, _ = turn(monkeypatch, TWO, script, jev, flag=False)
    assert jev.requests == [pre.build_request(TWO)]
    assert script.sent == [SPLIT_NOTE + TWO] and body["query"]["parts"][1]["state"] == "answered"


# -------------------------------------------------------------------------------------------- one call per ask

def test_two_asks_are_two_calls_and_two_ordered_parts(monkeypatch):
    monkeypatch.delenv(split.CUT_WORDING_ENV, raising=False)
    jev = Jev(new=(1,))
    script = Recording(ask("Alder Town", "Alder Town shots against Birch City", **VS_BIRCH),
                       ask("Cedar Rovers", "Cedar Rovers shots"))
    body, logged = turn(monkeypatch, TWO, script, jev)
    assert len(jev.requests) == 1 and set(jev.requests[0]["questions"]) == {"parts", "r0", "r1", "b1", "d1"}
    assert script.sent == ["Alder Town shots against Birch City.", "Also Cedar Rovers shots in their last 5"]
    assert script.extra == 0 and not script.queue
    parts = body["query"]["parts"]
    assert [p["spec"]["selection"]["subject"]["clubs"] for p in parts] == [["Alder Town"], ["Cedar Rovers"]]
    assert [p["state"] for p in parts] == ["answered", "answered"]
    assert body["outcome"] == "ok" and body["final_text"] == final_text(body["query"])
    budget = logged[-1]["budget"]
    assert budget["interpretation_calls"] == 2
    assert budget["split"] == {"source": "jev_boundaries", "spans": 2, "background": 0, "dependent": 0,
                               "cut_wording": "v2", "outcomes": ["answered", "answered"]}
    assert budget["preroute"]["decision"] == "split"


def test_three_asks_are_three_calls_in_order(monkeypatch):
    jev = Jev(new=(1, 2))
    script = Recording(ask("Alder Town", "Alder Town"), ask("Birch City", "Birch City"),
                       ask("Cedar Rovers", "Cedar Rovers"))
    body, logged = turn(monkeypatch, THREE, script, jev)
    assert script.sent == ["Alder Town shots.", "Birch City shots?", "Cedar Rovers shots"]
    assert [p["spec"]["selection"]["subject"]["clubs"][0] for p in body["query"]["parts"]] == [
        "Alder Town", "Birch City", "Cedar Rovers"]
    assert logged[-1]["budget"]["interpretation_calls"] == 3


def test_one_ask_failing_still_returns_the_others(monkeypatch):
    jev = Jev(new=(1, 2))
    script = Recording(ask("Alder Town", "Alder Town"), says("prose, no query"), ask("Cedar Rovers", "Cedar Rovers"))
    body, logged = turn(monkeypatch, THREE, script, jev)
    parts = body["query"]["parts"]
    assert [p["state"] for p in parts] == ["answered", "pending", "answered"]
    assert parts[1]["reason"] == split.SPAN_FAILED and parts[1]["quotes"] == ["Birch City shots?"]
    assert logged[-1]["budget"]["split"]["outcomes"] == ["answered", "failed", "answered"]


def test_an_ask_that_raises_sinks_no_other(monkeypatch):
    jev = Jev(new=(1,))
    script = Recording(ask("Alder Town", "Alder Town shots against Birch City", **VS_BIRCH))   # the second call has no answer
    body, _ = turn(monkeypatch, TWO, script, jev)
    assert [p["state"] for p in body["query"]["parts"]] == ["answered", "pending"]


def test_a_dependent_ask_gets_the_ask_before_it_quoted(monkeypatch):
    text = "Alder Town shots against Birch City. And for Cedar Rovers?"
    jev = Jev(new=(1,), depends=(1,))
    script = Recording(ask("Alder Town", "Alder Town shots against Birch City", **VS_BIRCH),
                       ask("Cedar Rovers", "Cedar Rovers"))
    body, logged = turn(monkeypatch, text, script, jev)
    assert script.sent[1] == split.CONTEXT_NOTE.format(text="Alder Town shots against Birch City.") + \
        "And for Cedar Rovers?"
    assert script.sent[0] == "Alder Town shots against Birch City."
    assert logged[-1]["budget"]["split"]["dependent"] == 1
    assert "dependent" in logged[-1]["budget"]["trace"]["spans"]


# ------------------------------------------------------------------------------------------- today's path

def test_a_joiner_inside_one_ask_stays_one_ask(monkeypatch):
    for text in ("goals and xG for Alder Town", "Alder Town shots with and without Birch City"):
        jev = Jev(new=())                     # Jev sees no new request at the joiner
        script = Recording(ask("Alder Town", "Alder Town"))
        body, logged = turn(monkeypatch, text, script, jev)
        assert len(split.candidates(text)) >= 2 and "b1" in jev.requests[0]["questions"]
        assert script.sent == [SPLIT_NOTE + text] and len(jev.requests) == 1
        assert "split" not in logged[-1]["budget"]
        trace = logged[-1]["budget"]["trace"]
        assert trace["fallback"] and trace["plan"] == "one_ask"
        assert trace["candidates"] == len(split.candidates(text))


def test_a_piece_that_is_no_ask_is_quoted_as_context_never_lost(monkeypatch):
    text = "I have three Alder Town players. Birch City shots. Cedar Rovers shots"
    jev = Jev(new=(1, 2), background=(0,))
    script = Recording(ask("Birch City", "Birch City"), ask("Cedar Rovers", "Cedar Rovers"))
    body, logged = turn(monkeypatch, text, script, jev)
    note = split.CONTEXT_NOTE.format(text="I have three Alder Town players.")
    assert script.sent == [note + "Birch City shots.", note + "Cedar Rovers shots"]
    assert logged[-1]["budget"]["split"]["background"] == 1
    trace = logged[-1]["budget"]["trace"]
    assert trace["spans"] == ["background", "request", "request"]
    assert [p["span"] for p in trace["parts"]] == [1, 2]
    assert trace["emitted"] == 2 and not trace["fallback"]


@pytest.mark.parametrize("jev", [Jev(status=500, new=(1,)), Jev(choice="single", new=(1,))])
def test_no_split_verdict_is_today_s_path_with_one_jev_call(monkeypatch, jev):
    script = Recording(ask("Alder Town", "Alder Town shots against Birch City", **VS_BIRCH))
    turn(monkeypatch, TWO, script, jev)
    assert len(jev.requests) == 1 and len(script.sent) == 1


def test_malformed_cut_answers_fall_back():
    assert split.plan(["a. ", "b"], {"r0": {"noul": 0.9}})[0] is None
    assert split.plan(["a"], {})[1] == "pieces_out_of_range"


# ------------------------------------------------------------------------------------- cap, audit, early turns

def test_the_merge_caps_the_parts_and_says_so():
    from fpl_grounded_assistant.query_door_v2_text import MAX_PARTS
    one = {"state": "answered", "reason": None, "reason_kind": None, "message": None, "quotes": ["q"],
           "spec": None, "chips": [], "card": None}
    output = {"query": {"v": 2, "parts": [one] * MAX_PARTS}, "query_audit": {"parts": [{}] * MAX_PARTS}}
    asks = [split.Ask("a", ()), split.Ask("b", ())]
    merged = split.merge(asks, [output, output], "en", {"source": "jev_boundaries", "spans": 2}, None)
    assert len(merged["query"]["parts"]) == MAX_PARTS and merged["query"]["parts_dropped"] is True
    assert len(merged["query_audit"]["parts"]) == MAX_PARTS
    small = split.merge(asks, [output, None], "en", {}, None)
    assert small["query"]["parts_dropped"] is True       # MAX_PARTS answered + 1 pending
    alone = split.merge(asks[:1], [None], "en", {}, None)
    assert alone["query"]["parts_dropped"] is False


def test_the_audit_holds_no_text(monkeypatch):
    import dataclasses
    import json
    text = "SECRET-BACKGROUND here. Alder Town shots SECRET-ONE. Also Cedar Rovers shots SECRET-TWO"
    jev = Jev(new=(1, 2), background=(0,), depends=(2,))
    script = Recording(ask("Alder Town", "Alder Town shots"), says("prose SECRET-PROSE"))
    monkeypatch.setenv(split.SPLIT_BY_CODE_ENV, "1")
    monkeypatch.setenv("TYPESAFE_API_KEY", "test-key-never-used")
    audit, client, url = http(monkeypatch, script, "ask")
    monkeypatch.setattr(requests, "post", jev)
    client.post(url, json={"question": text, "locale": "en"})
    fpl_server._sessions.clear()
    reset_quota()
    query_audits = [c["query"] for e in audit for c in e.tool_calls if c.get("query")]
    assert query_audits and query_audits[-1]["budget"]["split"]["spans"] == 2
    dumped = json.dumps(query_audits, default=str) + json.dumps(
        [e.query_preroute for e in audit], default=str)
    assert "SECRET" not in dumped


def test_a_turn_answered_before_the_pre_route_asks_jev_nothing(monkeypatch):
    from fpl_grounded_assistant import orchestrator as orch_mod
    from test_query_door_v2 import on

    class Closed:
        def is_open(self):
            return True

    on(monkeypatch)
    monkeypatch.setenv(split.SPLIT_BY_CODE_ENV, "1")
    monkeypatch.setenv("TYPESAFE_API_KEY", "test-key-never-used")
    jev = Jev(new=(1,))
    monkeypatch.setattr(requests, "post", jev)
    result = orch_mod.ask_orchestrated(TWO, {}, client=Script(), _gate=Closed())
    assert result.outcome == orch_mod.OUTCOME_COOLDOWN and jev.requests == []


# ------------------------------------------------------------------------------- an ask another tool answered

def test_an_ask_answered_by_another_tool_reaches_the_user_in_order(monkeypatch):
    jev = Jev(new=(1, 2))
    script = Recording(ask("Alder Town", "Alder Town"), calls(("get_current_gameweek", {})),
                       says("CARRIED-ANSWER about the gameweek"), ask("Cedar Rovers", "Cedar Rovers"))
    body, logged = turn(monkeypatch, THREE, script, jev)
    parts = body["query"]["parts"]
    assert [p["state"] for p in parts] == ["answered", "answered", "answered"]
    assert parts[0]["spec"]["selection"]["subject"]["clubs"] == ["Alder Town"]
    assert parts[2]["spec"]["selection"]["subject"]["clubs"] == ["Cedar Rovers"]
    carried = parts[1]["carried"]
    assert carried["kind"] == "tool" and carried["tool"] == "get_current_gameweek"
    assert "CARRIED-ANSWER" in carried["text"] and parts[1]["quotes"] == ["Birch City shots?"]
    text = body["final_text"]
    assert text.index("CARRIED-ANSWER") > 0 and text == final_text(body["query"])
    assert logged[-1]["budget"]["split"]["outcomes"] == ["answered", "carried", "answered"]
    assert "CARRIED-ANSWER" not in str(logged)


def test_the_merged_budget_sums_the_readings():
    one = {"state": "answered", "reason": None, "reason_kind": None, "message": None, "quotes": ["q"],
           "spec": None, "chips": [], "card": None}

    def out(n):
        return {"query": {"v": 2, "parts": [one]}, "query_audit": {"parts": [{}], "budget": {
            "reading_calls": 1, "reading_input_tokens": n, "reading_output_tokens": 2 * n,
            "reading_cache_read_tokens": 3 * n}}}

    asks = [split.Ask("a", ()), split.Ask("b", ())]
    budget = split.merge(asks, [out(10), out(5)], "en", {}, None)["query_audit"]["budget"]
    assert (budget["reading_calls"], budget["reading_input_tokens"], budget["reading_output_tokens"],
            budget["reading_cache_read_tokens"]) == (2, 15, 30, 45)


def test_trace_no_cut_and_empty_read(monkeypatch):
    script = Recording(calls(("query", {"parts": []})))
    _, logged = turn(monkeypatch, "Alder Town shots", script, Jev())
    trace = logged[-1]["budget"]["trace"]
    assert trace["candidates"] == 1 and trace["plan"] == "no_cut"
    assert trace["empty"] == "empty_parts" and trace["emitted"] == 0 and trace["parts"] == []


def test_trace_merge_cap(monkeypatch):
    first = calls(("query", {"parts": [part(club("Alder Town"), "Alder Town")] * 5}))
    script = Recording(first, ask("Cedar Rovers", "Cedar Rovers"))
    _, logged = turn(monkeypatch, TWO, script, Jev(new=(1,)))
    trace = logged[-1]["budget"]["trace"]
    assert trace["emitted"] == 6 and trace["truncated"]
    assert trace["spans"] == ["request", "dropped"]
    assert trace["parts"][-1]["outcome"] == "dropped"
