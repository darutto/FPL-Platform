"""The reading's place in a turn: its own budget, one call at most, and the ReadingSlot block (PR 8).

    new_budget() -> the turn's counter (one per turn: every ``query`` call of the turn shares it)
    add_reading(card, spec, data, lang, budget, reader, bootstrap) -> whether a call was made or refused

The budget is counted apart from interpretation, and is inside the same chat message: no extra quota turn. Its
tokens are added to the turn's totals.
"""
from __future__ import annotations

from typing import Any, Mapping

from fpl_grounded_assistant.block_contract import Block, block_errors
from fpl_grounded_assistant.context_pack import build_pack
from fpl_grounded_assistant.query_spec_v2 import QuerySpecV2
from fpl_grounded_assistant.short_reading import OVER_CAP, Reader, write_reading

MAX_READING_CALLS = 1


def new_budget() -> dict[str, Any]:
    return {"reading_calls": 0, "reading_outcome": None, "reading_input_tokens": 0, "reading_output_tokens": 0,
            "reading_cache_read_tokens": 0}


def wants_reading(spec: QuerySpecV2 | None) -> bool:
    return spec is not None and spec.presentation.reading == "short"


def add_reading(card: dict[str, Any], spec: QuerySpecV2, data: Any, lang: str, budget: dict[str, Any],
                reader: Reader) -> bool:
    """Write *card*'s reading into a ReadingSlot under its reading line. False when the card has nothing to read
    (no club or player): no call, and the budget is untouched. The card changes only on a reading that passed."""
    facts = build_pack(spec, card, data, lang)
    if not facts:
        return False
    if budget["reading_calls"] >= MAX_READING_CALLS:
        budget["reading_outcome"] = budget["reading_outcome"] or OVER_CAP
        return True
    budget["reading_calls"] += 1
    text, outcome, reply = write_reading(card, facts, lang, reader, data.bootstrap)
    budget["reading_outcome"] = outcome
    for key, value in (("reading_input_tokens", reply.input_tokens), ("reading_output_tokens", reply.output_tokens),
                       ("reading_cache_read_tokens", reply.cache_read_tokens)):
        budget[key] += value
    if text is not None:
        block = Block("ReadingSlot", {"text": text}, text)
        assert not block_errors(block), block_errors(block)
        at = next((i + 1 for i, b in enumerate(card["blocks"]) if b["id"] == "ReadingLine"), 0)
        card["blocks"] = card["blocks"][:at] + [block.to_dict()] + card["blocks"][at:]
    return True


def tokens_of(output: Mapping[str, Any]) -> tuple[int, int, int]:
    """(input, output, cache read) the turn's readings used, from a ``query`` output's audit."""
    budget = (output.get("query_audit") or {}).get("budget") or {}
    return tuple(int(budget.get(k) or 0) for k in (      # type: ignore[return-value]
        "reading_input_tokens", "reading_output_tokens", "reading_cache_read_tokens"))
