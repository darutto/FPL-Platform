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

#: C12c: a pre-route already asked for this turn (the split path asks it once, before the per-ask turns).
DECIDED_KEY = "_query_preroute_decided"
from fpl_grounded_assistant.rank_condition_guard import RAW_QUESTION_KEY


def prepare_turn(question: str, bootstrap: dict[str, Any]) -> str:
    """*bootstrap* is the turn's own copy: the pre-route verdict is written to it."""
    if not is_query_door_v2_enabled():
        return question
    from fpl_grounded_assistant.jev_router.preroute import SPLIT, preroute  # noqa: PLC0415 -- only with the door on

    decision = bootstrap.pop(DECIDED_KEY, None)
    if decision is None:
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


def split_turn(text: str, facts: dict[str, Any]) -> tuple[Any, Any, Any]:
    """C12c (``FPL_QUERY_SPLIT_BY_CODE``): ask the pre-route once, with the cut questions in the same Jev request
    when code found two pieces or more. Returns (the decision, the plan or None, the decision each ask's own turn
    is given so it asks Jev nothing)."""
    from fpl_grounded_assistant.jev_router.preroute import SPLIT, PrerouteDecision, preroute  # noqa: PLC0415
    from fpl_grounded_assistant.query_split_v2 import boundary_questions, candidates, plan  # noqa: PLC0415

    pieces = candidates(text)
    extra = boundary_questions(pieces)
    decision = preroute(text, extra=extra or None)
    facts.update(candidates=len(pieces), spans=[], fallback=False)
    found = None
    if decision.decision == SPLIT:
        found, status = plan(pieces, decision.extra_answers, facts["spans"])
        facts.update(plan=status, fallback=found is None)
    else:
        facts["plan"] = "not_requested"
    if len(pieces) < 2:
        facts["plan"] = "no_cut"
    return decision, found, PrerouteDecision("single", "split_span")
