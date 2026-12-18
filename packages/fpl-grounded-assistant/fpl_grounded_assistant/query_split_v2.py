"""A paragraph with several asks, split by code (task C12c): one door v2 turn per ask.

    candidates(text)          -> pieces cut at sentence ends and joiners; "".join(pieces) == text, always
    boundary_questions(...)   -> Noul questions asked inside the pre-route's own Jev request (no extra call)
    plan(pieces, answers)     -> the asks, in order, each with the text it may quote as context; or None

Jev cannot extract text, so code proposes the cuts and Jev only judges them: does a new, separate request start
at this cut; is this piece a request at all; does it need the text before it ("and for him?"). A piece that is not
a request (background about the squad, a greeting) is never dropped: it is quoted as context to every ask. A plan
with fewer than two asks, a missing or malformed answer, or more pieces than ``MAX_PIECES`` gives None, and the
turn takes today's path (one call, the split note).

Offered only with ``FPL_QUERY_SPLIT_BY_CODE`` on, and door v2 on (default OFF). Off, nothing here is reached and
the pre-route's request is byte-identical.
"""
from __future__ import annotations

import os
import re
from dataclasses import dataclass
from typing import Any, Mapping, Sequence

from fpl_grounded_assistant.orch_config import is_query_door_v2_enabled

SPLIT_BY_CODE_ENV = "FPL_QUERY_SPLIT_BY_CODE"
_TRUTHY = frozenset({"1", "true", "yes", "on"})
#: C12d: which wording the ``b<i>`` cut question uses. Unset defaults to ``v2``. Set ``v1`` to restore the original.
CUT_WORDING_ENV = "FPL_QUERY_SPLIT_CUT_WORDING"
_CUT_QUESTIONS = {
    "current": "The message is cut right before `after`. Does `after` start a new, separate request that "
               "needs its own answer? No when it only continues the same request (another metric, filter "
               "or condition of the same analysis, such as 'goals and xG' or 'with and without him').",
    "v2": "The message is cut right before `after`. Is `after` a new ask? It is a new ask when it has a new "
          "subject (another player or team), a new period or window (other gameweeks, home or away, another "
          "group of opponents), or a new kind of question (a table, a map, a ranking, a comparison). It is the "
          "same ask when it only adds more metrics for the same subject and period, such as 'goals and xG', or "
          "a condition of the same analysis, such as 'with and without him'.",
}
MAX_PIECES = 6
THRESHOLD = 0.5
SOURCE = "jev_boundaries"
#: The reason a span that did not end in a query part is shown as a pending part.
SPAN_FAILED = "split_ask_failed"
#: An ask answered by a tool other than ``query`` (squad, captain, fixtures...): its text is carried as a part.
#: Shape ``{kind: "tool", tool, text}``; a ``generic_card`` may be added later without a rename.
CARRIED, CARRIED_REASON = "carried", "split_carried_tool"
READING_TOKENS = ("reading_input_tokens", "reading_output_tokens", "reading_cache_read_tokens")

#: A cut after a sentence end, or before a joiner that often opens a new ask. A cut is only a candidate: Jev
#: decides, so "goals and xG for X" stays one ask when Jev sees no new request at " and".
_CUT = re.compile(
    r"(?<=[?.!;])\s+"
    r"|\s+(?=¿)"
    r"|,?\s+(?=(?:y|e|and|also|además|también|plus)\s)",
    re.IGNORECASE,
)

CONTEXT_NOTE = "[Context from the same message, quoted so you can resolve references. Do not answer it: «{text}»]\n"


def split_enabled() -> bool:
    return os.environ.get(SPLIT_BY_CODE_ENV, "").strip().lower() in _TRUTHY and is_query_door_v2_enabled()


def cut_wording() -> str:
    return "v2" if os.environ.get(CUT_WORDING_ENV, "v2").strip().lower() == "v2" else "current"


def candidates(text: str) -> list[str]:
    """Pieces that cover *text* exactly, in order. A piece with no letter or digit is glued to the one before."""
    pieces: list[str] = []
    start = 0
    for match in _CUT.finditer(text):
        if match.start() > start:
            pieces.append(text[start:match.start()])
            start = match.start()
    pieces.append(text[start:])
    glued: list[str] = []
    for piece in pieces:
        if glued and not any(c.isalnum() for c in piece):
            glued[-1] += piece
        elif glued and not any(c.isalnum() for c in glued[-1]):
            glued[-1] += piece
        else:
            glued.append(piece)
    assert "".join(glued) == text
    return glued


