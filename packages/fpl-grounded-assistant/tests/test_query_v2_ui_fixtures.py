"""The UI's door-v2 answer fixtures are ``answer_call_v2``'s own ``query`` blocks on the synthetic league of
``test_composer`` (composable answers, C5b). This fails when the committed file drifts; regenerate with
``UPDATE_QUERY_V2_FIXTURES=1 pytest tests/test_query_v2_ui_fixtures.py``."""
from __future__ import annotations

import datetime as dt
import json
import os
import pathlib

from fpl_grounded_assistant import query_tool
from fpl_grounded_assistant import query_tool_v2 as door
from fpl_grounded_assistant.rank_condition_guard import RAW_QUESTION_KEY
from test_composer import world

UI_FIXTURE = (pathlib.Path(__file__).resolve().parents[2] / "fpl-ui" / "__tests__" / "fixtures" / "composed"
              / "answers.json")


def _club(name, **match_set):
    selection = {"subject": {"kind": "team", "clubs": [name]}}
    if match_set:
        selection["match_set"] = match_set
    return {"selection": selection}


def _part(spec, quote, **extra):
    return {"spec": spec, "quotes": [quote], **extra}


def _block(question, parts, lang="es", **call):
    data = world()
    bootstrap = {**data.bootstrap, RAW_QUESTION_KEY: question, query_tool.TODAY_KEY: dt.date(2026, 10, 1),
                 door.DATA_KEY: data}
    output = door.answer_call_v2({"parts": parts, **call}, bootstrap, lang)
    assert "detail" not in output["query_audit"], output["query_audit"]
    return output["query"]


def _answers() -> dict:
    last5 = {"last_matches": {"n": 5, "of": "all"}}
    flank = {"selection": {"subject": {"kind": "team", "clubs": ["Birch City"]}, "side": "against"}}
    versus = {"selection": {"versus": ["Alder Town", "Birch City"]}}
    return {
        "one_card": _block("shots of Alder Town", [_part(_club("Alder Town", **last5), "shots of Alder Town")]),
        # two cards, one part that only asks, and a sentence of background
        "mixed": _block(
            "I am fed up. Alder Town shots, Birch City shots and what they give away down their right",
            [_part(_club("Alder Town", **last5), "Alder Town shots"),
             _part(_club("Birch City", **last5), "Birch City shots"),
             _part(flank, "down their right", unclear={"field": "flank", "side": "right"})],
            context_ignored=[{"quote": "I am fed up"}]),
        "clarification": _block("what they give away down their right",
                                [_part(flank, "down their right", unclear={"field": "flank", "side": "right"})]),
        "not_supported": _block("Alder Town head to head with Birch City", [_part(versus, "head to head")]),
        "unread": _block("Alder Town shots, with Birch City in mind",
                         [_part(_club("Alder Town", **last5), "Alder Town shots"),
                          _part(_club("Cedar Rovers", **last5), "shots")]),
        "nothing": _block("who wins next week", [],
                          not_expressible=[{"kind": "future", "quote": "next week"}]),
    }


def test_the_ui_fixtures_are_the_doors_own_output():
    recorded = json.loads(json.dumps(_answers(), ensure_ascii=False))
    if os.environ.get("UPDATE_QUERY_V2_FIXTURES"):
        UI_FIXTURE.write_text(json.dumps(recorded, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    assert json.loads(UI_FIXTURE.read_text(encoding="utf-8")) == recorded
