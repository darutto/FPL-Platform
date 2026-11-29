"""POST /card, kind query: a tap or a chip edits a query card with no model, no session and no quota turn."""
from __future__ import annotations

import json

import pytest

from fpl_grounded_assistant import audit as audit_module
from fpl_grounded_assistant import card_route
from fpl_grounded_assistant.query_reading import render_reading
from fpl_grounded_assistant.query_spec import parse_spec
from fpl_grounded_assistant.query_taps import apply_tap

import fpl_server
from test_query_door import _offline, server  # noqa: F401  (fixtures)

#: One spec per shape of option list: every offered tap must build exactly the spec offered beside it.
SPECS = [
    {"metric": "total_points"},
    {"metric": "total_points", "match_set": [{"pred": "last_n", "value": 5}, {"pred": "venue", "value": "home"}]},
    {"metric": "goals_scored", "filters": [{"field": "position", "op": "eq", "value": "MID"},
                                           {"field": "price", "op": "le", "value": 7.5},
                                           {"field": "owned_now", "op": "lt", "value": 10},
                                           {"field": "minutes_in_window", "op": "ge", "value": 270}]},
    {"metric": "goals_scored", "filters": [{"field": "position", "op": "in", "value": ["MID", "FWD"]}]},
    {"metric": "team_zone_xg_conceded", "grain": "team",
     "filters": [{"field": "zone", "op": "eq", "value": "flank_left"}]},
]


def options(raw, lang):
    return [(part, option) for part in render_reading(parse_spec(raw), lang, None, None)["parts"]
            for option in part["alternatives"]]


@pytest.mark.parametrize("lang", ["es", "en"])
@pytest.mark.parametrize("raw", SPECS)
def test_every_offered_tap_builds_the_spec_offered_beside_it(raw, lang, server):
    offered = options(raw, lang)
    assert offered
    for part, option in offered:
        tapped = apply_tap(parse_spec(raw), option["tap"]["part"], option["tap"]["value"])
        assert tapped.to_dict() == option["spec"], (part["kind"], option["label"])


def test_two_filters_on_one_field_offer_no_tap_that_would_drop_the_other(server):
    raw = {"metric": "total_points", "filters": [{"field": "price", "op": "ge", "value": 5.0},
                                                 {"field": "price", "op": "le", "value": 8.0}]}
    assert not [p for p, _ in options(raw, "es") if p["kind"] == "price"]


@pytest.fixture
def lines(monkeypatch):
    written: list = []
    monkeypatch.setattr(card_route, "write_audit_entry", written.append)
    monkeypatch.setattr(fpl_server, "_CARD_LIMIT", card_route.WindowLimit(3, 60.0))
    for name in ("check_quota", "record_turn"):
        monkeypatch.setattr(fpl_server, name, lambda *a, **k: pytest.fail("a card is free"), raising=False)
    return written


USER = {"X-User-Id": "user_card"}


def post(server, spec, tap=None, **extra):
    body = {"v": 1, "kind": "query", "spec": spec, "locale": "en", **({"tap": tap} if tap else {}), **extra}
    return server.post("/card", json=body, headers=USER)


def test_a_tap_returns_the_edited_card_and_one_enum_audit_line(server, lines):
    response = post(server, {"metric": "total_points"}, {"part": "window", "value": {"pred": "last_n", "value": 3}})
    assert response.status_code == 200, response.text
    body = response.json()
    block = body["card"]
    assert (body["kind"], block["state"], body["outcome"]) == ("query", "complete", "ok")
    assert block["spec"]["match_set"] == [{"pred": "last_n", "value": 3}]
    assert block["changed_parts"] == ["window"] and block["table"]["rows"]
    assert block["reading"]["text"] in body["final_text"]
    (line,) = lines
    assert (line.branch, line.card_kind, line.outcome, line.corrected_part) == ("card", "query", "ok", "window")
    assert (line.question, line.tokens, line.model) == ("", {}, None)
    assert server.audit == []                                    # no chat turn was audited
    assert not fpl_server._sessions


def test_a_chip_spec_runs_as_sent(server, lines):
    response = post(server, {"metric": "goals_scored", "top_n": 3})
    assert response.status_code == 200
    block = response.json()["card"]
    assert block["spec"]["top_n"] == 3 and block["changed_parts"] == []      # no brake: no question to read
    assert lines[0].corrected_part is None


@pytest.mark.parametrize("spec,tap", [
    ({"metric": "nope"}, None),
    ({"metric": "total_points"}, {"part": "zone", "value": "flank_left"}),
    ({"metric": "total_points"}, {"part": "price", "value": {"op": "le", "value": "cheap"}}),
    ({"metric": "total_points", "match_set": [{"pred": "since_date", "value": "10-01"}]}, None),
])
def test_a_refused_spec_or_tap_is_422(server, lines, spec, tap):
    assert post(server, spec, tap).status_code == 422
    assert [line.outcome for line in lines] == ["bad_spec"]


@pytest.mark.parametrize("body", [
    {"kind": "query"}, {"kind": "query", "spec": {"metric": "total_points"}, "team_id": 1},
    {"kind": "query", "spec": {"metric": "total_points"}, "tap": {"part": "metric", "value": "assists"}},
    {"kind": "team", "team_id": 1, "spec": {"metric": "total_points"}},
])
def test_a_bad_body_is_422(server, lines, body):
    assert server.post("/card", json=body, headers=USER).status_code == 422


def test_the_card_rate_limit_covers_query_cards(server, lines):
    codes = [post(server, {"metric": "total_points"}).status_code for _ in range(4)]
    assert codes == [200, 200, 200, 429]


def test_the_written_audit_line_carries_the_tapped_part(tmp_path):
    entry = audit_module.make_audit_entry(question="", branch="card", outcome="ok", card_kind="query",
                                          latency_ms=1, corrected_part="price")
    audit_module.write_audit_entry(entry, log_dir=str(tmp_path))
    (path,) = tmp_path.glob("*.ndjson")
    assert json.loads(path.read_text(encoding="utf-8"))["corrected_part"] == "price"
