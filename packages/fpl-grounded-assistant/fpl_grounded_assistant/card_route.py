"""The parts of POST /card: the request, the rate limit and the audit line.

A card without a chat turn: no model, no chat session, no quota turn (``check_quota`` and ``record_turn`` are
never called: recording counts a message even at zero tokens). Every call writes one audit line with enums
only, and is rate-limited per user.
"""
from __future__ import annotations

import logging
import threading
import time
from collections import deque
from dataclasses import replace
from typing import Any, Callable, Literal

from pydantic import BaseModel, ConfigDict, Field, StrictInt, model_validator

from fpl_grounded_assistant import query_contract, query_tool
from fpl_grounded_assistant.audit import make_audit_entry, write_audit_entry
from fpl_grounded_assistant.locale_types import DEFAULT_LOCALE, Locale
from fpl_grounded_assistant.query_spec import QuerySpecError, parse_spec
from fpl_grounded_assistant.query_taps import apply_tap, changed_parts
from fpl_grounded_assistant.team_card import build_team_card, data_stamp

_LOG = logging.getLogger(__name__)

CARD_VERSION = 1
RATE_LIMIT_CALLS = 60
RATE_LIMIT_WINDOW_S = 60.0
_MAX_TRACKED_USERS = 10_000


class QueryTap(BaseModel):
    """One tapped option of a reading pill. ``value`` is checked by the strict spec parse."""

    model_config = ConfigDict(extra="forbid")

    part: Literal["window", "ownership", "price", "position", "minutes", "zone"]
    value: Any


class ComposeTap(BaseModel):
    """A pill on a composed card: a spec path (``query_taps_v2.PILL_PATHS``) and its new value (None clears)."""

    model_config = ConfigDict(extra="forbid")

    path: str = Field(max_length=80)
    value: Any = None


class CardRequest(BaseModel):
    """``team``: ``team_id``. ``query``: the card's ``spec`` with the ``tap`` to apply to it; without a tap the
    spec is run as sent (a clarify chip)."""

    model_config = ConfigDict(extra="forbid")

    v: Literal[1] = 1
    kind: Literal["team", "query", "compose"]
    team_id: StrictInt | None = Field(default=None, gt=0, lt=1000)
    spec: dict[str, Any] | None = None
    tap: QueryTap | ComposeTap | None = None
    locale: str | None = Field(default=None, max_length=8)

    @model_validator(mode="after")
    def _fields_of_the_kind(self) -> "CardRequest":
        if self.kind == "team" and (self.team_id is None or self.spec is not None or self.tap is not None):
            raise ValueError("a team card takes team_id only")
        if self.kind == "query" and (self.spec is None or self.team_id is not None
                                     or isinstance(self.tap, ComposeTap)):
            raise ValueError("a query card takes spec and an optional tap")
        if self.kind == "compose" and (self.spec is None or self.team_id is not None
                                       or isinstance(self.tap, QueryTap)):
            raise ValueError("a composed card takes a v2 spec and an optional path tap")
        return self


class WindowLimit:
    """At most ``calls`` per ``window_s`` per key (a hashed user id). Thread-safe and bounded."""

    def __init__(self, calls: int, window_s: float, clock: Callable[[], float] = time.monotonic):
        self._calls, self._window, self._clock = calls, window_s, clock
        self._seen: dict[str, deque[float]] = {}
        self._lock = threading.Lock()

    def allow(self, key: str) -> bool:
        now = self._clock()
        with self._lock:
            if key not in self._seen and len(self._seen) >= _MAX_TRACKED_USERS:
                self._seen = {k: q for k, q in self._seen.items() if q and now - q[-1] < self._window}
            queue = self._seen.setdefault(key, deque())
            while queue and now - queue[0] >= self._window:
                queue.popleft()
            if len(queue) >= self._calls:
                return False
            queue.append(now)
            return True


def audit_card(*, user_id: str, tier: str, kind: str, outcome: str, latency_ms: int, locale: str,
               corrected_part: str | None = None, fallback_level: int | None = None) -> None:
    """One line per call. No question, no text, no names. A composed card adds its ``fallback_level``."""
    entry = make_audit_entry(user_id=user_id, tier=tier, question="", branch="card", outcome=outcome,
                             intent=None, tokens={}, provider=None, model=None, locale=locale,
                             card_kind=kind, latency_ms=latency_ms, corrected_part=corrected_part,
                             fallback_level=fallback_level)
    try:
        write_audit_entry(entry)
    except Exception as exc:  # noqa: BLE001
        _LOG.exception("audit write failed: %s", exc)


