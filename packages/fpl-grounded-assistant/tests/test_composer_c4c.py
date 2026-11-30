"""C4c: reading-part alternatives, labelled chips, the audited fallback level, and the level-4 reading guard.
Made-up league from test_composer: no licensed number anywhere."""
from __future__ import annotations

import json
from dataclasses import replace

import pytest
from fastapi.testclient import TestClient

from fpl_grounded_assistant import card_route
from fpl_grounded_assistant import composer as composer_mod
from fpl_grounded_assistant.composer import compose
from fpl_grounded_assistant.query_alternatives_v2 import LABELS, alternatives
from fpl_grounded_assistant.query_spec_v2 import parse_spec_v2
from fpl_grounded_assistant.query_taps_v2 import PILL_PATHS, apply_tap_v2

from test_composer import block, spec, world

MAP = {"template_hint": "map"}
CASES = [
    spec({"last_matches": {"n": 5, "of": "all"}}, presentation=MAP),
    spec({}, presentation=MAP),
    spec({"opponent": ["Birch City"]}, presentation=MAP),
    spec({"venue": "home", "last_matches": {"n": 5, "of": "all"}}, presentation=MAP),
    spec({"window": {"kind": "season"}, "result": "win"}, presentation=MAP),
]


@pytest.mark.parametrize("lang", ["es", "en"])
@pytest.mark.parametrize("case", range(len(CASES)))
def test_every_alternative_is_a_tap_that_composes_a_real_card(case, lang):
    s = CASES[case]
    card = compose(s, world(), lang)
    offered = [a for p in card["reading"]["parts"] for a in p["alternatives"]]
    assert offered, card["reading"]
    for alt in offered:
        assert set(alt) == {"label", "tap"} and alt["label"] and alt["tap"]["path"] in PILL_PATHS
        edited = apply_tap_v2(s, alt["tap"]["path"], alt["tap"]["value"])
        assert edited.to_dict() != s.to_dict()  # not merely the defaults list: see _stated
        assert compose(edited, world(), lang)["fallback_level"] in (1, 2)


def test_every_part_carries_alternatives_and_the_block_carries_none():
    card = compose(CASES[0], world(), "es")
    assert all("alternatives" in p for p in card["reading"]["parts"])
    assert all("alternatives" not in p for p in block(card, "ReadingLine")["props"]["parts"])


def test_the_current_choice_is_never_offered():
    labels = [a["label"] for a in alternatives(CASES[3], "venue.home", "es")]
    assert labels == ["Fuera", "Casa y fuera"]
    labels = [a["label"] for a in alternatives(CASES[0], "last.all_alone", "en")]
    assert labels == ["Last 10", "Season"]


def test_labels_es_en_golden():
    assert [a["label"] for a in alternatives(CASES[1], "window.season", "es")] == ["Últimos 5", "Últimos 10"]
    assert [a["label"] for a in alternatives(CASES[2], "opponent", "en")] == ["All opponents"]
    assert [a["label"] for a in alternatives(CASES[4], "result.win", "es")] == ["Todos"]
    assert alternatives(CASES[0], "pending", "es") == []
    assert set(LABELS["es"]) == set(LABELS["en"])


def test_a_chip_is_a_label_and_a_spec_that_composes():
    card = compose(spec({"opponent": ["Nowhere Wanderers"]}), world(), "en")
    (chip,) = card["chips"]
    assert set(chip) == {"label", "spec"} and chip["label"] == "Without unknown names"
    assert compose(parse_spec_v2(chip["spec"]), world(), "en")["fallback_level"] in (1, 2)


def test_level_4_keeps_its_card_when_the_reading_line_fails(monkeypatch):
    def broken(*a, **k):
        raise RuntimeError("reading down")

    monkeypatch.setattr(composer_mod, "_reading", broken)
    card = compose(spec({"opponent": ["Nowhere Wanderers"]}), world(), "es")
    assert (card["template"], card["fallback_level"]) == ("refusal", 4)
    assert "Nowhere Wanderers" in block(card, "SummaryLine")["fallback_text"]


def test_post_card_compose_writes_the_fallback_level_to_the_real_audit(monkeypatch, tmp_path):
    import fpl_server  # noqa: PLC0415

    data = world()
    monkeypatch.setenv("FPL_COMPOSER", "true")
    monkeypatch.setenv("AUDIT_LOG_DIR", str(tmp_path))
    monkeypatch.delenv("FPL_INTERNAL_TOKEN", raising=False)
    monkeypatch.setattr(fpl_server, "_bootstrap", dict(data.bootstrap))
    monkeypatch.setattr(fpl_server, "_CARD_LIMIT", card_route.WindowLimit(5, 60.0))
    monkeypatch.setattr(composer_mod, "server_data", lambda bootstrap, lang="es": data)

    body = {"kind": "compose", "locale": "es", "spec": CASES[0].to_dict(),
            "tap": {"path": "selection.match_set.window", "value": {"kind": "season"}}}
    response = TestClient(fpl_server.app).post("/card", json=body)
    assert response.status_code == 200, response.text
    level = response.json()["card"]["fallback_level"]
    lines = [json.loads(line) for f in tmp_path.rglob("*") if f.is_file()
             for line in f.read_text(encoding="utf-8").splitlines() if line]
    assert lines and lines[-1]["card_kind"] == "compose" and lines[-1]["fallback_level"] == level
