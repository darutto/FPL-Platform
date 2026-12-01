"""Jev pre-route for the query door v2 (composable answers, PR 6): does the message ask for one analysis or
several?

One Choice question, ``single`` or ``split``, with three cues: length, number of topics, number of clubs. Asked
only when a cue is present; a short one-topic message is ``single`` with no call. A ``split`` verdict does not add
a model call: the door still reads the whole message in one call, with a note that it holds several requests.

Failure is a decision, never an exception: no key, a timeout, an HTTP error or a body that cannot be read all give
``single``. As ``router.route``, the request carries the question text and nothing else.
"""
from __future__ import annotations

import os
import time
from dataclasses import dataclass
from typing import Any

import requests

from .router import API_KEY_ENV, JEV_MODEL, JEV_URL, PostFn, _ms, read_timeout_s

SINGLE, SPLIT = "single", "split"

QUESTION: dict[str, Any] = {
    "type": "choice",
    "instructions": ("Does this Fantasy Premier League message ask for one analysis or for several separate ones? "
                     "Judge by three cues: how long it is, how many different topics it asks about, and how many "
                     "clubs it asks about."),
    "criteria": {
        SINGLE: ("One analysis, even if long or with many filters: one ranking, one comparison, one map. Background "
                 "about the user's own squad is not a request. Two clubs that play each other are one analysis."),
        SPLIT: "Two or more separate analyses, each needing its own card.",
    },
}


@dataclass(frozen=True)
class PrerouteDecision:
    decision: str                       # single | split
    reason: str                         # jev, or why Jev did not decide
    confidence: float | None = None
    latency_ms: float | None = None
    input_tokens: int | None = None
    called: bool = False

    def audit(self) -> dict[str, Any]:
        """Enums and counts only."""
        return {"decision": self.decision, "reason": self.reason, "called": self.called,
                "confidence": self.confidence, "latency_ms": self.latency_ms, "input_tokens": self.input_tokens}


def build_request(question: str) -> dict[str, Any]:
    return {"model": JEV_MODEL, "state": question, "questions": {"parts": QUESTION}}


def decide(answers: Any) -> tuple[str, str, float | None]:
    """(decision, reason, confidence) from Jev's answers. Pure: no I/O. Anything unexpected is ``single``."""
    answer = answers.get("parts") if isinstance(answers, dict) else None
    choice = answer.get("choice") if isinstance(answer, dict) else None
    if choice not in (SINGLE, SPLIT):
        return SINGLE, "malformed_answer", None
    return choice, "jev", answer.get("confidence")


def preroute(question: str, *, post: PostFn | None = None) -> PrerouteDecision:
    """Ask Jev once. Never raises (``Exception``); never retries."""
    api_key = os.environ.get(API_KEY_ENV)
    if not api_key:
        return PrerouteDecision(SINGLE, "no_api_key")
    send = post if post is not None else requests.post
    t0 = time.perf_counter()

    def fallback(reason: str) -> PrerouteDecision:
        return PrerouteDecision(SINGLE, reason, latency_ms=_ms(t0), called=True)

    try:
        resp = send(JEV_URL, headers={"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"},
                    json=build_request(question), timeout=read_timeout_s())
    except requests.Timeout:
        return fallback("timeout")
    except Exception:  # noqa: BLE001 -- any transport failure is one call
        return fallback("transport_error")
    status = getattr(resp, "status_code", None)
    if status != 200:
        return fallback(f"http_{status}")
    try:
        body = resp.json()
        decision, reason, confidence = decide(body["answers"])
        tokens = (body.get("usage") or {}).get("input_tokens")
    except Exception:  # noqa: BLE001
        return fallback("malformed_response")
    return PrerouteDecision(decision, reason, confidence, _ms(t0), tokens, True)