def boundary_questions(pieces: Sequence[str]) -> dict[str, Any]:
    """Per cut ``b<i>`` (a new ask starts at piece i), per piece ``r<i>`` (a request) and ``d<i>`` (needs the text
    before it). Empty with fewer than two pieces: a single sentence carries no extra questions."""
    if not 2 <= len(pieces) <= MAX_PIECES:
        return {}
    out: dict[str, Any] = {}
    cut_question = _CUT_QUESTIONS[cut_wording()]
    for i, piece in enumerate(pieces):
        text = piece.strip()
        out[f"r{i}"] = {"type": "noul", "instructions": {
            "question": "Is `piece` a request for some analysis or data, as opposed to background, a greeting or "
                        "a joiner?",
            "piece": text}}
        if i == 0:
            continue
        before = "".join(pieces[:i]).strip()
        out[f"b{i}"] = {"type": "noul", "instructions": {
            "question": cut_question,
            "before": before, "after": text}}
        out[f"d{i}"] = {"type": "noul", "instructions": {
            "question": "Does `piece` need the text before it to be understood (a pronoun such as him or them, "
                        "'the same', 'and for X?' that reuses what was asked before)?",
            "before": before, "piece": text}}
    return out


@dataclass(frozen=True)
class Ask:
    text: str                     # the ask as typed, a slice of the message
    context: tuple[str, ...]      # text it may quote: background pieces, and the ask before when it depends on it

    def message(self) -> str:
        return "".join(CONTEXT_NOTE.format(text=c) for c in self.context) + self.text

    def raw(self) -> str:
        """What the brakes read: the ask and the context it quotes, nothing of the other asks."""
        return " ".join((*self.context, self.text))


@dataclass(frozen=True)
class Plan:
    asks: tuple[Ask, ...]
    background: int               # pieces kept as context only
    dependent: int                # asks that quote the ask before them

    def audit(self) -> dict[str, Any]:
        """Counts and the cut wording's label: no text."""
        return {"source": SOURCE, "spans": len(self.asks), "background": self.background,
                "dependent": self.dependent, "cut_wording": cut_wording()}


def _noul(answers: Mapping[str, Any], key: str) -> float | None:
    answer = answers.get(key)
    value = answer.get("noul") if isinstance(answer, Mapping) else None
    return float(value) if isinstance(value, (int, float)) and 0 <= value <= 1 else None


def plan(pieces: Sequence[str], answers: Mapping[str, Any] | None,
         dispositions: list[str] | None = None) -> tuple[Plan | None, str]:
    """(plan, reason). None means today's path; reason says why, for the audit."""
    if not 2 <= len(pieces) <= MAX_PIECES:
        return None, "pieces_out_of_range"
    if not isinstance(answers, Mapping):
        return None, "no_answers"
    spans: list[list[int]] = []
    for i in range(len(pieces)):
        request, new = _noul(answers, f"r{i}"), (_noul(answers, f"b{i}") if i else 1.0)
        if request is None or new is None or (i and _noul(answers, f"d{i}") is None):
            return None, "malformed_answer"
        if not spans or new >= THRESHOLD:
            spans.append([i])
        else:
            spans[-1].append(i)
    asks, background, dependent = [], [], []
    for span in spans:
        text = "".join(pieces[i] for i in span)
        if max(_noul(answers, f"r{i}") or 0.0 for i in span) >= THRESHOLD:
            disposition = "request"
            asks.append(text)
            dependent.append(span[0] > 0 and (_noul(answers, f"d{span[0]}") or 0.0) >= THRESHOLD)
        else:
            disposition = "background"
            background.append(text.strip())
        if dispositions is not None:
            if disposition == "request" and len(asks) > 1 and dependent[-1]:
                disposition = "dependent"
            dispositions.append(disposition)
    if len(asks) < 2:
        return None, "one_ask"
    built = []
    for k, text in enumerate(asks):
        context = list(background)
        if dependent[k] and k:
            context.append(asks[k - 1].strip())
        built.append(Ask(text.strip(), tuple(context)))
    return Plan(tuple(built), len(background), sum(1 for k, d in enumerate(dependent) if d and k)), "split"


# --------------------------------------------------------------------------------------------------- the merge

