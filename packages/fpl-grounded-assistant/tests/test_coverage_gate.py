"""The coverage gate runs free and its counts only go up (composable answers, PR 3). Synthetic league only."""
from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "coverage_gate.py"
GOLD = json.loads((Path(__file__).parent / "fixtures" / "coverage_gate_gold.json").read_text(encoding="utf-8"))


@pytest.fixture(scope="module")
def gate():
    spec = importlib.util.spec_from_file_location("coverage_gate", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    sys.modules["coverage_gate"] = module             # its dataclasses need it registered
    spec.loader.exec_module(module)
    return module


def test_the_gold_names_every_classified_question_once():
    ids = [e["id"] for e in GOLD["questions"]]
    assert ids == [f"Q{i}" for i in range(1, 67)]
    for e in GOLD["questions"] + GOLD["leo"]:
        assert sum(k in e for k in ("spec", "v2", "not_spec")) == 1, e["id"]


def test_with_the_flag_off_every_gold_spec_executes_except_the_composer_ones(gate):
    report = gate.run_gate(composer=False)
    refused = {qid: detail for _, qid, _, outcome, detail in report["rows"] if outcome == "refused"}
    composer = {e["id"] for e in GOLD["questions"] + GOLD["leo"] if e.get("composer")}
    assert set(refused) == composer and all("player_venue" in d for d in refused.values())


def test_with_the_flag_on_the_composer_predicates_execute_too(gate):
    report = gate.run_gate(composer=True)
    assert not [qid for _, qid, _, outcome, _ in report["rows"] if outcome == "refused"]
    counts = report["counts"]["questions"]
    assert counts.get("complete", 0) + counts.get("data_unavailable", 0) == sum(
        1 for e in GOLD["questions"] if "spec" in e)


def test_a_double_gameweek_is_refused_by_player_venue_never_guessed(gate):
    report = gate.run_gate(composer=True)
    details = {qid: (outcome, detail) for _, qid, _, outcome, detail in report["rows"]}
    assert details["Q31"] == ("data_unavailable", "double_gameweek_split")


def test_the_v2_gold_specs_answer_as_cards(gate):
    """PR 6: a v2 spec is run to a card. A card of another shape than the one asked for is not counted as one."""
    report = gate.run_gate(composer=True)
    v2 = {e["id"] for e in GOLD["questions"] + GOLD["leo"] if "v2" in e}
    outcomes = {qid: outcome for _, qid, _, outcome, _ in report["rows"] if qid in v2}
    assert outcomes == {"Q6": "v2_not_executable", "Q29": "card_other_shape", "Q32": "card", "L4": "card",
                        "L5": "card", "L8": "card"}
