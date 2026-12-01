"""What the model reads before a door v2 turn (composable answers, PR 6).

    prepare_turn(question, bootstrap) -> the user message to send

With the door off it returns *question* unchanged and calls nothing. On: the pre-route is asked (its verdict is
left in the turn's bootstrap for the audit), and the message says what is on screen and whether it asks for several
things. The notes go to the model only: the brakes read the user's raw text.
"""
from __future__ import annotations

import json
from typing import Any

from fpl_grounded_assistant.orch_config import is_query_door_v2_enabled
from fpl_grounded_assistant.query_door_v2_text import CARD_ON_SCREEN_NOTE, SPLIT_NOTE
from fpl_grounded_assistant.query_spec import QuerySpecError
from fpl_grounded_assistant.query_spec_v2 import parse_spec_v2
from fpl_grounded_assistant.query_tool_v2 import CONTEXT_KEY, PREROUTE_KEY
from fpl_grounded_assistant.rank_condition_guard import RAW_QUESTION_KEY


def prepare_turn(question: str, bootstrap: dict[str, Any]) -> str:
    """*bootstrap* is the turn's own copy: the pre-route verdict is written to it."""
    if not is_query_door_v2_enabled():
        return question
    from fpl_grounded_assistant.jev_router.preroute import SPLIT, preroute  # noqa: PLC0415 -- only with the door on

    decision = preroute(str(bootstrap.get(RAW_QUESTION_KEY) or question))
    bootstrap[PREROUTE_KEY] = decision.audit()
    notes = SPLIT_NOTE if decision.decision == SPLIT else ""
    context = bootstrap.get(CONTEXT_KEY)
    if context is not None:
        try:                                  # only a spec that parses reaches the model, in the parser's own form
            spec = parse_spec_v2(dict(context)).to_dict()
            notes += CARD_ON_SCREEN_NOTE.format(spec=json.dumps(spec, ensure_ascii=False, separators=(",", ":")))
        except (QuerySpecError, TypeError, ValueError):
            bootstrap.pop(CONTEXT_KEY)
    return notes + question