def merge(asks: Sequence[Ask], outputs: Sequence[Mapping[str, Any] | None], lang: str,
          plan_audit: Mapping[str, Any], preroute: Mapping[str, Any] | None,
          facts: Mapping[str, Any] | None = None) -> dict[str, Any]:
    """One tool output ``{status, query, query_audit}`` from one per ask, parts in the order asked. An ask with no
    query block (the call failed, the model answered in prose, a crash) is one pending part: it sinks no other."""
    from fpl_grounded_assistant import query_contract as contract  # noqa: PLC0415
    from fpl_grounded_assistant.query_door_v2_text import MAX_PARTS  # noqa: PLC0415
    from fpl_grounded_assistant.query_tool_v2 import (ANSWERED, BLOCK_VERSION, CLARIFICATION,  # noqa: PLC0415
                                                      PENDING, WORDS)

    parts: list[dict[str, Any]] = []
    audit_parts: list[dict[str, Any]] = []
    ignored: list[str] = []
    reports: list[dict[str, Any]] = []
    unread: list[str] = []
    messages: list[str] = []
    outcomes: list[str] = []
    reading = {"reading_calls": 0, **{k: 0 for k in READING_TOKENS}}
    trace = dict(facts or {})
    terminals = []
    reads = []
    emitted = 0
    truncated = False
    spans = list(trace.get("spans", ["request"] * len(asks)))
    requests = (i for i, role in enumerate(spans) if role != "background")
    for ask, output in zip(asks, outputs):
        span = next(requests)
        reads.append({"span": span, "emitted": 0})
        if len(parts) >= MAX_PARTS:
            spans[span] = "dropped"
        carried = output.get(CARRIED) if isinstance(output, Mapping) else None
        if isinstance(carried, Mapping):         # answered by another tool: its text, in the order asked
            parts.append({"state": ANSWERED, "reason": None, "reason_kind": None, "message": None,
                          "quotes": [ask.text], "spec": None, "chips": [], "card": None,
                          "carried": {"kind": "tool", "tool": carried.get("tool"), "text": carried.get("text")}})
            audit_parts.append({"state": ANSWERED, "reason": CARRIED_REASON, "reason_kind": None,
                                "fallback_level": None, "normalized_keys": [], "tool": carried.get("tool")})
            terminals.append({"span": span, "outcome": "answered", "emitted": False})
            outcomes.append("carried")
            continue
        block = output.get("query") if isinstance(output, Mapping) else None
        if not isinstance(block, Mapping) or block.get("v") != BLOCK_VERSION:
            parts.append({"state": PENDING, "reason": SPAN_FAILED, "reason_kind": None,
                          "message": WORDS[lang]["pending"], "quotes": [ask.text], "spec": None, "chips": [],
                          "card": None})
            audit_parts.append({"state": PENDING, "reason": SPAN_FAILED, "reason_kind": None,
                                "fallback_level": None, "normalized_keys": []})
            terminals.append({"span": span, "outcome": SPAN_FAILED, "emitted": False})
            outcomes.append("failed")
            continue
        offset = len(parts)
        own = list(block.get("parts") or [])
        parts += own
        audit_parts += list(((output.get("query_audit") or {}).get("parts")) or [{} for _ in own])
        ignored += list(block.get("context_ignored") or [])
        reports += [{**r, "part": (r["part"] + offset) if isinstance(r.get("part"), int) else r.get("part")}
                    for r in block.get("not_expressible") or ()]
        unread += list(block.get("unread") or [])
        if own and block.get("message"):
            messages.append(str(block["message"]))
        outcomes.append(str(own[0]["state"]) if len(own) == 1 else
                        ("answered" if any(p.get("state") == ANSWERED for p in own) else str(block.get("state"))))
        budget = (output.get("query_audit") or {}).get("budget") or {}
        child = budget.get("trace", {})
        reads[-1].update({key: child[key] for key in ("emitted", "empty", "path", "truncated") if key in child})
        emitted += child.get("emitted", len(own))
        truncated |= bool(block.get("parts_dropped"))
        for i, terminal in enumerate(child.get("parts", [])):
            if offset + i >= MAX_PARTS:
                terminal = {**terminal, "outcome": "dropped"}
            terminals.append({**terminal, "span": span})
        for key in reading:
            reading[key] += int(budget.get(key) or 0)
    dropped = len(parts) > MAX_PARTS
    parts, audit_parts = parts[:MAX_PARTS], audit_parts[:MAX_PARTS]
    states = {p.get("state") for p in parts}
    if ANSWERED in states:
        state = contract.COMPLETE
    elif CLARIFICATION in states or not states:
        state = contract.NEEDS_CLARIFICATION
    else:
        state = contract.DATA_UNAVAILABLE if PENDING in states else contract.UNSUPPORTED
    reason = next((p.get("reason") for p in parts if p.get("state") != ANSWERED), None)
    block = {"v": BLOCK_VERSION, "state": state, "reason": reason, "lang": lang,
             "message": " ".join(messages) or None, "parts": parts, "context_ignored": ignored,
             "not_expressible": reports, "unread": list(dict.fromkeys(unread)), "followup_of_card": False,
             "parts_dropped": dropped}
    budget_out: dict[str, Any] = {"interpretation_calls": len(asks), **reading,
                                  "split": {**plan_audit, "outcomes": outcomes}}
    budget_out["trace"] = {**trace, "spans": spans, "emitted": emitted,
                           "truncated": truncated or dropped, "parts": terminals, "reads": reads}
    if preroute:
        budget_out["preroute"] = dict(preroute)
    audit = {"state": state, "reason": reason, "brake": None, "door": BLOCK_VERSION, "followup": False,
             "parts": audit_parts, "budget": budget_out}
    return {"status": "ok" if state == contract.COMPLETE else state, "query": block, "query_audit": audit}