def tap_enum(tap: "QueryTap | ComposeTap | None") -> str | None:
    """What the audit may name of a tap: the v1 part, or a v2 pill path from the closed list (never free text)."""
    from fpl_grounded_assistant.query_taps_v2 import PILL_PATHS  # noqa: PLC0415

    if tap is None:
        return None
    if isinstance(tap, QueryTap):
        return tap.part
    return tap.path if tap.path in PILL_PATHS else "unknown_path"


def card_locale(value: str | None) -> Locale:
    v = (value or "").strip().lower()
    return v if v in ("es", "en") else DEFAULT_LOCALE  # type: ignore[return-value]


def build_card(req: CardRequest, bootstrap: dict[str, Any], locale: Locale) -> dict[str, Any] | None:
    """The response body, or ``None`` when the subject does not exist."""
    if req.kind == "query":
        return query_card_body(req.spec, req.tap, bootstrap, locale)
    if req.kind == "compose":
        return compose_card_body(req.spec, req.tap, bootstrap, locale)
    return card_body(req.team_id, bootstrap, locale)


def query_card_body(raw: dict[str, Any], tap: QueryTap | None, bootstrap: dict[str, Any],
                    locale: Locale) -> dict[str, Any]:
    """The query card for *raw* with *tap* applied: ``parse_spec`` -> ``apply_tap`` -> ``run_spec``. No brakes:
    there is no question text to check, so the strict parse is the gate. :class:`QuerySpecError` on a spec or
    tap it refuses."""
    previous = parse_spec(raw)
    spec = previous if tap is None else apply_tap(previous, tap.part, tap.value)
    try:
        block = query_tool.run_spec(spec, bootstrap, locale)["query"]
    except QuerySpecError:
        raise
    except ValueError as error:                       # a since_date without its year: no card ever sends one
        raise QuerySpecError("bad_value", "spec") from error
    block["changed_parts"] = list(changed_parts(previous, spec))
    projected = query_contract.project(block)
    return {"v": CARD_VERSION, "kind": "query", "card": block, "final_text": query_contract.final_text(block),
            "outcome": projected["outcome"], "supported": projected["supported"],
            "review_passed": projected["review_passed"], "data_stamp": None}


def compose_card_body(raw: dict[str, Any], tap: "ComposeTap | None", bootstrap: dict[str, Any], locale: Locale,
                      data: Any = None) -> dict[str, Any] | None:
    """A composed card (composable answers, PR 4): ``parse_spec_v2`` -> ``apply_tap_v2`` -> ``compose``. ``None``
    (a 404) while ``FPL_COMPOSER`` is off. :class:`QuerySpecError` on a spec or tap the strict parse refuses."""
    from fpl_grounded_assistant.composer import compose, server_data  # noqa: PLC0415
    from fpl_grounded_assistant.query_spec_v2 import composer_enabled, parse_spec_v2  # noqa: PLC0415
    from fpl_grounded_assistant.query_taps_v2 import apply_tap_v2  # noqa: PLC0415

    if not composer_enabled():
        return None
    spec = parse_spec_v2(raw)
    if tap is not None:
        spec = apply_tap_v2(spec, tap.path, tap.value)
        # A pill edit refreshes the card: the old reading belonged to the old numbers. This route never calls a
        # model, so the card that comes back asks for none.
        spec = replace(spec, presentation=replace(spec.presentation, reading="none"))
    card = compose(spec, data if data is not None else server_data(bootstrap, locale), locale)
    return {"v": CARD_VERSION, "kind": "compose", "card": card, "final_text": card["reading"]["text"],
            "data_stamp": None}


def card_body(team_id: int, bootstrap: dict[str, Any], locale: Locale) -> dict[str, Any] | None:
    """One team card as served: by ``POST /card`` and inside a chat answer to a bare club name."""
    card = build_team_card(team_id, bootstrap, locale)
    if card is None:
        return None
    return {"v": CARD_VERSION, "kind": "team", "card": card, "data_stamp": data_stamp(card)}
