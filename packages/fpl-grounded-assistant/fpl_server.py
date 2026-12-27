"""
fpl_server -- minimal HTTP entrypoint for the FPL grounded assistant.

Phase 4i: session hygiene and lifecycle hardening.
Phase 4l: classifier_client threaded through all endpoints.

Exposes one endpoint over HTTP that wraps ``respond()`` and returns a
``FinalResponse``-compatible JSON payload.  Bootstrap is assembled once
at startup via ``assemble_captain_context()``.

Endpoint
--------
POST /ask
    Request:  {"question": "...", "debug": false}
    Response: FinalResponse-compatible JSON (see AskResponse schema)

GET  /health
    Returns:  {"status": "ok"}

Start the server
----------------
    cd packages/fpl-grounded-assistant
    python -m uvicorn fpl_server:app --reload

or for a quick smoke test::

    python fpl_server.py   (binds 127.0.0.1:8000)

HTTP status codes
-----------------
200   Question was processed.  Inspect ``supported`` and ``outcome`` in the
      response body for intent classification -- the HTTP status code does
      NOT vary by intent result.  This means ambiguous / not_found /
      missing_arguments outcomes all return 200 with ``supported=True``,
      and unsupported_intent returns 200 with ``supported=False``.
422   Malformed request (missing / invalid ``question`` field).
503   Bootstrap not yet initialised (should not occur in normal operation).
"""
from __future__ import annotations

import hmac
import json
import logging
import os
import sys
import threading
import time
import uuid
from contextlib import asynccontextmanager
from dataclasses import asdict as _dc_asdict, dataclass
from typing import Any, Literal

# ---------------------------------------------------------------------------
# sys.path setup  (same pattern as fpl_repl.py / run_validation.py)
# ---------------------------------------------------------------------------

_HERE = os.path.dirname(os.path.abspath(__file__))
_PKGS = os.path.dirname(_HERE)
_SIB  = lambda name: os.path.join(_PKGS, name)
for _pkg in [
    _HERE,
    _SIB("fpl-api-client"),
    _SIB("fpl-data-core"),
    _SIB("fpl-player-registry"),
    _SIB("fpl-query-tools"),
    _SIB("fpl-tool-contract"),
    _SIB("fpl-tool-runner"),
    _SIB("fpl-captain-engine"),
    _SIB("fpl-pipeline"),
    _SIB("fpl-historical"),  # H4d: explicit; owned_store_fallback shim also inserts this — defensive symmetry
    _SIB("fpl-tactical"),    # T-zonal: tactical store sync + shared constants (zonal_weakness shim also inserts this)
    _SIB("football-intelligence"),  # FI-4b: provider-neutral local capability discovery
    _SIB("football-data-contract"),  # FI-7a: evidence contract -- missing here since PR #45
                                      # (2026-07-26) caused every Railway deploy since to crash
                                      # at import time (final_response.py imports it at module
                                      # level) before uvicorn could bind. The Dockerfile already
                                      # COPYs the package into the image; this is the only piece
                                      # that was missing.
]:
    if _pkg not in sys.path:
        sys.path.insert(0, _pkg)

from fastapi import FastAPI, HTTPException, Query, Request
from pydantic import BaseModel, ConfigDict, Field, StrictBool, StrictInt, field_validator, model_validator

from fpl_grounded_assistant import respond
from fpl_grounded_assistant import eo_poll, eo_warm
from fpl_grounded_assistant import card_route
from fpl_grounded_assistant.competition_calendar import competitions_response, materialize_manual_layer
from fpl_grounded_assistant.locale_types import Locale, DEFAULT_LOCALE
from fpl_grounded_assistant.question_lang import detect_question_lang, locale_mismatch
from fpl_grounded_assistant.player_form import _element_summary_guard  # Phase 2.6d.3 — guard stats
from fpl_pipeline import assemble_captain_context
try:
    from football_intelligence.distribution import startup_sync as _football_startup_status
except ImportError:  # fail-soft for partial/source-only deployments
    _football_startup_status = None
try:
    # B4: read-only sync of the licensed matchday family; off unless FPL_FOOTBALL_LICENSED_SYNC_ENABLED is truthy.
    from football_intelligence.distribution.licensed_runtime import LicensedResync as _LicensedResync
    from football_intelligence.distribution.licensed_runtime import licensed_startup_sync as _football_licensed_sync
except ImportError:
    _football_licensed_sync = None
    _LicensedResync = None
_licensed_resync: Any = None

# Phase P3.1: quota meter + audit log
from fpl_grounded_assistant.quota import (  # noqa: E402
    QuotaCheck,
    TIERS,
    WEB_SEARCH_TIERS,
    check_quota,
    record_turn as _record_turn,
    get_quota_status,
    reset_quota,
)
from fpl_grounded_assistant.audit import (  # noqa: E402
    AuditEntry,
    write_audit_entry,
    make_audit_entry,
    estimate_usd_cost,
    hash_user_id,
    tool_calls_from_ask_v2,
)
from fpl_grounded_assistant.dispatcher import OUTCOME_QUOTA_EXCEEDED  # noqa: E402
from fpl_grounded_assistant.orch_config import is_orch_enabled  # noqa: E402

_LOG = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# Module-level bootstrap state
#
# The ``if _bootstrap is None`` guard in the lifespan means tests can
# pre-set this via ``_init_bootstrap()`` before creating a TestClient,
# bypassing the live network call entirely.
# ---------------------------------------------------------------------------

_bootstrap: dict[str, Any] | None = None
#: Wall-clock time (epoch seconds) the current ``_bootstrap`` was installed.
_bootstrap_loaded_at: float | None = None
_football_distribution_status: Any = None


def _init_bootstrap(bs: dict[str, Any]) -> None:
    """Set the cached bootstrap.  Called by the lifespan at startup.

    Tests call this directly with ``STANDARD_BOOTSTRAP`` to skip the
    live ``assemble_captain_context()`` fetch.
    """
    global _bootstrap, _bootstrap_loaded_at
    _bootstrap = bs
    _bootstrap_loaded_at = time.time()


# ---------------------------------------------------------------------------
# Module-level classifier client state  (Phase 4l)
#
# Parallel to _bootstrap: tests inject a stub via _init_classifier_client().
# At container startup, _try_init_classifier_from_env() attempts to build
# a real client from ANTHROPIC_API_KEY.  Falls back to None (deterministic
# routing) when the key is absent, the anthropic package is not installed,
# or client construction raises.
# ---------------------------------------------------------------------------

_classifier_client: Any | None = None


def _init_classifier_client(client: Any | None) -> None:
    """Set the classifier client.  Called by the lifespan and by tests.

    Pass ``None`` to reset to deterministic-routing-only mode.
    The lifespan calls ``_try_init_classifier_from_env()`` which calls this
    when ``ANTHROPIC_API_KEY`` is set and the ``anthropic`` package is
    available.  Tests call this directly to inject a stub.
    """
    global _classifier_client
    _classifier_client = client


def _try_init_classifier_from_env() -> None:
    """Attempt to build a classifier client from environment variables.

    Respects ``DEFAULT_PROVIDER`` (default: ``"openai"``, Leo 2026-09-29).
    Tries the active provider first; falls back silently when the key or
    package is absent.

    Deterministic routing remains the safe default when no client is built.
    """
    from fpl_grounded_assistant.intent_classifier import (  # noqa: PLC0415
        GeminiClassifierAdapter,
        OpenAIClassifierAdapter,
    )

    provider = os.environ.get("DEFAULT_PROVIDER", "openai").lower()

    if provider == "openai":
        try:
            import openai as _oai  # type: ignore[import-untyped]  # noqa: PLC0415
            key = os.environ.get("OPENAI_API_KEY")
            if key:
                _init_classifier_client(OpenAIClassifierAdapter(_oai.OpenAI(api_key=key)))
        except Exception:  # noqa: BLE001
            pass

    elif provider == "gemini":
        try:
            import warnings as _w  # noqa: PLC0415
            with _w.catch_warnings():
                _w.simplefilter("ignore")
                import google.generativeai as _genai  # type: ignore[import-untyped]  # noqa: PLC0415
            key = os.environ.get("GOOGLE_API_KEY")
            if key:
                _init_classifier_client(GeminiClassifierAdapter(_genai, key))
        except Exception:  # noqa: BLE001
            pass

    elif provider == "anthropic":
        try:
            import anthropic as _ant  # type: ignore[import-untyped]  # noqa: PLC0415
            key = os.environ.get("ANTHROPIC_API_KEY")
            if key:
                _init_classifier_client(_ant.Anthropic(api_key=key))
        except Exception:  # noqa: BLE001
            pass


# ---------------------------------------------------------------------------
# _SessionEntry dataclass
# ---------------------------------------------------------------------------

@dataclass
class _SessionEntry:
    """In-memory record for a single conversation session.

    Attributes
    ----------
    session:
        The ``ConversationSession`` instance that holds conversation state.
    created_at:
        ``time.time()`` at the moment this session was created.
    last_used_at:
        ``time.time()`` updated after every successful turn.  Drives TTL eviction.
    """

    session: Any       # ConversationSession — lazy-imported to avoid circular dep
    created_at: float
    last_used_at: float


# ---------------------------------------------------------------------------
# Session configuration
# ---------------------------------------------------------------------------

_SESSION_TTL_SECONDS: int = 1800   # idle timeout; 0 = no expiration
_SESSION_MAX_COUNT:   int = 100    # cap to prevent unbounded growth


# ---------------------------------------------------------------------------
# In-memory session registry
# ---------------------------------------------------------------------------

_sessions: dict[str, _SessionEntry] = {}


def _clear_sessions() -> None:
    """Clear all sessions.  Used by tests to reset state between suites."""
    _sessions.clear()


def _prune_expired_sessions() -> int:
    """Remove sessions idle longer than ``_SESSION_TTL_SECONDS``.

    Called lazily on ``POST /session`` before creating a new entry.
    A TTL of 0 disables expiration entirely.

    Returns
    -------
    int
        Number of sessions removed.
    """
    if _SESSION_TTL_SECONDS <= 0:
        return 0
    now = time.time()
    expired_ids = [
        sid for sid, entry in list(_sessions.items())
        if now - entry.last_used_at > _SESSION_TTL_SECONDS
    ]
    for sid in expired_ids:
        del _sessions[sid]
    return len(expired_ids)


# ---------------------------------------------------------------------------
# Request / response schemas
# ---------------------------------------------------------------------------

class AskRequest(BaseModel):
    """Incoming question payload."""

    question: str
    selected_player_id: StrictInt | None = None
    debug: bool = False
    candidates_list: list[dict[str, Any]] | None = None  # Phase 5p
    squad_context: dict[str, Any] | None = None          # Phase 8e1: optional per-turn squad state
    intent_hint: str | None = None                       # V2: optional slash-command routing bias
    #: i39: the connected user's FPL team (entry) id, when a team is linked.
    #: ``None`` for every anonymous turn. Threaded to ask_v2() -> the
    #: get_my_squad tool only — squad_context above is unrelated and unchanged.
    team_id: StrictInt | None = None
    #: The user's chosen main mini-league (get_league_eo). ``None`` when none is stored; the UI
    #: keeps it next to the team id. Threaded to ask_v2() like team_id.
    main_league_id: StrictInt | None = None
    #: Explicit per-request opt-in for the premium web-search tool (globe
    #: toggle). Only takes effect when the caller's tier is in
    #: WEB_SEARCH_TIERS — see the gate in POST /ask. Parity with WC's
    #: AskRequest.web_search_requested.
    web_search_requested: bool = False
    #: i18n S0: the UI's selected language, ``"es"`` or ``"en"``. Optional and
    #: tolerant -- anything else (or absent) reads as the default locale in
    #: ``resolve_locale``. Not identity and not a trust boundary: the UI decides
    #: who may select ``en`` (rollout flag); the backend honours what it is told.
    locale: str | None = None
    #: The ``plan_state`` the previous ``plan_to_sign`` answer returned, sent back
    #: by the UI on the next turn so "who else can I sell?" keeps its target.
    #: Client input: validated field by field in ``plan_followup.sanitize_plan_state``.
    plan_state: dict[str, Any] | None = None

    #: Door v2: the ``spec`` of the card on screen, sent back so a typed follow-up edits that card. Client input:
    #: parsed strictly by ``parse_spec_v2`` before anything reads it.
    query_context: dict[str, Any] | None = None


class AskResponse(BaseModel):
    """FinalResponse-compatible JSON response.

    Field names and semantics mirror ``FinalResponse`` exactly.
    ``debug`` is only populated when ``AskRequest.debug=True``.
    ``comparison`` is populated for compare_players OK turns (Phase 5g).
    ``captain`` is populated for captain_score OK turns (Phase 5n).
    ``sub_responses`` is populated for multi_intent turns (Phase 6c/6d).
    Each sub-response dict includes structured metadata (captain, comparison,
    captain_ranking, transfer) when the sub-intent produces it (Phase 6d/7a).
    ``transfer`` is populated for transfer_advice OK turns (Phase 7a).
    ``chip`` is populated for chip_advice OK turns (Phase 7b).
    ``fixture_run`` is populated for player_fixture_run OK turns (Phase 7h).
    ``differential`` is populated for differential_picks OK turns (Phase 7g).
    ``evidence`` is optional provider-neutral structured evidence (FI-7a).
    """

    final_text: str
    outcome: str
    supported: bool
    intent: str
    review_passed: bool
    llm_used: bool
    debug: dict[str, Any] | None = None
    comparison: dict[str, Any] | None = None              # Phase 5g
    captain: dict[str, Any] | None = None                 # Phase 5n
    captain_ranking: list[dict[str, Any]] | None = None   # Phase 5p
    pool_source: str | None = None
    pool_size: int | None = None
    synthesis_turn: bool | None = None
    presentation: dict[str, Any] | None = None
    squad_source: str | None = None
    squad_excluded: list[dict[str, Any]] | None = None
    sub_responses: list[dict[str, Any]] | None = None     # Phase 6c
    transfer: dict[str, Any] | None = None                # Phase 7a
    chip: dict[str, Any] | None = None                    # Phase 7b
    fixture_run: dict[str, Any] | None = None             # Phase 7h
    differential: dict[str, Any] | None = None            # Phase 7g
    #: plan_to_sign: what a "who else can I sell?" follow-up needs; the UI sends it back next turn.
    plan_state: dict[str, Any] | None = None
    #: A ``computing`` EO answer (get_league_eo / get_near_rank_eo): {tool, league_id?, eta_s, poll_s, max_s}.
    #: The UI polls POST /eo/poll for it, with no model. ``None`` on every other turn.
    pending: dict[str, Any] | None = None
    orch_outcome: str | None = None                        # Orch-4c: audit
    degraded: bool = False                                 # Phase 2.6b: provider failed silently
    player_form: dict[str, Any] | None = None              # Phase 2.6d
    injury_list: dict[str, Any] | None = None              # Phase 2.6d
    price_changes: dict[str, Any] | None = None            # Phase 2.6d
    team_calendar: dict[str, Any] | None = None            # Phase 2.6e
    team_schedule: dict[str, Any] | None = None            # Phase 2.6e.3
    position_fixture_run: dict[str, Any] | None = None    # Phase 2.6e.4
    transfer_suggestion:  dict[str, Any] | None = None    # Phase 2.6h
    zonal_opportunity:    dict[str, Any] | None = None    # T4b: defensive zones card
    fixture_outlook:      dict[str, Any] | None = None    # Track D / FI4: calendar ticker card (i102)
    player_snapshot:      dict[str, Any] | None = None    # single-player detail card
    player_zonal:         dict[str, Any] | None = None    # focused zonal card (same zonal block)
    # Both keys are absent on every other turn (as ``query`` is). team_card: a bare club name's POST /card body.
    # team_chip: {team_id, name}, when a player of that name won.
    team_card: dict[str, Any] | None = Field(default=None, exclude_if=lambda value: value is None)
    team_chip: dict[str, Any] | None = Field(default=None, exclude_if=lambda value: value is None)
    shot_map: dict[str, Any] | None = Field(default=None, exclude_if=lambda value: value is None)
    # Track A: additive renderable card composed only from deterministic metadata
    # (never LLM text). Non-null for composer-backed plain-text intents on OK turns.
    generic_card:         dict[str, Any] | None = None
    # Tappable comparison or player-disambiguation suggestions. Player-pick
    # items additionally carry a stable FPL element id as ``player_id``.
    suggestions:          list[dict[str, Any]] | None = None
    # Phase A1 (post-graduation): full ResourceListResult dict for @resource turns; null for all other intents.
    resource_rows:        dict[str, Any] | None = None
    # A metric ranking's verdict: 0-3 {key, params, evidence} conclusions about the table; null when none fires.
    table_conclusions:    list[dict[str, Any]] | None = None
    # Phase 2.7d: routing audit fields
    route_source:          str | None   = None             # which routing stage decided
    classifier_confidence: float | None = None             # LLM classifier confidence when attempted
    route_conflict:        bool         = False            # True when deterministic and LLM disagree
    # Phase 2.7f: clarification policy layer
    clarification_asked:   bool         = False            # True when outcome==needs_clarification
    # Web search parity (premium, opt-in): non-null when the search_web tool
    # ran end-to-end. Shape: {topic, summary, results, timestamp}. Unverified
    # AI synthesis over live web sources — never implies "grounded" data.
    web_search:             dict[str, Any] | None = None
    # FI-7a: omit None to preserve the pre-FI-7a wire shape byte-for-byte.
    evidence: list[dict[str, Any]] | None = Field(
        default=None, exclude_if=lambda value: value is None
    )
    #: The query door's block (state, reading line, table or comparison, chips). The key is absent on every
    #: other turn, so a response with the door off is byte-for-byte what it was before the door.
    query: dict[str, Any] | None = Field(default=None, exclude_if=lambda value: value is None)


class CreateSessionRequest(BaseModel):
    """Optional seed for POST /session — carries the prior turn's already-
    resolved state so a follow-up session doesn't start with no memory of a
    turn that happened over the stateless /ask endpoint before it existed.

    Entirely optional and additive: omitting the body (or sending it as
    JSON ``null``) is identical to today's bodiless POST — an empty-state
    session, HTTP 200. This model is an external trust boundary (client
    input feeding directly into in-memory session state), so it validates
    rather than just structurally types its fields.
    """

    model_config = ConfigDict(extra="forbid")  # unknown/misspelled seed fields -> 422

    last_comparison: tuple[str, str] | None = None
    last_transfer: tuple[str, str] | None = None
    last_fixture_run_player: str | None = None
    last_differential: StrictBool = False  # reject string/int coercion (e.g. "true", 1)
    last_player_query: str | None = None

    @field_validator("last_comparison", "last_transfer")
    @classmethod
    def _validate_pair(cls, v: tuple[str, str] | None) -> tuple[str, str] | None:
        if v is None:
            return v
        a, b = v
        a, b = a.strip(), b.strip()
        if not a or not b or len(a) > 100 or len(b) > 100:
            raise ValueError("player names must be non-empty and reasonably sized")
        return (a, b)

    @field_validator("last_fixture_run_player", "last_player_query")
    @classmethod
    def _validate_name(cls, v: str | None) -> str | None:
        if v is None:
            return v
        v = v.strip()
        if not v or len(v) > 100:
            raise ValueError("player name must be non-empty and reasonably sized")
        return v

    @model_validator(mode="after")
    def _single_anchor(self) -> "CreateSessionRequest":
        # A legitimate seed carries exactly one "anchor" (the prior turn's
        # single successful intent). last_differential/last_player_query are
        # lightweight enough not to count as competing anchors, but two
        # specialized multi-field anchors together would contradict the
        # "most recent successful intent" invariant ConversationState relies
        # on — whichever the frontend sends should be the only prior turn.
        anchors = [self.last_comparison, self.last_transfer]
        if sum(a is not None for a in anchors) > 1:
            raise ValueError("at most one of last_comparison/last_transfer may be set")
        return self


class CreateSessionResponse(BaseModel):
    """Response from POST /session."""

    session_id: str
    created_at: float
    expires_after_seconds: int


class SessionAskResponse(BaseModel):
    """Response from POST /session/{session_id}/ask.

    Extends AskResponse shape with session_id and optional rewritten_question.
    rewritten_question is only populated when debug=True and the resolver
    actually rewrote the question.
    comparison is populated for compare_players OK turns (Phase 5g).
    captain is populated for captain_score OK turns (Phase 5n).
    sub_responses is populated for multi_intent turns (Phase 6c).
    transfer is populated for transfer_advice OK turns (Phase 7a).
    chip is populated for chip_advice OK turns (Phase 7b).
    fixture_run is populated for player_fixture_run OK turns (Phase 7h).
    differential is populated for differential_picks OK turns (Phase 7g).
    evidence is optional provider-neutral structured evidence (FI-7a).
    """

    session_id: str
    final_text: str
    outcome: str
    supported: bool
    intent: str
    review_passed: bool
    llm_used: bool
    rewritten_question: str | None = None
    debug: dict[str, Any] | None = None
    comparison: dict[str, Any] | None = None              # Phase 5g
    captain: dict[str, Any] | None = None                 # Phase 5n
    captain_ranking: list[dict[str, Any]] | None = None   # Phase 5p
    pool_source: str | None = None
    pool_size: int | None = None
    synthesis_turn: bool | None = None
    presentation: dict[str, Any] | None = None
    squad_source: str | None = None
    squad_excluded: list[dict[str, Any]] | None = None
    sub_responses: list[dict[str, Any]] | None = None     # Phase 6c
    transfer: dict[str, Any] | None = None                # Phase 7a
    chip: dict[str, Any] | None = None                    # Phase 7b
    fixture_run: dict[str, Any] | None = None             # Phase 7h
    differential: dict[str, Any] | None = None            # Phase 7g
    orch_outcome: str | None = None                        # Orch-4c: audit
    degraded: bool = False                                 # Phase 2.6b: provider failed silently
    player_form: dict[str, Any] | None = None              # Phase 2.6d
    injury_list: dict[str, Any] | None = None              # Phase 2.6d
    price_changes: dict[str, Any] | None = None            # Phase 2.6d
    team_calendar: dict[str, Any] | None = None            # Phase 2.6e
    team_schedule: dict[str, Any] | None = None            # Phase 2.6e.3
    position_fixture_run: dict[str, Any] | None = None    # Phase 2.6e.4
    transfer_suggestion:  dict[str, Any] | None = None    # Phase 2.6h
    zonal_opportunity:    dict[str, Any] | None = None    # T4b: defensive zones card
    fixture_outlook:      dict[str, Any] | None = None    # Track D / FI4: calendar ticker card (i102)
    player_snapshot:      dict[str, Any] | None = None    # single-player detail card
    player_zonal:         dict[str, Any] | None = None    # focused zonal card (same zonal block)
    # Both keys are absent on every other turn (as ``query`` is). team_card: a bare club name's POST /card body.
    # team_chip: {team_id, name}, when a player of that name won.
    team_card: dict[str, Any] | None = Field(default=None, exclude_if=lambda value: value is None)
    team_chip: dict[str, Any] | None = Field(default=None, exclude_if=lambda value: value is None)
    shot_map: dict[str, Any] | None = Field(default=None, exclude_if=lambda value: value is None)
    # Track A: additive renderable card composed only from deterministic metadata.
    generic_card:         dict[str, Any] | None = None
    # Guided Comparison flow: tappable player-name suggestions (compare clarification only).
    suggestions:          list[dict[str, Any]] | None = None
    # Phase A1 (post-graduation): full ResourceListResult dict for @resource turns; null for all other intents.
    resource_rows:        dict[str, Any] | None = None
    # A metric ranking's verdict: 0-3 {key, params, evidence} conclusions about the table; null when none fires.
    table_conclusions:    list[dict[str, Any]] | None = None
    web_search:           dict[str, Any] | None = None   # sources of a turn where search_web ran (same as /ask)
    # Phase 2.7d: routing audit fields
    route_source:          str | None   = None             # which routing stage decided
    classifier_confidence: float | None = None             # LLM classifier confidence when attempted
    route_conflict:        bool         = False            # True when deterministic and LLM disagree
    # Phase 2.7f: clarification policy layer
    clarification_asked:   bool         = False            # True when outcome==needs_clarification
    # FI-7a: omit None to preserve the pre-FI-7a wire shape byte-for-byte.
    evidence: list[dict[str, Any]] | None = Field(
        default=None, exclude_if=lambda value: value is None
    )
    #: Same field and rule as AskResponse.query.
    query: dict[str, Any] | None = Field(default=None, exclude_if=lambda value: value is None)


class ClearSessionResponse(BaseModel):
    """Response from DELETE /session/{session_id}."""

    status: str    # always "cleared"
    session_id: str


class SessionInfoResponse(BaseModel):
    """Response from GET /session/{session_id}.

    Phase 5l additions (all optional; None when no turns completed yet):
    last_intent           -- intent of the most recent turn
    last_player           -- last successfully resolved single-player query
    last_comparison       -- {"player_a": ..., "player_b": ...} from last comparison, or None
    last_resolver_source  -- resolver path from most recent turn (same vocab as ResolverDebug)
    Phase 7f additions:
    last_transfer         -- {"player_out": ..., "player_in": ...} from last transfer, or None
    Phase 8d-i additions:
    last_fixture_run_player -- player query from last fixture run turn, or None
    Phase 8d-ii additions:
    last_differential       -- True when last successful turn was differential picks
    """

    session_id: str
    created_at: float
    last_used_at: float
    turn_count: int
    last_intent: str | None = None                      # Phase 5l
    last_player: str | None = None                      # Phase 5l
    last_comparison: dict[str, Any] | None = None       # Phase 5l
    last_resolver_source: str | None = None             # Phase 5l
    last_transfer: dict[str, Any] | None = None         # Phase 7f
    last_fixture_run_player: str | None = None          # Phase 8d-i
    last_differential: bool = False                     # Phase 8d-ii


# ---------------------------------------------------------------------------
# Owned-store fallback imports (deferred-safe per CONTRACT §11.3)
# If Agent A's module is not yet present, the names resolve to None and the
# fallback is simply disabled — no import-time failure.
# ---------------------------------------------------------------------------
try:
    from fpl_grounded_assistant.owned_store_fallback import (  # noqa: E402
        load_bootstrap_from_owned_store,
        OwnedStoreUnavailable,
        OwnedStoreProvenance,
    )
except ImportError:  # fallback module unavailable — owned-store fallback disabled
    load_bootstrap_from_owned_store = None  # type: ignore[assignment]
    OwnedStoreUnavailable = None            # type: ignore[assignment,misc]
    OwnedStoreProvenance = None             # type: ignore[assignment,misc]

# ---------------------------------------------------------------------------
# Owned-store sync imports (H5 — startup R2 sync, default-off, fail-soft).
# If the sync module is absent the names resolve to None and the startup sync
# is simply skipped — no import-time failure, live-primary behaviour unchanged.
# ---------------------------------------------------------------------------
try:
    from fpl_grounded_assistant.owned_store_sync import (  # noqa: E402
        sync_owned_store_from_r2,
        sync_owned_store_seasons,
        seasons_on_disk,
        sync_enabled,
        get_last_sync_result,
    )
except ImportError:  # sync module unavailable — startup R2 sync disabled
    sync_owned_store_from_r2 = None  # type: ignore[assignment]
    sync_owned_store_seasons = None  # type: ignore[assignment]
    seasons_on_disk = None           # type: ignore[assignment]
    sync_enabled = None              # type: ignore[assignment]
    get_last_sync_result = None      # type: ignore[assignment]

# ---------------------------------------------------------------------------
# Tactical-store sync imports (T-zonal go-live — startup R2 sync, default-off,
# fail-soft). Mirrors the owned-store block above: if fpl-tactical is absent
# the names resolve to None and the startup sync is simply skipped.
# ---------------------------------------------------------------------------
try:
    from fpl_tactical.publish import (  # noqa: E402
        sync_tactical_store_from_r2,
        tactical_sync_enabled,
        get_last_tactical_sync_result,
    )
except ImportError:  # tactical package unavailable — startup R2 sync disabled
    sync_tactical_store_from_r2 = None    # type: ignore[assignment]
    tactical_sync_enabled = None          # type: ignore[assignment]
    get_last_tactical_sync_result = None  # type: ignore[assignment]


# ---------------------------------------------------------------------------
# ---------------------------------------------------------------------------
# Bootstrap retry policy
# ---------------------------------------------------------------------------

#: Total attempts for the FPL bootstrap fetch at startup (1 initial + N retries).
_BOOTSTRAP_MAX_ATTEMPTS: int = 4

#: Seconds to wait between consecutive attempts.
#: Increasing delays give the FPL API time to recover from a transient outage.
_BOOTSTRAP_RETRY_DELAYS: tuple[float, ...] = (2.0, 5.0, 10.0)

#: Records the OwnedStoreProvenance from the most recent fallback-served bootstrap,
#: or None when the last successful fetch came from the live FPL API.
#: Read by /healthz; mutated only inside _fetch_bootstrap_with_retry().
_LAST_BOOTSTRAP_PROVENANCE: "OwnedStoreProvenance | None" = None


def _fetch_bootstrap_with_retry(
    _sleep_fn: Any = None,
) -> "dict[str, Any] | None":
    """Fetch the FPL bootstrap with bounded retries and structured logging.

    Makes up to ``_BOOTSTRAP_MAX_ATTEMPTS`` calls to
    ``assemble_captain_context()``.  Between attempts it sleeps for the
    corresponding delay in ``_BOOTSTRAP_RETRY_DELAYS``.

    After all live retries exhaust, attempts the owned-store fallback exactly
    once (CONTRACT §11.3).  On fallback success the module-level
    ``_LAST_BOOTSTRAP_PROVENANCE`` is set and a WARNING is emitted.  On
    ``OwnedStoreUnavailable`` the original live-fetch exception is re-raised
    (CONTRACT §11.3 resolution #2).  When a subsequent live fetch succeeds
    ``_LAST_BOOTSTRAP_PROVENANCE`` is cleared to None (CONTRACT §11.3.5).

    Parameters
    ----------
    _sleep_fn:
        Callable used for inter-retry sleep.  Defaults to ``time.sleep``.
        Inject a no-op (``lambda _: None``) in tests to avoid real waits.

    Returns
    -------
    dict[str, Any] | None
        The raw bootstrap dict (value of ``ctx["bootstrap"]``) on success,
        or ``None`` if every attempt raises.  Caller is responsible for
        calling ``_init_bootstrap()`` on a non-None return.
    """
    global _LAST_BOOTSTRAP_PROVENANCE

    # ------------------------------------------------------------------
    # H4d: operator-only force-fallback switch.  When
    # FPL_FORCE_FALLBACK_BOOTSTRAP is truthy (1/true/yes) we skip the live
    # retry loop entirely and go straight to the owned-store fallback.
    # Intended for smoke-testing the fallback path; never set in prod
    # except during a controlled drill.
    # ------------------------------------------------------------------
    _force_flag = os.environ.get("FPL_FORCE_FALLBACK_BOOTSTRAP", "").strip().lower()
    if _force_flag in {"1", "true", "yes"}:
        if load_bootstrap_from_owned_store is None:
            _LOG.error(
                "fpl_startup %s",
                json.dumps({
                    "event":   "bootstrap_forced_fallback_unavailable",
                    "env_var": "FPL_FORCE_FALLBACK_BOOTSTRAP",
                    "reason":  "load_bootstrap_from_owned_store is None (import failed)",
                }),
            )
            return None
        try:
            bs_fallback, provenance = load_bootstrap_from_owned_store()
            _LAST_BOOTSTRAP_PROVENANCE = provenance
            _LOG.warning(
                "fpl_startup %s",
                json.dumps({
                    "event":             "bootstrap_forced_fallback",
                    "env_var":           "FPL_FORCE_FALLBACK_BOOTSTRAP",
                    "merged_at":         provenance.merged_at,
                    "staleness_hours":   provenance.staleness_hours,
                    "incremental_count": provenance.incremental_count,
                }),
            )
            return bs_fallback
        except Exception as forced_exc:  # noqa: BLE001
            _LOG.error(
                "fpl_startup %s",
                json.dumps({
                    "event":   "bootstrap_forced_fallback_failed",
                    "env_var": "FPL_FORCE_FALLBACK_BOOTSTRAP",
                    "error":   type(forced_exc).__name__,
                    "message": str(forced_exc),
                }),
            )
            return None

    sleep = _sleep_fn if _sleep_fn is not None else time.sleep
    last_exc: Exception | None = None

    for attempt in range(1, _BOOTSTRAP_MAX_ATTEMPTS + 1):
        try:
            ctx = assemble_captain_context()
            _LOG.info(
                "fpl_startup %s",
                json.dumps({
                    "event":   "bootstrap_success",
                    "attempt": attempt,
                }),
            )
            # Live fetch succeeded — clear any stale fallback provenance
            # (CONTRACT §11.3.5: slot must not lie about staleness).
            _LAST_BOOTSTRAP_PROVENANCE = None
            return ctx["bootstrap"]
        except Exception as exc:  # noqa: BLE001
            last_exc = exc
            _LOG.warning(
                "fpl_startup %s",
                json.dumps({
                    "event":        "bootstrap_attempt_failed",
                    "attempt":      attempt,
                    "max_attempts": _BOOTSTRAP_MAX_ATTEMPTS,
                    "error":        type(exc).__name__,
                }),
            )
            if attempt < _BOOTSTRAP_MAX_ATTEMPTS:
                sleep(_BOOTSTRAP_RETRY_DELAYS[attempt - 1])

    _LOG.error(
        "fpl_startup %s",
        json.dumps({
            "event":    "bootstrap_exhausted",
            "attempts": _BOOTSTRAP_MAX_ATTEMPTS,
            "error":    type(last_exc).__name__ if last_exc else "unknown",
        }),
    )

    # ------------------------------------------------------------------
    # Owned-store fallback (CONTRACT §11.3): attempted exactly once after
    # all live retries have exhausted.  Disabled when the module is absent.
    # ------------------------------------------------------------------
    if load_bootstrap_from_owned_store is not None:
        try:
            bs_fallback, provenance = load_bootstrap_from_owned_store()
            _LAST_BOOTSTRAP_PROVENANCE = provenance
            _LOG.warning(
                "fpl_startup %s",
                json.dumps({
                    "event":             "bootstrap_owned_store_fallback",
                    "season":            provenance.merged_at.split("T")[0] if provenance.merged_at else None,
                    "merged_at":         provenance.merged_at,
                    "staleness_hours":   provenance.staleness_hours,
                    "incremental_count": provenance.incremental_count,
                }),
            )
            return bs_fallback
        except Exception as fallback_exc:  # noqa: BLE001
            # Distinguish OwnedStoreUnavailable from unexpected errors;
            # either way we log at ERROR and re-raise the original live exc
            # (CONTRACT §11.3 resolution #2: live failure is the root cause).
            if OwnedStoreUnavailable is not None and isinstance(fallback_exc, OwnedStoreUnavailable):
                _LOG.error(
                    "fpl_startup %s",
                    json.dumps({
                        "event": "bootstrap_owned_store_unavailable",
                        "error": str(fallback_exc),
                    }),
                )
            else:
                _LOG.error(
                    "fpl_startup %s",
                    json.dumps({
                        "event": "bootstrap_owned_store_error",
                        "error": str(fallback_exc),
                    }),
                )
            # Re-raise the LIVE failure, not the fallback exception
            # (CONTRACT §11.3 resolution #2).
            if last_exc is not None:
                raise last_exc  # noqa: TRY301
            return None

    return None



# ---------------------------------------------------------------------------
# i150: periodic bootstrap refresh
#
# Until i150 the bootstrap was assembled once at startup, so current GW,
# prices, form, injury status/news, chips and team_fixtures.finished froze at
# the last deploy. A daemon thread now re-assembles it every
# FPL_BOOTSTRAP_REFRESH_SECONDS and swaps it in.
#
# Swap safety: the new dict is built and validated completely off to the side,
# then installed with ONE rebinding of the module global (atomic under the
# GIL). Request handlers read ``_bootstrap`` once into a local and never
# mutate the shared dict (they shallow-copy before adding ``_squad_context`` /
# ``_my_team_id``), so a response sees either the old or the new bootstrap,
# never a mix. A failed or invalid refresh keeps the previous one.
# ---------------------------------------------------------------------------

#: Default refresh period. Each refresh costs 2 + remaining-GWs FPL calls
#: (see assemble_captain_context), so 15 min is ~4 refreshes/hour.
_BOOTSTRAP_REFRESH_DEFAULT_S: float = 900.0
#: Floor: never hammer the FPL API, whatever the variable says.
_BOOTSTRAP_REFRESH_MIN_S: float = 60.0

_bootstrap_refresh_lock = threading.Lock()
_bootstrap_refresh_stop = threading.Event()
_bootstrap_refresh_thread: threading.Thread | None = None
#: Replaced wholesale (never mutated in place) so /healthz reads a consistent
#: snapshot.
_bootstrap_refresh_state: dict[str, Any] = {
    "refresh_count":   0,
    "failure_count":   0,
    "last_ok_at":      None,
    "last_error":      None,
    "last_error_at":   None,
}


def _bootstrap_refresh_interval() -> float:
    """Seconds between refreshes; 0 means disabled. Malformed -> default."""
    raw = os.environ.get("FPL_BOOTSTRAP_REFRESH_SECONDS", "").strip()
    if not raw:
        return _BOOTSTRAP_REFRESH_DEFAULT_S
    try:
        val = float(raw)
    except ValueError:
        return _BOOTSTRAP_REFRESH_DEFAULT_S
    if val <= 0:
        return 0.0
    return max(val, _BOOTSTRAP_REFRESH_MIN_S)


def _season_key(bs: dict[str, Any]) -> str | None:
    """Identify the season a bootstrap belongs to, or None if undeterminable.

    Signal: the GW1 ``deadline_time`` in ``events`` (e.g. 2026-08-14T17:30Z).
    FPL re-issues the whole events list for a new season with a new GW1
    deadline roughly a year later, while within a season it never changes.
    """
    events = bs.get("events")
    if not isinstance(events, list):
        return None
    try:
        first = min(
            (e for e in events if isinstance(e, dict) and e.get("deadline_time")),
            key=lambda e: int(e.get("id", 0)),
        )
    except ValueError:
        return None
    return str(first["deadline_time"])


def _validate_new_bootstrap(
    new: Any, current: dict[str, Any] | None,
) -> str | None:
    """Return a reason string if *new* must be rejected, else None.

    i134 lesson: one transient empty answer from FPL must never replace good
    data. Minimum bar: a dict with non-empty ``elements`` / ``teams`` /
    ``events`` lists, an assembled ``team_fixtures`` mapping, and a current
    gameweek that does not move backwards *within the same season*. A
    GW38 -> GW1 step is the season rollover and must be accepted, or the
    server would stay on last season until a redeploy; the season is told
    apart by ``_season_key`` (GW1 deadline). If either side's season cannot
    be determined the stricter rule applies (a regression is rejected).
    """
    if not isinstance(new, dict):
        return "not_a_dict"
    for key in ("elements", "teams", "events"):
        val = new.get(key)
        if not isinstance(val, list) or not val:
            return f"empty_{key}"
    if not isinstance(new.get("team_fixtures"), dict):
        return "missing_team_fixtures"
    if current is not None:
        from fpl_api_client import get_current_gameweek  # noqa: PLC0415
        try:
            old_gw = get_current_gameweek(current)
            new_gw = get_current_gameweek(new)
        except Exception:  # noqa: BLE001
            return "gw_unresolvable"
        if old_gw is not None and new_gw is not None and new_gw < old_gw:
            old_season, new_season = _season_key(current), _season_key(new)
            new_season_confirmed = (
                old_season is not None and new_season is not None
                and old_season != new_season
            )
            if not new_season_confirmed:
                return f"gw_regressed_{old_gw}_to_{new_gw}"
    return None


def _clear_bootstrap_derived_caches() -> None:
    """Drop caches that were derived from the previous bootstrap.

    ``get_fixtures_for_gw._fixture_cache`` has no TTL at all (it would keep
    serving the pre-swap ``finished`` flags for the life of the process); the
    other two are TTL-bounded (10 min / 1 h) but keyed by GW, so they would
    outlive a same-GW refresh. All are cheap to rebuild.
    """
    import importlib  # noqa: PLC0415
    for modname, fn in (
        ("get_fixtures_for_gw", "_clear_fixture_cache"),
        ("get_gameweek_context", "_clear_context_cache"),
        ("get_team_snapshot", "_clear_snapshot_cache"),
    ):
        try:
            mod = importlib.import_module(f"fpl_grounded_assistant.{modname}")
            getattr(mod, fn)()
        except Exception:  # noqa: BLE001
            _LOG.warning("fpl_bootstrap_refresh cache_clear_failed fn=%s", fn)


def _refresh_bootstrap_once(_fetch_fn: Any = None) -> bool:
    """Fetch, validate and atomically swap in a fresh bootstrap.

    Returns True when a new bootstrap was installed. Never raises: on any
    failure the previous bootstrap stays in place and the error is recorded
    for /healthz.
    """
    global _bootstrap, _bootstrap_loaded_at, _LAST_BOOTSTRAP_PROVENANCE
    global _bootstrap_refresh_state
    fetch = _fetch_fn if _fetch_fn is not None else (
        lambda: assemble_captain_context()["bootstrap"]
    )
    with _bootstrap_refresh_lock:  # one refresh at a time
        state = dict(_bootstrap_refresh_state)
        try:
            new = fetch()
            reason = _validate_new_bootstrap(new, _bootstrap)
            if reason is not None:
                raise ValueError(f"rejected:{reason}")
        except Exception as exc:  # noqa: BLE001
            state["failure_count"] += 1
            state["last_error"] = f"{type(exc).__name__}: {exc}"[:300]
            state["last_error_at"] = time.time()
            _bootstrap_refresh_state = state
            _LOG.warning(
                "fpl_bootstrap_refresh %s",
                json.dumps({"event": "refresh_failed_kept_previous",
                            "error": state["last_error"]}),
            )
            return False
        if _bootstrap is not None and _season_key(_bootstrap) != _season_key(new):
            _LOG.warning(
                "fpl_bootstrap_refresh %s",
                json.dumps({"event": "season_changed",
                            "from": _season_key(_bootstrap),
                            "to": _season_key(new)}),
            )
        # Single rebinding = the atomic swap.
        _bootstrap = new
        _bootstrap_loaded_at = time.time()
        # A live refresh supersedes any owned-store fallback provenance.
        _LAST_BOOTSTRAP_PROVENANCE = None
        state["refresh_count"] += 1
        state["last_ok_at"] = _bootstrap_loaded_at
        state["last_error"] = None
        _bootstrap_refresh_state = state
    _clear_bootstrap_derived_caches()
    _LOG.info("fpl_bootstrap_refresh %s", json.dumps({"event": "refreshed"}))
    return True


def _bootstrap_refresh_loop(interval: float) -> None:
    # Wait first: startup just loaded one, and tests that enter the lifespan
    # with an injected bootstrap must never trigger a network call.
    while not _bootstrap_refresh_stop.wait(interval):
        _refresh_bootstrap_once()


def _start_bootstrap_refresh() -> None:
    global _bootstrap_refresh_thread
    interval = _bootstrap_refresh_interval()
    if interval <= 0:
        _LOG.info("fpl_startup bootstrap_refresh disabled")
        return
    if _bootstrap_refresh_thread is not None and _bootstrap_refresh_thread.is_alive():
        return
    _bootstrap_refresh_stop.clear()
    t = threading.Thread(
        target=_bootstrap_refresh_loop, args=(interval,),
        name="fpl-bootstrap-refresh", daemon=True,
    )
    _bootstrap_refresh_thread = t
    t.start()


def _stop_bootstrap_refresh() -> None:
    global _bootstrap_refresh_thread
    _bootstrap_refresh_stop.set()
    t = _bootstrap_refresh_thread
    if t is not None:
        t.join(timeout=2.0)
    _bootstrap_refresh_thread = None


def _bootstrap_health() -> dict[str, Any]:
    """Freshness block for /healthz (additive)."""
    loaded = _bootstrap_loaded_at
    st = _bootstrap_refresh_state
    interval = _bootstrap_refresh_interval()
    return {
        "loaded":                _bootstrap is not None,
        "age_seconds":           round(time.time() - loaded, 1) if loaded else None,
        "refresh_interval_s":    interval if interval > 0 else None,
        "refresh_count":         st["refresh_count"],
        "failure_count":         st["failure_count"],
        "last_refresh_ok_at":    st["last_ok_at"],
        "last_error":            st["last_error"],
        "last_error_at":         st["last_error_at"],
    }


# ---------------------------------------------------------------------------
# Application + lifespan
# ---------------------------------------------------------------------------

@asynccontextmanager
async def lifespan(app: FastAPI):
    """Assemble live bootstrap and optional classifier client at startup.

    Bootstrap is skipped if already set (test injection path).
    On a live start the bootstrap is fetched with bounded retries; if all
    attempts fail the server starts in a degraded state and /ask returns 503
    until the bootstrap is populated externally (no manual restart required).
    """
    global _football_distribution_status, _licensed_resync
    # FI-4b performs a bounded, fail-soft remote synchronization when configured.
    # Disabled/malformed configuration never prevents unrelated backend startup.
    if _football_startup_status is not None:
        _football_distribution_status = _football_startup_status()
        app.state.football_distribution_status = _football_distribution_status
    if _football_licensed_sync is not None:
        _licensed_status = _football_licensed_sync()
        app.state.football_licensed_status = _licensed_status
        # State and reason code only: nothing about the build's content is logged.
        _LOG.info("football licensed sync: state=%s reason=%s", _licensed_status.state, _licensed_status.reason_code)
        # Stay current without a restart: the ingestion publishes new builds all day. Same flag as the startup sync.
        if _LicensedResync is not None:
            _licensed_resync = _LicensedResync()
            _licensed_resync.status = _licensed_status
            _licensed_resync.start()
    # European manual_curated layer: the pasted Railway variable -> its file. Fail-soft, counts only in the log.
    app.state.manual_calendar_status = materialize_manual_layer()
    # H5: optional startup sync of the owned store from R2. Runs BEFORE the
    # bootstrap fetch so the bootstrap (and per-tool) fallbacks can read the
    # synced data. Gated by sync_enabled() — default-off preserves current
    # behaviour exactly. Fail-soft: sync_owned_store_from_r2() never raises.
    if sync_owned_store_seasons is not None and sync_enabled():
        # i92: a LIST of seasons (current + previous by default; see
        # owned_store_sync.seasons_to_sync), each fail-soft on its own. The
        # disk is ephemeral, so anything not pulled here does not exist for
        # get_player_season_points / get_historical_gameweek_top_scorer.
        for _sync_res in sync_owned_store_seasons():
            if not _sync_res.ok:
                _LOG.error(
                    "fpl_startup owned_store_sync_incomplete season=%s err=%s",
                    _sync_res.season, _sync_res.error,
                )
    # T-zonal go-live: optional startup sync of the tactical store from R2 so
    # the zonal tools can read parquet. Gated by tactical_sync_enabled() —
    # default-off preserves current behaviour exactly. Fail-soft: never raises.
    if sync_tactical_store_from_r2 is not None and tactical_sync_enabled():
        _tac_res = sync_tactical_store_from_r2()
        # fail-soft: sync_tactical_store_from_r2 never raises; logged inside.
        if not _tac_res.ok:
            _LOG.error("fpl_startup tactical_store_sync_incomplete err=%s", _tac_res.error)
    if _bootstrap is None:
        bs = _fetch_bootstrap_with_retry()
        if bs is not None:
            _init_bootstrap(bs)
    _start_bootstrap_refresh()
    # Player card: warm the per-build lineup index (strip axis + verdict position line) in a background thread, so the
    # first cards after a deploy are not degraded. Never blocks boot or /healthz; fail-soft.
    if _bootstrap is not None:
        try:
            from fpl_grounded_assistant.player_strip_axis import warm_index

            warm_index(_bootstrap)
        except Exception:  # noqa: BLE001
            _LOG.info("player card index warm-up not started", exc_info=True)
    if _classifier_client is None:
        _try_init_classifier_from_env()
    if not os.environ.get("FPL_INTERNAL_TOKEN", "").strip():
        _LOG.warning(
            "FPL_INTERNAL_TOKEN not set — GET /quota is open to unauthenticated callers "
            "and X-User-Tier is trusted from anyone. Set this in production."
        )
    try:
        yield
    finally:
        _stop_bootstrap_refresh()
        if _licensed_resync is not None:
            _licensed_resync.stop()


app = FastAPI(
    title="FPL Grounded Assistant",
    description=(
        "Thin HTTP wrapper around respond().  "
        "Routing and scoring are deterministic; LLM presentation is optional."
    ),
    version="4i",
    lifespan=lifespan,
)


# ---------------------------------------------------------------------------
# Serialisation helpers  (Phase 5n)
# ---------------------------------------------------------------------------

def _captain_meta_dict(captain: Any) -> dict[str, Any]:
    """Serialise a ``CaptainScoreMeta`` instance to a JSON-safe dict."""
    return {
        "web_name":        captain.web_name,
        "team_short":      captain.team_short,
        "captain_score":   captain.captain_score,
        "tier":            captain.tier,
        "role_bonus":      captain.role_bonus,
        "set_piece_notes": list(captain.set_piece_notes),
    }


def _captain_ranking_list(captain_ranking: Any) -> list[dict[str, Any]]:
    """Serialise a ``tuple[RankedCaptainEntry, ...]`` to a JSON-safe list."""
    return [
        {
            "rank":            entry.rank,
            "web_name":        entry.web_name,
            "team_short":      entry.team_short,
            "captain_score":   entry.captain_score,
            "tier":            entry.tier,
            "role_bonus":      entry.role_bonus,
            "set_piece_notes": list(entry.set_piece_notes),
            "owned":           entry.owned,
            "player_id":       entry.player_id,
            "position":        entry.position,
            "selected_by_percent": entry.selected_by_percent,
            "penalties_order": entry.penalties_order,
            "minutes_context": entry.minutes_context,
        }
        for entry in captain_ranking
    ]


def _player_ctx_dict(ctx: Any) -> dict[str, Any] | None:
    """Serialise a ``ComparisonPlayerContext`` to a JSON-safe dict, or None."""
    if ctx is None:
        return None
    return {
        "web_name":        ctx.web_name,
        "position":        ctx.position,
        "captain_score":   ctx.captain_score,
        "position_score":  ctx.position_score,   # Phase 8a1 Layer 2
        "is_home":         ctx.is_home,           # Phase 8b
        "effective_fdr":   ctx.effective_fdr,     # Phase 8b
        "role_bonus":      ctx.role_bonus,
        "set_piece_notes": list(ctx.set_piece_notes),
    }


def _stat_comparison_dict(sc: Any) -> dict[str, Any] | None:
    """Serialise a ``StatComparisonMeta`` instance to a JSON-safe dict, or None."""
    if sc is None:
        return None
    return {
        "rows": [
            {
                "key":      row.key,
                "label":    row.label,
                "kind":     row.kind,
                "value_a":  {"value": row.value_a.value, "display": row.value_a.display},
                "value_b":  {"value": row.value_b.value, "display": row.value_b.display},
                "better":   row.better,
            }
            for row in sc.rows
        ],
    }


def _comparison_dict(comparison: Any) -> dict[str, Any]:
    """Serialise a ``ComparisonMeta`` instance to a JSON-safe dict."""
    return {
        "winner":   comparison.winner,
        "margin":   comparison.margin,
        "label":    comparison.label,
        "reasons":  list(comparison.reasons),
        "player_a": _player_ctx_dict(comparison.player_a),
        "player_b": _player_ctx_dict(comparison.player_b),
        "stat_comparison": _stat_comparison_dict(comparison.stat_comparison),
    }


def _transfer_meta_dict(transfer: Any) -> dict[str, Any]:
    """Serialise a ``TransferMeta`` instance to a JSON-safe dict."""
    return {
        "player_out":        transfer.player_out,
        "player_in":         transfer.player_in,
        "recommendation":    transfer.recommendation,
        "score_delta":       transfer.score_delta,
        "price_delta":       transfer.price_delta,
        "reasons":           list(transfer.reasons),
        "budget_constraint": transfer.budget_constraint,  # Phase 8e1
        "hit_warning":       transfer.hit_warning,        # Phase 8e2
    }


def _chip_meta_dict(chip: Any) -> dict[str, Any]:
    """Serialise a ``ChipAdviceMeta`` instance to a JSON-safe dict."""
    return {
        "chip":             chip.chip,
        "recommendation":   chip.recommendation,
        "gw":               chip.gw,
        "signal_value":     chip.signal_value,
        "signal_label":     chip.signal_label,
        "top_player":       chip.top_player,
        "evaluated_player": chip.evaluated_player,
        "chip_unavailable": chip.chip_unavailable,  # Phase 8e1
        # Visible factors beside the score, never inside it. Shared with
        # _sub_response_dict below, so multi-intent keeps parity for free.
        "evaluated_factors": list(chip.evaluated_factors),
        "top_factors":       list(chip.top_factors),
        "risk_note":         chip.risk_note,
    }


def _differential_meta_dict(differential: Any) -> dict[str, Any]:
    """Serialise a ``DifferentialPicksMeta`` instance to a JSON-safe dict.  Phase 7g."""
    return {
        "ownership_threshold": differential.ownership_threshold,
        "top_n":               differential.top_n,
        "picks": [
            {
                "rank":          p.rank,
                "web_name":      p.web_name,
                "team_short":    p.team_short,
                "position":      p.position,
                "captain_score": p.captain_score,
                "ownership":     p.ownership,
                "now_cost":      p.now_cost,
                "is_home":       p.is_home,
            }
            for p in differential.picks
        ],
    }


def _player_form_meta_dict(pf: Any) -> dict[str, Any]:
    """Serialise a ``PlayerFormMeta`` instance to a JSON-safe dict.  Phase 2.6d."""
    return {
        "web_name":   pf.web_name,
        "team_short": pf.team_short,
        "position":   pf.position,
        "n_games":    pf.n_games,
        "history": [
            {
                "gameweek":     e.gameweek,
                "minutes":      e.minutes,
                "goals_scored": e.goals_scored,
                "assists":      e.assists,
                "bonus":        e.bonus,
                "total_points": e.total_points,
            }
            for e in pf.history
        ],
    }


def _injury_list_meta_dict(il: Any) -> dict[str, Any]:
    """Serialise an ``InjuryListMeta`` instance to a JSON-safe dict.  Phase 2.6d."""
    def _entries(lst: Any) -> list[dict]:
        return [
            {
                "web_name":          e.web_name,
                "team_short":        e.team_short,
                "position":          e.position,
                "status_label":      e.status_label,
                "chance_of_playing": e.chance_of_playing,
                "news":              e.news,
                "news_added":        e.news_added,
            }
            for e in lst
        ]
    return {
        "injured":  _entries(il.injured),
        "doubtful": _entries(il.doubtful),
        "other":    _entries(il.other),
        "total":    il.total,
    }


def _price_changes_meta_dict(pc: Any) -> dict[str, Any]:
    """Serialise a ``PriceChangesMeta`` instance to a JSON-safe dict.  Phase 2.6d."""
    def _entries(lst: Any) -> list[dict]:
        return [
            {
                "web_name":          e.web_name,
                "team_short":        e.team_short,
                "position":          e.position,
                "now_cost":          e.now_cost,
                "now_cost_m":        e.now_cost_m,
                "cost_change_event": e.cost_change_event,
                "cost_change_start": e.cost_change_start,
            }
            for e in lst
        ]
    return {
        "risers":  _entries(pc.risers),
        "fallers": _entries(pc.fallers),
    }


def _team_calendar_meta_dict(tc: Any) -> dict[str, Any]:
    """Serialise a ``TeamFixtureCalendarMeta`` instance.  Phase 2.6e."""
    return {
        "mode":             tc.mode,
        "horizon":          tc.horizon,
        "current_gameweek": tc.current_gameweek,
        "top_n":            tc.top_n,
        "teams": [
            {
                "rank":           t.rank,
                "team_short":     t.team_short,
                "team_name":      t.team_name,
                "fixture_count":  t.fixture_count,
                "avg_fdr":        t.avg_fdr,
                "total_fdr":      t.total_fdr,
                "fixtures": [
                    {
                        "gameweek":       fx.gameweek,
                        "opponent_short": fx.opponent_short,
                        "is_home":        fx.is_home,
                        "difficulty":     fx.difficulty,
                    }
                    for fx in t.fixtures
                ],
                # Phase 2.6e.2: DGW/BGW labels
                "has_dgw":        t.has_dgw,
                "has_bgw":        t.has_bgw,
                "dgw_gameweeks":  list(t.dgw_gameweeks),
                "bgw_gameweeks":  list(t.bgw_gameweeks),
            }
            for t in tc.teams
        ],
    }


def _transfer_suggestion_meta_dict(ts: Any) -> dict[str, Any]:
    """Serialise a TransferSuggestionMeta instance.  Phase 2.6h/2.6i."""
    return {
        "position":         ts.position,
        "position_label":   ts.position_label,
        "team_short":       ts.team_short,    # Phase 2.6i
        "team_name":        ts.team_name,     # Phase 2.6i
        "max_price":        ts.max_price,
        "horizon":          ts.horizon,
        "top_n":            ts.top_n,
        "picks": [
            {
                "rank":             p.rank,
                "web_name":         p.web_name,
                "team_short":       p.team_short,
                "position":         p.position,
                "now_cost":         p.now_cost,
                "now_cost_m":       p.now_cost_m,
                "form":             p.form,
                "avg_fdr":          p.avg_fdr,
                "difficulty_label": p.difficulty_label,
                "composite_score":  p.composite_score,
                "ownership":        p.ownership,
            }
            for p in ts.picks
        ],
    }


def _player_snapshot_meta_dict(ps: Any) -> dict[str, Any]:
    """Serialise a PlayerSnapshotMeta instance."""
    ctx = ps.team_fdr_context
    body = {
        "id":                           ps.id,
        "web_name":                     ps.web_name,
        "team_short":                   ps.team_short,
        "position":                     ps.position,
        "minutes_played_season":        ps.minutes_played_season,
        "status":                       ps.status,
        "status_label":                 ps.status_label,  # i151
        "news":                         ps.news,
        "news_label":                   ps.news_label,  # i151c
        "news_added":                   ps.news_added,
        "chance_of_playing_this_round": ps.chance_of_playing_this_round,
        "form":                         ps.form,
        "total_points":                 ps.total_points,
        "points_per_game":              ps.points_per_game,
        "expected_goals":               ps.expected_goals,
        "expected_assists":             ps.expected_assists,
        "expected_goal_involvements":   ps.expected_goal_involvements,
        "ict_index":                    ps.ict_index,
        "expected_goals_per_90":        ps.expected_goals_per_90,
        "expected_assists_per_90":      ps.expected_assists_per_90,
        "expected_goal_involvements_per_90": ps.expected_goal_involvements_per_90,
        "ict_index_per_90":             ps.ict_index_per_90,
        "defensive_contribution":       ps.defensive_contribution,
        "defensive_contribution_per_90": ps.defensive_contribution_per_90,
        "now_cost":                     ps.now_cost,
        "selected_by_percent":          ps.selected_by_percent,
        "transfers_in_event":           ps.transfers_in_event,
        "transfers_out_event":          ps.transfers_out_event,
        "fixtures": [
            {
                "gameweek":       fx.gameweek,
                "opponent_short": fx.opponent_short,
                "is_home":        fx.is_home,
                "difficulty":     fx.difficulty,
            }
            for fx in ps.fixtures
        ],
        "team_fdr_context": {
            "avg_fdr":          ctx.avg_fdr,
            "difficulty_label": ctx.difficulty_label,
            "gw_from":          ctx.gw_from,
            "gw_to":            ctx.gw_to,
        } if ctx is not None else None,
        # Bloque 10: None when the zonal section is omitted. ``share`` and
        # ``player_share`` are 0-1 fractions (the UI converts to percent).
        "zonal": _dc_asdict(ps.zonal) if getattr(ps, "zonal", None) is not None else None,
        # The fixture strip's axis from the observed role; None = FPL fallback in the UI.
        "strip_axis": getattr(ps, "strip_axis", None),
        # The verdict above the card; [] = no block. Structured: the UI words each key.
        "conclusions": [
            {"key": c.key, "params": c.params, "evidence": c.evidence}
            for c in getattr(ps, "conclusions", ())
        ],
        # Player-card signals (player_signals.py): [] = no pill row.
        "signals": [_dc_asdict(sig) for sig in getattr(ps, "signals", ())],
    }
    # The «Zonas» section's shots view (shot_map.py); key left out = no switch.
    shots = [dict(dot) for dot in getattr(ps, "shots", ())]
    if shots:
        body["shots"] = shots
    return body


def _position_fixture_run_meta_dict(pf: Any) -> dict[str, Any]:
    """Serialise a PositionFixtureRunMeta instance.  Phase 2.6e.4."""
    return {
        "position":         pf.position,
        "position_label":   pf.position_label,
        "mode":             pf.mode,
        "horizon":          pf.horizon,
        "current_gameweek": pf.current_gameweek,
        "top_n":            pf.top_n,
        "teams": [
            {
                "rank":           t.rank,
                "team_short":     t.team_short,
                "team_name":      t.team_name,
                "fixture_count":  t.fixture_count,
                "avg_fdr":        t.avg_fdr,
                "total_fdr":      t.total_fdr,
                "fixtures": [
                    {"gameweek": fx.gameweek, "opponent_short": fx.opponent_short,
                     "is_home": fx.is_home, "difficulty": fx.difficulty}
                    for fx in t.fixtures
                ],
                "has_dgw":       t.has_dgw,
                "has_bgw":       t.has_bgw,
                "dgw_gameweeks": list(t.dgw_gameweeks),
                "bgw_gameweeks": list(t.bgw_gameweeks),
            }
            for t in pf.teams
        ],
    }


def _team_schedule_meta_dict(ts: Any) -> dict[str, Any]:
    """Serialise a ``TeamScheduleMeta`` instance.  Phase 2.6e.3."""
    return {
        "team_short":       ts.team_short,
        "team_name":        ts.team_name,
        "horizon":          ts.horizon,
        "current_gameweek": ts.current_gameweek,
        "fixture_count":    ts.fixture_count,
        "avg_fdr":          ts.avg_fdr,
        "total_fdr":        ts.total_fdr,
        "fixtures": [
            {
                "gameweek":       fx.gameweek,
                "opponent_short": fx.opponent_short,
                "is_home":        fx.is_home,
                "difficulty":     fx.difficulty,
            }
            for fx in ts.fixtures
        ],
        "has_dgw":       ts.has_dgw,
        "has_bgw":       ts.has_bgw,
        "dgw_gameweeks": list(ts.dgw_gameweeks),
        "bgw_gameweeks": list(ts.bgw_gameweeks),
    }


def _generic_card_meta_dict(card: Any) -> dict[str, Any]:
    """Serialise a ``GenericCardMeta`` instance to a JSON-safe dict.  Track A.

    Delegates to the single-source serializer in ``generic_card`` so the wire
    shape is identical across the /ask (adapter) and /session/{id}/ask paths.
    """
    from fpl_grounded_assistant.generic_card import generic_card_to_dict  # noqa: PLC0415
    return generic_card_to_dict(card)  # type: ignore[return-value]


def _suggestions_meta_list(suggestions: Any) -> list[dict[str, Any]] | None:
    """Serialise a tuple of ``Suggestion`` to a JSON-safe list of dicts.  Guided Comparison.

    Delegates to the single-source serializer in ``suggestions`` so the wire
    shape is identical across the /ask (adapter) and /session/{id}/ask paths.
    """
    from fpl_grounded_assistant.suggestions import suggestions_to_list  # noqa: PLC0415
    return suggestions_to_list(suggestions)


def _fixture_run_meta_dict(fixture_run: Any) -> dict[str, Any]:
    """Serialise a ``FixtureRunMeta`` instance to a JSON-safe dict.  Phase 7h."""
    ctx = fixture_run.team_fdr_context
    return {
        "web_name":         fixture_run.web_name,
        "team_short":       fixture_run.team_short,
        "position":         fixture_run.position,
        "horizon":          fixture_run.horizon,
        "current_gameweek": fixture_run.current_gameweek,
        "fixtures": [
            {
                "gameweek":       fx.gameweek,
                "opponent_short": fx.opponent_short,
                "is_home":        fx.is_home,
                "difficulty":     fx.difficulty,
            }
            for fx in fixture_run.fixtures
        ],
        # Phase 2.6f: team FDR context enrichment
        "team_fdr_context": {
            "avg_fdr":          ctx.avg_fdr,
            "difficulty_label": ctx.difficulty_label,
            "gw_from":          ctx.gw_from,
            "gw_to":            ctx.gw_to,
        } if ctx is not None else None,
    }


def _sub_response_dict(sr: Any) -> dict[str, Any]:
    """Serialise a sub-response ``FinalResponse`` to a bounded JSON-safe dict.

    Includes structured metadata (captain, comparison, captain_ranking,
    transfer) when present on the sub-response, mirroring top-level response
    serialisation.  Debug bundles are always excluded from sub-responses.

    Phase 6d addition.  Phase 7a: transfer metadata added.
    Phase 7b: chip metadata added.
    """
    d: dict[str, Any] = {
        "final_text": sr.final_text,
        "outcome":    sr.outcome,
        "supported":  sr.supported,
        "intent":     sr.intent,
    }
    if sr.comparison is not None:
        d["comparison"] = _comparison_dict(sr.comparison)
    if sr.captain is not None:
        d["captain"] = _captain_meta_dict(sr.captain)
    if sr.captain_ranking is not None:
        d["captain_ranking"] = _captain_ranking_list(sr.captain_ranking)
        d["pool_source"] = sr.pool_source
        d["pool_size"] = sr.pool_size
        d["presentation"] = sr.presentation
        d["squad_source"] = sr.squad_source
        d["squad_excluded"] = [
            {
                "player_id": entry.player_id,
                "web_name": entry.web_name,
                "status": entry.status,
                "reason": entry.reason,
            }
            for entry in (sr.squad_excluded or ())
        ]
    if sr.transfer is not None:
        d["transfer"] = _transfer_meta_dict(sr.transfer)
    if sr.chip is not None:
        d["chip"] = _chip_meta_dict(sr.chip)
    if sr.fixture_run is not None:                         # Phase 7h
        d["fixture_run"] = _fixture_run_meta_dict(sr.fixture_run)
    if sr.differential is not None:                        # Phase 7g
        d["differential"] = _differential_meta_dict(sr.differential)
    if getattr(sr, "generic_card", None) is not None:      # Track A
        d["generic_card"] = _generic_card_meta_dict(sr.generic_card)
    if getattr(sr, "suggestions", None) is not None:       # Guided Comparison
        d["suggestions"] = _suggestions_meta_list(sr.suggestions)
    if getattr(sr, "evidence", None) is not None:          # FI-7a
        from fpl_grounded_assistant.harness_adapter import _to_dict
        d["evidence"] = _to_dict(sr.evidence)
    return d


# ---------------------------------------------------------------------------
# Endpoints
# ---------------------------------------------------------------------------

@app.get("/health")
def health() -> dict[str, str]:
    """Liveness check.  Always returns 200 while the process is running.
    Does NOT reflect bootstrap readiness — use /ready for that."""
    return {"status": "ok"}


@app.get("/ready")
def ready() -> dict[str, str]:
    """Readiness check.  Returns 200 only when the bootstrap is loaded.

    Use this endpoint for deployment readiness probes (Kubernetes, Railway,
    Docker HEALTHCHECK) so traffic is not routed until data is available.
    Returns 503 while the bootstrap is still loading or if all startup
    attempts failed.
    """
    if _bootstrap is None:
        raise HTTPException(status_code=503, detail="Bootstrap not ready")
    return {"status": "ready"}


@app.get("/version")
def version() -> dict[str, str]:
    """Report the commit actually running in this container.

    /health and /ready only answer "is a server alive / has it loaded
    data" -- neither can tell you whether it's running the code you think
    you merged. That gap hid 161 consecutive failed Railway deploys for two
    weeks (root cause: PR #45, fixed alongside this endpoint): every deploy
    crashed at import time, but Railway kept serving the last container that
    HAD started successfully, and both /health and /ready kept answering 200
    from it the whole time. This endpoint exists so "does main match what's
    live" is a single request instead of an assumption.

    APP_COMMIT_SHA is baked in at build time from Railway's RAILWAY_GIT_COMMIT_SHA
    build arg (see Dockerfile) -- "unknown" outside that build path (e.g. local
    `docker build`/`uvicorn` runs without the ARG set).
    """
    return {"commit": os.environ.get("APP_COMMIT_SHA", "unknown")}


# ---------------------------------------------------------------------------
# LLM canary  — detects a retired/deprecated orchestrator model quickly.
# ---------------------------------------------------------------------------
# Gemini model ids deprecate on a weeks-long cadence; when the configured
# FPL_ORCH_MODEL is retired, /chat silently fails open to the deterministic
# path (HTTP 200) and nothing pages anyone.  This endpoint makes one cheap live
# call to the configured model and returns 503 when it's dead, so an external
# uptime monitor (UptimeRobot / Better Stack) trips on the non-200.
#
# The live call is TTL-cached so a monitor polling every 60 s does NOT generate
# 60 LLM calls/min — the model is only really probed once per FPL_LLM_CANARY_TTL_S.
_LLM_CANARY_TTL_S: float = float(os.environ.get("FPL_LLM_CANARY_TTL_S", "600") or "600")
# {"ts": <monotonic at probe>, "result": <probe dict>}; None until first probe.
_LLM_CANARY_CACHE: dict[str, Any] = {"ts": 0.0, "result": None}


@app.get("/health/llm")
def health_llm(force: bool = False) -> Any:
    """Live canary for the configured orchestrator model.

    Makes one cheap (1-token, tool-less) call to ``get_orch_model()`` on the
    ``get_orch_provider()`` provider and reports whether it still works.

    Status codes
    ------------
    200  — model answered.  Body ``{"ok": true, ...}``.
    503  — model failed.  Body ``{"ok": false, "error_code": "...", ...}``.
           ``error_code == "model_not_found"`` means the provider retired the
           model — change ``FPL_ORCH_MODEL`` (+ optionally ``FPL_EVAL_MODEL``)
           in the Railway dashboard; no code change needed.

    Caching
    -------
    The live call is cached for ``FPL_LLM_CANARY_TTL_S`` seconds (default 600).
    Pass ``?force=true`` to bypass the cache for an on-demand manual check.
    The response always includes ``cached`` and ``age_s`` so you can tell a
    fresh probe from a served-from-cache one.
    """
    from fastapi.responses import JSONResponse  # noqa: PLC0415
    from fpl_grounded_assistant.orch_config import (  # noqa: PLC0415
        get_orch_provider, get_orch_model, is_orch_enabled,
    )
    from fpl_grounded_assistant.provider_client import probe_orch_model  # noqa: PLC0415

    now = time.monotonic()
    cached = _LLM_CANARY_CACHE["result"]
    age = now - _LLM_CANARY_CACHE["ts"]
    is_cached = False

    if cached is not None and not force and age < _LLM_CANARY_TTL_S:
        result = cached
        is_cached = True
    else:
        provider = get_orch_provider()
        model = get_orch_model(provider)
        result = probe_orch_model(provider, model)
        _LLM_CANARY_CACHE["result"] = result
        _LLM_CANARY_CACHE["ts"] = now
        age = 0.0

    body = {
        **result,
        "orch_enabled": is_orch_enabled(),
        "cached":       is_cached,
        "age_s":        round(age, 1),
        "ttl_s":        _LLM_CANARY_TTL_S,
    }
    status = 200 if result.get("ok") else 503
    return JSONResponse(content=body, status_code=status)


@app.get("/metrics")
def metrics() -> dict[str, Any]:
    """Internal observability endpoint for operator tooling.

    Returns runtime metrics for the element-summary circuit guard and
    Phase 2.7g routing telemetry counters.  All values are read-only and
    thread-safe.

    Response shape — circuit guard
    --------------------------------
    ``element_summary_guard.state``
        ``"open"``   — circuit is open; player-form calls are fast-failing.
        ``"closed"`` — circuit is closed; calls reach the upstream API.
    ``element_summary_guard.timeout_open_events``
        Cumulative count of timeouts that opened the circuit since startup
        (or last ``_reset()``).
    ``element_summary_guard.fast_fail_events``
        Cumulative count of player-form calls that short-circuited without
        hitting the upstream API.
    ``element_summary_guard.successful_recoveries``
        Cumulative count of successful upstream calls that followed a
        guard-open cycle.

    Response shape — routing telemetry  (Phase 2.7g)
    --------------------------------------------------
    ``routing.route_source_counts``
        Counts per routing stage (``"deterministic"``, ``"llm_classifier_high"``,
        ``"llm_classifier_medium"``, ``"none"``, etc.).
    ``routing.outcome_counts``
        Counts per OUTCOME_* constant (``"ok"``, ``"needs_clarification"``,
        ``"unsupported_intent"``, etc.).
    ``routing.classifier_confidence_bucket_counts``
        Counts per confidence bucket (``"high"``, ``"medium"``, ``"low"``,
        ``"none"``).
    ``routing.clarification_asked_total``
        Cumulative count of turns where the medium-confidence gate fired and
        a clarification prompt was returned.
    ``routing.intent_route_counts``
        Counts keyed by ``"intent|route_source"`` composite string.

    This endpoint is NOT a stable contract — field names may change across
    platform versions.  Do not use it for deployment probes; use ``/ready``
    instead.
    """
    from fpl_grounded_assistant.telemetry import get_snapshot as _get_telemetry_snapshot  # noqa: PLC0415
    from fpl_grounded_assistant.provider_client import check_provider_health  # noqa: PLC0415
    stats = _element_summary_guard.get_stats()
    return {
        "element_summary_guard": {
            "state": "open" if _element_summary_guard.is_open() else "closed",
            **stats,
        },
        "routing": _get_telemetry_snapshot(),
        # Phase 2.5-smoke: provider availability (credential+SDK check, no network I/O)
        "provider": check_provider_health(),
    }



def _tactical_serving_info(sync_result: Any) -> dict[str, Any]:
    """Which shot source the server is serving, and how old it is.

    Read from the pointer ON DISK (the file the zonal engine stamps from), so a
    failed sync that left an older store in place still shows what is really
    being served. Additive keys only; counts and labels, no paths.
    """
    out: dict[str, Any] = {"source_requested": getattr(sync_result, "source", None)}
    try:
        from fpl_tactical import store as _tstore  # noqa: PLC0415
        from fpl_tactical.paths import CURRENT_SEASON as _season  # noqa: PLC0415

        ptr = _tstore.read_pointer(_season) or {}
    except Exception:  # noqa: BLE001 - health must never fail on this
        ptr = {}
    src = ptr.get("source")
    out["source_serving"] = "strikerapi" if src == "strikerapi" else ("understat" if src else None)
    out["ingested_at"] = ptr.get("ingested_at")
    out["data_through_gw"] = ptr.get("data_through_gw")
    out["newest_shot_date"] = ptr.get("newest_shot_date")
    out["canaries"] = {
        k: (v or {}).get("status") for k, v in (ptr.get("canaries") or {}).items()
    } or None
    try:
        from datetime import datetime, timezone  # noqa: PLC0415

        ts = datetime.strptime(ptr["ingested_at"], "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
        out["age_hours"] = round((datetime.now(tz=timezone.utc) - ts).total_seconds() / 3600, 1)
    except Exception:  # noqa: BLE001
        out["age_hours"] = None
    return out

@app.get("/healthz")
def healthz() -> dict[str, Any]:
    """Phase M5 (MCP_architecture): decision-tree telemetry and graduation status.

    Returns per-branch routing counters and the graduation-criteria evaluation
    derived from ask_v2() traffic observed since process startup.  Counters are process-global and cumulative; they reset
    only on process restart (or via telemetry.reset() in tests).

    This endpoint is the primary operational surface for answering the three
    go/no-go questions for graduating the MCP_architecture branch to main:

    1. Which branch fired?  — ``routing_counters`` sub-dict, keyed by branch.
    2. Why?                 — ``graduation.deterministic_share`` vs
                              ``graduation.orchestrator_grounded_share`` and
                              ``graduation.reject_rate`` show the split.
    3. How often?           — ``routing_counters.total_primary`` is the total
                              number of distinct requests observed.

    Response shape
    --------------
    ::

        {
          "routing_counters": {
            "resource":               int,   # @resource branch hits
            "prompt":                 int,   # /prompt branch hits (expansion + dispatch + clarif)
            "route":                  int,   # deterministic route() hits (plain text)
            "classifier_rewrite":     int,   # LLM rewrite -> route() hits
            "orchestrator":           int,   # orchestrator grounded (primary branch)
            "unsupported":            int,   # inputs with no grounded answer
            "orchestrator_attempted": int,   # all orchestrator invocations (R5 split)
            "orchestrator_grounded":  int,   # orch invocations that produced a grounded answer
            "total_primary":          int,   # resource+prompt+route+classifier_rewrite
                                            #   +orchestrator+unsupported
            "reject_rate":            float, # unsupported / total_primary
          },
          "graduation": {
            "deterministic_share":       float,  # (resource+prompt+route+classifier_rewrite)
                                                 #   / total_primary. Target: >= 0.80
            "orchestrator_grounded_share": float, # orchestrator_grounded / total_primary.
                                                  # Informational only — not a gating criterion.
            "reject_rate":               float,  # unsupported / total_primary. Target: < 0.05
            "criteria": {
              "deterministic_share_ge_80": bool,  # deterministic_share >= 0.80
              "reject_rate_lt_5":          bool,  # reject_rate < 0.05
            },
            "ready_to_graduate":         bool,   # all criteria True AND total > 0
            "total_observations":        int,
          },
          "orchestrator": {                       # i57: read from env at request time
            "enabled":      bool,                 # FPL_ORCH_ENABLED
            "loop_enabled": bool,                 # FPL_ORCH_LOOP_ENABLED
            "max_rounds":   int,                  # FPL_ORCH_MAX_ROUNDS (clamped 1..5)
            "provider":     str | None,           # FPL_ORCH_PROVIDER (None = auto-detect)
            "model":        str,                  # FPL_ORCH_MODEL or the provider default
          }
        }

    Counter semantics
    -----------------
    ``orchestrator_attempted`` counts every call to the orchestrator loop
    regardless of whether it grounded.  ``orchestrator_grounded`` is the
    subset that produced a usable tool-grounded answer.  The difference
    ``orchestrator_attempted - orchestrator_grounded`` is the orchestrator
    fail-to-ground rate (finding R5 from the M3 Adversarial Review).

    ``classifier_rewrite`` counts as deterministic share for graduation
    purposes: the LLM rewrites the question to a canonical form that
    re-enters route().  The downstream tool is still a deterministic function.

    Graduation gate
    ---------------
    ``ready_to_graduate`` is True iff:
    - ``deterministic_share`` >= 0.80  (resource+prompt+route+rewrite dominate)
    - ``reject_rate`` < 0.05           (fewer than 5% of inputs fully unsupported)
    - ``total_observations`` > 0       (the system has actually been exercised)

    This endpoint is NOT a deployment readiness probe; use ``GET /ready``
    for that.  These counters are reset on every process restart.
    """
    from fpl_grounded_assistant.telemetry import snapshot as _snap, graduation_status as _grad  # noqa: PLC0415
    snap = _snap()

    # CONTRACT §11.4: expose owned-store fallback provenance; exclude pointer_path
    # (lead resolution #4 — don't leak filesystem layout to external consumers).
    if _LAST_BOOTSTRAP_PROVENANCE is None:
        owned_store_fallback_info = None
    else:
        _prov = _LAST_BOOTSTRAP_PROVENANCE
        owned_store_fallback_info = {
            "merged_at":             _prov.merged_at,
            "baseline_captured_at":  _prov.baseline_captured_at,
            "incremental_count":     _prov.incremental_count,
            "staleness_hours":       _prov.staleness_hours,
            "row_counts":            _prov.row_counts,
        }

    # H5: expose owned-store sync freshness for operators. Additive; never
    # exposes R2 creds or endpoint. None until a sync has run (default-off).
    if get_last_sync_result is None:
        owned_store_sync_info = None
    else:
        _sync = get_last_sync_result()
        if _sync is None:
            owned_store_sync_info = None
        else:
            owned_store_sync_info = {
                "ok":              _sync.ok,
                "season":          _sync.season,
                "files_synced":    _sync.files_synced,
                "merged_at":       _sync.merged_at,
                "staleness_hours": _sync.staleness_hours,
                "error":           _sync.error,
            }

    # T-zonal go-live: expose tactical-store sync freshness for operators.
    # Additive; never exposes R2 creds. None until a sync has run (default-off).
    if get_last_tactical_sync_result is None:
        tactical_store_sync_info = None
    else:
        _tac = get_last_tactical_sync_result()
        if _tac is None:
            tactical_store_sync_info = None
        else:
            tactical_store_sync_info = {
                "ok":           _tac.ok,
                "season":       _tac.season,
                "files_synced": _tac.files_synced,
                "error":        _tac.error,
            }
            tactical_store_sync_info.update(_tactical_serving_info(_tac))

    # i57: which mode the orchestrator runs in, read from the environment AT
    # THIS REQUEST (orch_config getters are env reads, nothing is cached at
    # startup) -- so a variable change + restart is visible here, and a
    # /healthz that says loop_enabled=false while the deploy meant true is a
    # real finding, not a stale snapshot.
    from fpl_grounded_assistant.orch_config import (  # noqa: PLC0415
        get_orch_max_rounds as _orch_max_rounds,
        get_orch_model as _orch_model,
        get_orch_provider as _orch_provider,
        is_orch_enabled as _orch_enabled,
        is_orch_loop_enabled as _orch_loop_enabled,
    )
    _provider_now = _orch_provider()
    orchestrator_info: dict[str, Any] = {
        "enabled":      _orch_enabled(),
        "loop_enabled": _orch_loop_enabled(),
        "max_rounds":   _orch_max_rounds(),
        "provider":     _provider_now,          # None = provider auto-detect
        "model":        _orch_model(_provider_now),
    }

    # top-10K EO reader: whether the flag is on and which gameweek's file it can read. No bucket, prefix or key.
    from fpl_grounded_assistant.orch_config import is_tier_eo_enabled as _tier_eo_on  # noqa: PLC0415

    tier_eo_info: dict[str, Any] = {"enabled": _tier_eo_on(), "latest_gw_found": None}
    if tier_eo_info["enabled"]:
        try:
            from fpl_grounded_assistant.tier_eo_tool import latest_gw_found as _tier_eo_latest  # noqa: PLC0415

            tier_eo_info["latest_gw_found"] = _tier_eo_latest(_bootstrap)
        except Exception:  # noqa: BLE001  (health must never fail on this)
            tier_eo_info["latest_gw_found"] = None

    payload: dict[str, Any] = {
        "routing_counters":    snap,
        "graduation":          _grad(snap),
        "owned_store_fallback": owned_store_fallback_info,
        "owned_store_sync":     owned_store_sync_info,
        # i92: what the store on THIS container's disk actually holds, read
        # from the filesystem -- not the list the startup sync was asked for.
        "owned_store_seasons":  seasons_on_disk() if seasons_on_disk is not None else [],
        "orchestrator":         orchestrator_info,
        "tier_eo":              tier_eo_info,
        "eo_warm":              eo_warm.counters(),  # warm jobs started (no ids)
        "bootstrap":            _bootstrap_health(),  # i150
        # i18n S0 (D1=B): turns by "<locale>:<question_lang>" and the share where
        # the (known) question language differs from the selected locale.
        "locale":               locale_mismatch.snapshot(),
    }
    # Key is added only once a tactical sync has run: with the flag off the
    # /healthz payload stays byte-for-byte identical to pre-go-live responses.
    if tactical_store_sync_info is not None:
        payload["tactical_store_sync"] = tactical_store_sync_info
    # Startup states that module INFO logs cannot show on Railway (root logger at WARNING). Counts and codes only;
    # each key appears once the lifespan has set it, so a payload without them is unchanged.
    _manual = getattr(app.state, "manual_calendar_status", None)
    if _manual is not None:
        payload["manual_calendar"] = {k: _manual.get(k) for k in ("state", "matches", "list_date")}
    _licensed = _licensed_resync.status if _licensed_resync is not None else getattr(
        app.state, "football_licensed_status", None)
    if _licensed is not None:
        payload["football_licensed"] = {"state": _licensed.state, "reason_code": _licensed.reason_code}
    return payload


@app.get("/resources")
def list_resources() -> dict[str, Any]:
    """Phase M1 (MCP_architecture): list registered @resources.

    Returns introspection metadata for the six M1 resources. The endpoint
    is read-only, argument-free, and does not consult the bootstrap —
    it reports the static registry only.
    """
    from fpl_grounded_assistant.resource_registry import list_resource_specs  # noqa: PLC0415
    specs = list_resource_specs()
    return {
        "resources": [
            {
                "name":        s.name,
                "title":       s.title,
                "description": s.description,
                "columns":     list(s.columns),
            }
            for s in specs
        ],
        "count": len(specs),
    }


@app.get("/quota")
def quota_status(
    request: Request,
    user_id: str = "anonymous",
    tier: str = "free",
) -> dict[str, Any]:
    """Phase P3.1: Return current quota status for a user.

    Used by the UI quota indicator (P3.2) and for operator inspection.

    Query parameters
    ----------------
    user_id : str, optional
        Opaque user identifier.  Defaults to ``"anonymous"``.
    tier : str, optional
        Quota tier name (``"free"``, ``"patreon_basic"``, ``"patreon_premium"``).
        Defaults to ``"free"``.

    Response shape
    --------------
    JSON object mirroring the ``QuotaCheck`` dataclass fields.
    """
    _internal_token = os.environ.get("FPL_INTERNAL_TOKEN", "").strip()
    if _internal_token:
        _provided = request.headers.get("X-Internal-Token", "")
        if not hmac.compare_digest(_provided, _internal_token):
            raise HTTPException(status_code=401, detail="Unauthorized")

    # P6.2.f F-B fix: hash the query-param user_id the same way _extract_user_context
    # hashes the X-User-Id header. Without this, the UI quota indicator calls
    # GET /quota with the raw userId and gets a bucket that never matches the
    # hashed key used by record_turn() — indicator shows perpetually empty quota.
    user_id = hash_user_id(user_id)
    qc = get_quota_status(user_id, tier)
    return {
        "allowed":               qc.allowed,
        "tier":                  qc.tier,
        "daily_tokens_used":     qc.daily_tokens_used,
        "daily_message_count":   qc.daily_message_count,
        "monthly_tokens_used":   qc.monthly_tokens_used,
        "monthly_message_count": qc.monthly_message_count,
        "daily_token_cap":       qc.daily_token_cap,
        "monthly_token_cap":     qc.monthly_token_cap,
        "daily_message_cap":     qc.daily_message_cap,
        "monthly_message_cap":   qc.monthly_message_cap,
        "reason":                qc.reason,
        "upgrade_prompt_es":     qc.upgrade_prompt_es,
        "upgrade_prompt_en":     qc.upgrade_prompt_en,
    }


class TierSyncRequest(BaseModel):
    """Body for POST /events/tier-sync — a non-chat tier-change audit event."""

    user_id: str
    tier: str
    previous_tier: str | None = None


@app.post("/events/tier-sync")
def tier_sync_event(req: TierSyncRequest, request: Request) -> dict[str, Any]:
    """Audit a membership tier change (e.g. Patreon free → paid).

    Chat-turn audit rows only capture users who keep chatting, so a user who
    upgrades and never asks again would be invisible as a conversion. The
    frontend's Patreon sync (app/api/auth/sync-patreon) calls this right after
    it assigns a bucket, so every tier change lands in the same NDJSON audit
    log keyed by the (hashed) user_id — making free→paid conversions queryable.

    Internal-only: guarded by X-Internal-Token (same scheme as GET /quota).
    """
    _internal_token = os.environ.get("FPL_INTERNAL_TOKEN", "").strip()
    if _internal_token:
        _provided = request.headers.get("X-Internal-Token", "")
        if not hmac.compare_digest(_provided, _internal_token):
            raise HTTPException(status_code=401, detail="Unauthorized")

    if req.tier not in TIERS:
        raise HTTPException(status_code=400, detail=f"unknown tier: {req.tier!r}")

    hashed = hash_user_id(req.user_id)
    prev = req.previous_tier or "unknown"
    entry = make_audit_entry(
        user_id=hashed,
        tier=req.tier,                       # the newly-assigned bucket
        question="",                         # not a chat turn
        branch="tier_sync",
        outcome="tier_sync",
        final_text=f"{prev} -> {req.tier}",  # transition, for conversion replay
        provider="system",
        error_code=None,
    )
    try:
        write_audit_entry(entry)
    except Exception as _exc:  # noqa: BLE001
        _LOG.exception("tier-sync audit write failed: %s", _exc)
        raise HTTPException(status_code=500, detail="audit write failed") from _exc

    return {"recorded": True, "tier": req.tier, "previous_tier": prev}


def _extract_user_context(request: Request) -> tuple[str, str]:
    """Extract (user_id, tier) from request headers.

    Phase P3.1 stub: reads ``X-User-Id`` header (default ``"anonymous"``) and
    ``X-User-Tier`` header (default ``"free"``).  Future Patreon integration
    will populate these headers via the auth middleware.

    P3.f (F5 remediation): the raw X-User-Id header value is hashed via
    ``hash_user_id()`` (SHA-256 first 16 hex chars) before being used as the
    quota key and stored in the audit log.  The raw value never leaves this
    function.
    """
    raw_user_id = request.headers.get("X-User-Id", "anonymous") or "anonymous"
    user_id = hash_user_id(raw_user_id)
    _default_tier = os.environ.get("FPL_DEV_TIER", "free")
    tier    = request.headers.get("X-User-Tier", _default_tier) or _default_tier
    # i153: the backend is public, so a tier header is believed only from the
    # frontend, which proves itself with X-Internal-Token (same secret and scheme
    # as GET /quota). Without FPL_INTERNAL_TOKEN set (local dev) there is nothing
    # to check against and the header is taken as before.
    _internal_token = os.environ.get("FPL_INTERNAL_TOKEN", "").strip()
    if _internal_token and not hmac.compare_digest(
        request.headers.get("X-Internal-Token", ""), _internal_token
    ):
        tier = "free"
    return user_id, tier


def tier_of(request: Request) -> str:
    """The caller's tier. The ONE place a non-/ask route reads it; a forged
    ``X-User-Tier`` without the internal token is ``free`` (i153)."""
    return _extract_user_context(request)[1]


@app.get("/fixtures/competitions")
def fixtures_competitions(
    request: Request,
    team: str | None = None,
    # `from` is a Python keyword; the query parameter keeps its public name.
    date_from: str | None = Query(None, alias="from", pattern=r"^\d{4}-\d{2}-\d{2}$"),
    date_to: str | None = Query(None, alias="to", pattern=r"^\d{4}-\d{2}-\d{2}$"),
) -> dict[str, Any]:
    """Off-Premier-League matches per club with rest days. Premium sees the detail,
    everyone else per-week counts only. ``{"available": false}`` unless the dev gate is open."""
    return competitions_response(tier_of(request), team, date_from, date_to)


_CARD_LIMIT = card_route.WindowLimit(card_route.RATE_LIMIT_CALLS, card_route.RATE_LIMIT_WINDOW_S)


@app.post("/card")
def card_endpoint(req: card_route.CardRequest, request: Request) -> dict[str, Any]:
    """A card without a chat turn: no model, no session, no quota turn (see ``card_route``).

    Callers without a trusted user id share one rate-limit bucket (``eo_poll.caller_id``: with the internal
    token configured, a direct POST to this public backend cannot pick its own bucket)."""
    started = time.monotonic()
    _, tier = _extract_user_context(request)
    raw_user = eo_poll.caller_id(request.headers)
    user_id = hash_user_id(raw_user) if raw_user is not None else "anonymous"
    locale = card_route.card_locale(req.locale)

    def audit(outcome: str, fallback_level: int | None = None) -> None:
        card_route.audit_card(user_id=user_id, tier=tier, kind=req.kind, outcome=outcome,
                              latency_ms=int((time.monotonic() - started) * 1000), locale=locale,
                              corrected_part=card_route.tap_enum(req.tap), fallback_level=fallback_level)

    if not _CARD_LIMIT.allow(user_id):
        audit("rate_limited")
        raise HTTPException(status_code=429, detail="Too Many Requests", headers={"Retry-After": "60"})
    bootstrap = _bootstrap
    if bootstrap is None:
        raise HTTPException(status_code=503, detail="not ready")
    try:
        body = card_route.build_card(req, bootstrap, locale)
    except card_route.QuerySpecError:
        audit("bad_spec")                             # the card on screen stays as it was
        raise HTTPException(status_code=422, detail="bad_spec") from None
    except Exception:
        _LOG.exception("card build failed")
        audit("error")
        raise HTTPException(status_code=500, detail="card_failed") from None
    if body is None:
        audit("not_found")
        raise HTTPException(status_code=404, detail="not_found")
    audit("ok", (body.get("card") or {}).get("fallback_level") if body.get("kind") == "compose" else None)
    return body


class EoPollRequest(BaseModel):
    """POST /eo/poll: what a ``computing`` EO answer's ``pending`` marker names. Two tools and bounded ints only."""

    model_config = ConfigDict(extra="forbid")

    tool: Literal["get_league_eo", "get_near_rank_eo"]
    team_id: StrictInt | None = Field(default=None, gt=0, lt=eo_poll.MAX_ID)
    league_id: StrictInt | None = Field(default=None, gt=0, lt=eo_poll.MAX_ID)
    locale: str | None = Field(default=None, max_length=8)
    league_name: str | None = Field(default=None, max_length=eo_poll.MAX_LEAGUE_NAME)
    gw: StrictInt | None = Field(default=None, ge=1, le=38)

    @model_validator(mode="after")
    def _team_unless_a_league_is_named(self) -> "EoPollRequest":
        """Only a league poll that names its league may come without a team."""
        if self.team_id is None and not (self.tool == "get_league_eo" and self.league_id is not None):
            raise ValueError("team_id is required")
        return self


_EO_POLL_GATE = eo_poll.RateGate(eo_poll.POLL_MIN_INTERVAL_S)


@app.post("/eo/poll")
def eo_poll_route(req: EoPollRequest, request: Request) -> dict[str, Any]:
    """The deterministic retry of a ``computing`` EO answer: no orchestrator, no model, no quota turn.

    Gating: a signed-in caller only (``eo_poll.caller_id``: X-User-Id from the Clerk session, plus the internal
    token when configured), then one poll per user per 2 s. Both are checked BEFORE any tool call, so a refused
    request starts no job. The ``team_id`` / ``league_id`` are the client's, exactly as in POST /ask: this route
    does not tie them to the user id. The league job still checks that the team is a member of the league.
    """
    raw_user = eo_poll.caller_id(request.headers)
    if raw_user is None:
        raise HTTPException(status_code=401, detail="Unauthorized")
    if not _EO_POLL_GATE.allow(hash_user_id(raw_user)):
        raise HTTPException(status_code=429, detail="Too Many Requests", headers={"Retry-After": "2"})
    if _bootstrap is None:
        raise HTTPException(status_code=503, detail="not ready")
    return eo_poll.poll(req.tool, req.team_id, req.league_id, _bootstrap, req.locale, req.league_name, req.gw)


class EoWarmRequest(BaseModel):
    """POST /eo/warm: the connected team and (optionally) the main league. Bounded ints only."""

    model_config = ConfigDict(extra="forbid")

    team_id: StrictInt = Field(gt=0, lt=eo_poll.MAX_ID)
    league_id: StrictInt | None = Field(default=None, gt=0, lt=eo_poll.MAX_ID)


EO_WARM_MIN_INTERVAL_S = 30.0
_EO_WARM_GATE = eo_poll.RateGate(EO_WARM_MIN_INTERVAL_S)


@app.post("/eo/warm")
def eo_warm_route(req: EoWarmRequest, request: Request) -> dict[str, Any]:
    """Start the EO jobs for a team (and league) before the first question: the chat calls this on team connect
    and on a main-league change. Same gating as POST /eo/poll (signed-in caller; the internal token when
    configured), then one call per user per 30 s, both checked before anything starts. The ids are the client's,
    as on /ask. Fire-and-forget: it only starts background jobs (see ``eo_warm``) and answers at once."""
    raw_user = eo_poll.caller_id(request.headers)
    if raw_user is None:
        raise HTTPException(status_code=401, detail="Unauthorized")
    user_key = hash_user_id(raw_user)
    if not _EO_WARM_GATE.allow(user_key):
        raise HTTPException(status_code=429, detail="Too Many Requests", headers={"Retry-After": "30"})
    if _bootstrap is None:
        raise HTTPException(status_code=503, detail="not ready")
    return {"started": eo_warm.warm(_bootstrap, req.team_id, req.league_id, user_key=user_key)}


def _warm_from_turn(request: Request, team_id: int | None, league_id: int | None) -> None:
    """The first turn that carries a team id warms its EO jobs (once per user per gameweek: ``eo_warm``'s memo).
    Signed-in callers only, like /eo/warm. Never raises, never waits."""
    if team_id is None or _bootstrap is None:
        return
    try:
        raw_user = eo_poll.caller_id(request.headers)
        if raw_user is not None:
            eo_warm.warm(_bootstrap, team_id, league_id, user_key=hash_user_id(raw_user))
    except Exception:  # noqa: BLE001
        _LOG.warning("eo warm from turn failed", exc_info=True)


def resolve_locale(request: Request, body: "AskRequest") -> Locale:
    """Resolve the locale for one turn. Language-track F0 boundary carrier.

    i18n S0 (F2): the body's ``locale`` field, when it is ``"es"`` or ``"en"``;
    otherwise ``DEFAULT_LOCALE``. ``Accept-Language`` is NOT consulted here --
    the first-visit default is the UI's job (one policy, ``resolveLocale``),
    and the choice reaches the backend as the explicit body field.
    """
    del request  # reserved: no header signal by design (see docstring).
    value = (body.locale or "").strip().lower()
    if value in ("es", "en"):
        return value  # type: ignore[return-value]
    return DEFAULT_LOCALE


def _note_locale_turn(locale: Locale, question: str) -> str:
    """Detect the question's language and count it against the locale (D1=B).

    Feeds ``/healthz`` ``locale`` and the audit line. Never raises: a detector
    problem must not cost the user a turn.
    """
    try:
        question_lang = detect_question_lang(question)
        locale_mismatch.record(locale, question_lang)
        return question_lang
    except Exception:  # noqa: BLE001
        _LOG.exception("question_lang detection failed")
        return "unknown"


def _quota_upgrade_text(quota_check: "QuotaCheck", locale: Locale = DEFAULT_LOCALE) -> str:
    """Build the quota-exceeded upgrade message.

    ``quota._upgrade_prompts`` builds both languages; this picks one by
    *locale* (i18n S0). Each falls back to its own language's literal.
    """
    if locale == "en":
        return quota_check.upgrade_prompt_en or "You've reached your usage limit. Please upgrade your plan."
    return quota_check.upgrade_prompt_es or "Has alcanzado tu límite de uso. Por favor actualiza tu plan."


def _is_deterministic_branch(ask_v2_dict: dict[str, Any]) -> bool:
    """Return True when the branch is a deterministic (LLM-free) turn.

    @resource and /prompt turns go through ask_v2() but burn zero LLM tokens.
    They are audited but NOT quota-gated (deterministic = free per plan).
    """
    branch = (ask_v2_dict.get("routing_trace") or {}).get("branch", "")
    return branch in ("resource", "prompt")


def _web_search_gate(requested: bool, tier: str, locale: str) -> "tuple[bool, str | None]":
    """The ONE rule for a turn's web toggle, shared by ``/ask`` and ``/session/{id}/ask``.

    Returns ``(enabled, gated_text)``. Not requested (absent or false) -> ``(False, None)``: web off.
    Requested by a tier without the feature -> ``(False, <upgrade text>)``: the caller answers
    ``feature_gated`` with no model call and no quota spend. Requested by an eligible tier ->
    ``(True, None)``.
    """
    if not requested:
        return False, None
    if tier not in WEB_SEARCH_TIERS:
        return False, (
            "Web search is a premium feature. "
            "Upgrade to Socio Junior or above on Patreon to turn it on."
            if locale == "en" else
            "La búsqueda web es una función premium. "
            "Sube a Socio Junior o superior en Patreon para activarla."
        )
    return True, None


@app.post("/ask", response_model=AskResponse)
def ask(req: AskRequest, request: Request) -> AskResponse:
    """Ask a FPL captaincy or player question.

    Always returns HTTP 200 with a ``FinalResponse``-compatible payload.
    The HTTP status code does not vary by intent outcome -- inspect
    ``supported`` and ``outcome`` in the response body instead.

    Parameters (JSON body)
    ----------------------
    question : str
        Your FPL question (e.g. ``"should I captain Haaland this week?"``).
    debug : bool, optional
        When ``True``, populate the ``debug`` blob with the routing_trace.
        Defaults to ``False``.

    Routing
    -------
    G1 (mcp-graduation): rewired through ``harness.ask_v2()`` and
    ``harness_adapter.to_ask_response()``.  ``AskResponse`` shape unchanged.
    G2 (session/ask parity fix): ``POST /session/{id}/ask`` still calls
    ``respond()`` for reference resolution and state tracking, but
    ``respond()`` now routes every plain-text session turn through this SAME
    ``ask_v2()`` too (see ``final_response._try_session_orchestration_response()``),
    regardless of which ``ask_v2()`` branch resolves it -- not just the
    ``"orchestrator"`` branch, which is what caused the bug this fixes (a
    raw deterministic-tool dump reaching session users on other branches).
    Two narrow cases still defer to the legacy dispatcher pipeline
    unchanged: an ``intent_hint``-tagged call (``ask_v2()`` has no
    ``intent_hint`` parameter) and a turn made while the orchestrator is
    administratively disabled. Neither applies to ordinary free-text chat
    questions, which is what production traffic (and the incident this
    fixes) consists of.

    intent_hint (deferred deprecation)
    -----------------------------------
    ``intent_hint`` is NOT accepted by ``ask_v2()``; its deprecation is deferred
    to a follow-on branch.  To preserve backward-compatible routing today we
    pre-apply the hint via ``dispatcher._try_route_with_hint``: if the hint
    produces a canonical question, we pass that rewritten text to ``ask_v2()``
    and inject ``classification_source="intent_hint"`` into the routing_trace so
    the adapter correctly sets ``route_source="intent_hint"``.  When the hint
    does not fire (invalid hint, unknown player), ``ask_v2()`` receives the
    original question unchanged.

    Phase P3.1 additions
    --------------------
    * Reads ``X-User-Id`` and ``X-User-Tier`` headers (defaults: ``"anonymous"``
      / ``"free"``).
    * Calls ``check_quota()`` before the LLM.  Deterministic (@resource, /prompt)
      turns bypass the gate and are never blocked.
    * Returns ``outcome="quota_exceeded"`` with a localized upgrade message when
      the gate fires (HTTP 200 — soft-fail, not a 4xx).
    * Calls ``record_turn()`` and ``write_audit_entry()`` after every turn.
    """
    # Deferred imports — avoid circulars at module load time.
    from fpl_grounded_assistant.harness import ask_v2 as _ask_v2  # noqa: PLC0415
    from fpl_grounded_assistant.harness_adapter import to_ask_response as _to_ask_response  # noqa: PLC0415

    if _bootstrap is None:
        raise HTTPException(status_code=503, detail="Bootstrap not initialised")

    # Phase P3.1: extract user context from headers.
    user_id, tier = _extract_user_context(request)

    # Language track F0: resolve once at the boundary, thread down.
    locale = resolve_locale(request, req)
    _question_lang = _note_locale_turn(locale, req.question)

    # ------------------------------------------------------------------
    # Premium web-search gate (tier allowlist + explicit opt-in).
    # Resolve eligibility BEFORE any LLM/tool work so a free-tier request can
    # never incur paid-search spend. When the user opted in but is not
    # entitled, short-circuit with a Spanish upgrade prompt and zero model
    # calls — mirrors the World Cup assistant's wc_server.py gate.
    # ------------------------------------------------------------------
    web_search_enabled, _web_gated_text = _web_search_gate(req.web_search_requested, tier, locale)
    if _web_gated_text is not None:
        return AskResponse(
            final_text=_web_gated_text,
            outcome="feature_gated",
            supported=False,
            intent="unsupported",
            review_passed=False,
            llm_used=False,
        )

    # ------------------------------------------------------------------
    # P3.f (F2 remediation): deterministic-prefix early-exit.
    # Questions starting with '@' (resource) or '/' (prompt) are
    # deterministic — they burn zero LLM tokens and are FREE per plan.
    # We detect this at the server boundary BEFORE calling check_quota
    # so quota-exhausted users can still use @resource and /prompt.
    # record_turn (tokens=0) and write_audit_entry still fire so usage
    # is observable, but we never block these turns.
    # ------------------------------------------------------------------
    _question_stripped = req.question.lstrip()
    _is_deterministic_prefix = req.selected_player_id is None and (
        _question_stripped.startswith("@") or _question_stripped.startswith("/")
    )

    # ------------------------------------------------------------------
    # Phase P3.1: pre-call quota gate.
    # Deterministic (@resource, /prompt) branches are checked AFTER the
    # ask_v2() call (we need the branch label).  For plain-text / unknown
    # routes we call check_quota BEFORE ask_v2 to avoid wasted LLM calls.
    # However, we can't know the branch before routing, so we do a
    # lightweight pre-check here and skip gating if the turn turns out
    # to be deterministic (audited anyway with zero tokens).
    # ------------------------------------------------------------------
    _quota_check = check_quota(user_id, tier) if not _is_deterministic_prefix else None

    # ------------------------------------------------------------------
    # intent_hint pre-processing (deferred deprecation — V2 contract).
    # ask_v2() has no intent_hint parameter; we resolve the canonical
    # question here so the routing ladder sees the right text, then
    # inject classification_source into the routing_trace post-call so
    # the adapter can set route_source correctly.
    # ------------------------------------------------------------------
    effective_question = req.question
    _hint_fired = False
    if req.intent_hint is not None:
        from fpl_grounded_assistant.dispatcher import _try_route_with_hint  # noqa: PLC0415
        _hint_result = _try_route_with_hint(req.question, req.intent_hint)
        if _hint_result is not None:
            _route_result, effective_question = _hint_result
            _hint_fired = True

    # ------------------------------------------------------------------
    # Phase P3.1: quota-exceeded soft-fail for non-deterministic turns.
    # We cannot tell the branch before calling ask_v2, so we apply the
    # quota gate speculatively here.  If the turn IS deterministic (zero
    # LLM tokens), record_turn is still called (with tokens=0) and the
    # audit entry captures the zero-cost turn.
    # ------------------------------------------------------------------
    if _quota_check is not None and not _quota_check.allowed:
        # Soft-fail: return a polite upgrade message.
        _upgrade_text = _quota_upgrade_text(_quota_check, locale)
        # Audit the quota-exceeded turn (no LLM was called).
        _quota_exceeded_entry = make_audit_entry(
            user_id=user_id,
            tier=tier,
            question=req.question,
            branch="quota_exceeded",
            outcome=OUTCOME_QUOTA_EXCEEDED,
            intent=None,
            tokens={},
            provider=None,   # i105: no LLM ran; nothing to attribute
            model=None,
            error_code="quota_exceeded",
            final_text=_upgrade_text,
        )
        try:
            write_audit_entry(_quota_exceeded_entry)
        except Exception as _exc:  # noqa: BLE001
            _LOG.exception("audit write failed: %s", _exc)  # P3.f F8: observable signal
        return AskResponse(
            final_text=_upgrade_text,
            outcome=OUTCOME_QUOTA_EXCEEDED,
            supported=False,
            intent="unsupported",
            review_passed=False,
            llm_used=False,
        )

    # ------------------------------------------------------------------
    # Core routing: ask_v2() → harness_adapter.to_ask_response(). A private,
    # request-local bootstrap copy lets deterministic chip advice know whether
    # availability was supplied; the adapter still owns the actual hard block.
    # ------------------------------------------------------------------
    _warm_from_turn(request, req.team_id, req.main_league_id)
    _turn_bootstrap = _bootstrap
    if req.squad_context is not None:
        _turn_bootstrap = dict(_bootstrap)
        _turn_bootstrap["_squad_context"] = dict(req.squad_context)
    if req.plan_state is not None:
        _turn_bootstrap = dict(_turn_bootstrap)
        _turn_bootstrap["_plan_state"] = req.plan_state
    if req.query_context is not None:                    # door v2: the spec of the card on screen
        _turn_bootstrap = dict(_turn_bootstrap)
        _turn_bootstrap["_query_context"] = dict(req.query_context)
    ask_v2_dict: dict[str, Any] = _ask_v2(
        effective_question,
        _turn_bootstrap,
        candidates_list=req.candidates_list,
        classifier_client=_classifier_client,  # Phase 4l
        web_search_enabled=web_search_enabled,
        selected_player_id=req.selected_player_id,
        locale=locale,
        team_id=req.team_id,  # i39: get_my_squad tool context
        league_id=req.main_league_id,  # get_league_eo tool context
        # Brief 0a: the question exactly as the user sent it; ``effective_question``
        # may be an intent_hint rewrite.
        raw_question=req.question,
    )

    # ------------------------------------------------------------------
    # intent_hint post-processing: inject classification_source into the
    # routing_trace so the adapter maps it to route_source="intent_hint".
    # We shallow-copy the dict so we never mutate harness internals.
    # ------------------------------------------------------------------
    if _hint_fired:
        routing_trace: dict[str, Any] = dict(ask_v2_dict.get("routing_trace") or {})
        routing_trace["classification_source"] = "intent_hint"
        ask_v2_dict = dict(ask_v2_dict)
        ask_v2_dict["routing_trace"] = routing_trace

    # ------------------------------------------------------------------
    # Phase P3.1: post-call accounting + audit.
    # record_turn() fires for ALL turns including deterministic ones
    # (tokens=0 for @resource / /prompt — they don't burn LLM quota).
    # ------------------------------------------------------------------
    _tokens: dict[str, int] = ask_v2_dict.get("tokens") or {}  # type: ignore[assignment]
    _total_tokens = _tokens.get("total", 0)
    _branch = (ask_v2_dict.get("routing_trace") or {}).get("branch", "unknown")
    _outcome = ask_v2_dict.get("outcome", "unknown")
    _intent  = ask_v2_dict.get("intent")
    # i105: provider/model are what the orchestrator RAN (harness projects
    # them off OrchestratorResult on both orchestrator branches); absent on
    # deterministic branches -> None. DEFAULT_PROVIDER is the presentation
    # layer's variable and said "gemini" on every prod line while the
    # orchestrator was running gpt-5.6-luna on openai.
    _provider = ask_v2_dict.get("orchestrator_provider")
    _model = ask_v2_dict.get("orchestrator_model")
    _final_text = ask_v2_dict.get("answer_text", "")

    # Quota accounting: deterministic turns count as 1 message but 0 tokens.
    try:
        _record_turn(user_id, _total_tokens, tier)
    except Exception as exc:  # noqa: BLE001
        _LOG.exception("quota record_turn failed for user=%s: %s", user_id, exc)

    # Build audit entry from ask_v2 output.
    _routing_trace = ask_v2_dict.get("routing_trace") or {}
    _tool_calls: list[dict] = tool_calls_from_ask_v2(ask_v2_dict)

    _audit_entry = make_audit_entry(
        user_id=user_id,
        tier=tier,
        question=req.question,
        branch=_branch,
        outcome=_outcome,
        intent=_intent,
        tool_calls=_tool_calls,
        # i80: both read off routing_trace, which the harness projects straight
        # from OrchestratorResult (harness._project_orchestrator_run). Absent
        # keys (no orchestrator run) read as not-retried / no verdict.
        evaluator_verdict=_routing_trace.get("evaluator_verdict"),
        retry_attempted=bool(_routing_trace.get("retry_attempted", False)),
        # i125(b): same routing_trace projection, never derived here.
        retry_delivery=_routing_trace.get("retry_delivery"),
        final_text=_final_text,
        tokens=_tokens,
        provider=_provider,
        model=_model,
        error_code=None,
        # i106: guard reason + the blocked raw text, off the same dict;
        # absent (deterministic branches) reads as None, never as "clean".
        final_text_guard_reason=ask_v2_dict.get("final_text_guard_reason"),
        guarded_raw_answer_text=ask_v2_dict.get("guarded_raw_answer_text"),
        card_prose_reason=ask_v2_dict.get("card_prose_reason"),
        card_prose_dropped_lines=ask_v2_dict.get("card_prose_dropped_lines"),
        card_prose_raw_answer_text=ask_v2_dict.get("card_prose_raw_answer_text"),
        # i116: present only when the Jev shadow ran on this turn.
        turn_id=_routing_trace.get("jev_shadow_turn_id"),
        query_preroute=_routing_trace.get("query_preroute"),
        locale=locale,
        question_lang=_question_lang,
        # Same routing_trace keys the harness stamps; absent -> None -> no key in the line.
        web_search_enabled=_routing_trace.get("web_search_enabled"),
        search_web_ran=_routing_trace.get("search_web_ran"),
        player_lookup_diverted=_routing_trace.get("player_lookup_diverted"),
    )
    try:
        write_audit_entry(_audit_entry)
    except Exception as _exc:  # noqa: BLE001
        _LOG.exception("audit write failed: %s", _exc)  # P3.f F8: observable signal

    return _to_ask_response(ask_v2_dict, req, _turn_bootstrap, locale=locale)  # i137: chip windows; i18n S3b: locale


@app.post("/session", response_model=CreateSessionResponse)
def create_session(req: CreateSessionRequest | None = None) -> CreateSessionResponse:
    """Create a new in-memory conversation session.

    Prunes expired sessions before creating a new entry.
    Returns HTTP 429 when the session cap (_SESSION_MAX_COUNT) is reached.
    Returns HTTP 503 when ``FPL_SESSION_ENABLED=false`` (operator kill-switch).

    Returns a session_id, creation timestamp, and the configured TTL so
    callers know when the session will expire if idle.

    P3.f (F1 remediation): set ``FPL_SESSION_ENABLED=false`` to disable all
    session endpoints.  Default is ``true`` for backwards compatibility.

    Optional JSON body (``CreateSessionRequest``) seeds the new session's
    initial state from a prior turn that happened over the stateless /ask
    endpoint before this session existed — see that model's docstring. An
    absent body, an empty ``{}``, or an explicit JSON ``null`` are all
    identical to today's contract: an empty-state session.
    """
    if os.environ.get("FPL_SESSION_ENABLED", "true").lower() in ("false", "0", "no"):
        raise HTTPException(
            status_code=503,
            detail="Session endpoints are disabled (FPL_SESSION_ENABLED=false). Use /ask instead.",
        )
    from fpl_grounded_assistant import ConversationSession, ConversationState  # noqa: PLC0415
    _prune_expired_sessions()
    if len(_sessions) >= _SESSION_MAX_COUNT:
        raise HTTPException(
            status_code=429,
            detail=f"Session cap reached ({_SESSION_MAX_COUNT}). Clear idle sessions and retry.",
        )
    now = time.time()
    session_id = str(uuid.uuid4())
    initial_state = (
        ConversationState(
            last_comparison=req.last_comparison,
            last_transfer=req.last_transfer,
            last_fixture_run_player=req.last_fixture_run_player,
            last_differential=req.last_differential,
            last_player_query=req.last_player_query,
        )
        if req is not None
        else ConversationState()
    )
    _sessions[session_id] = _SessionEntry(
        session=ConversationSession(state=initial_state),
        created_at=now,
        last_used_at=now,
    )
    return CreateSessionResponse(
        session_id=session_id,
        created_at=now,
        expires_after_seconds=_SESSION_TTL_SECONDS,
    )


@app.post("/session/{session_id}/ask", response_model=SessionAskResponse)
def session_ask(session_id: str, req: AskRequest, request: Request) -> SessionAskResponse:
    """Ask a question within a conversation session.

    Pronoun and reference follow-ups are resolved against previous turns
    in the same session.  Bootstrap is the same server-level bootstrap used
    by the stateless /ask endpoint.

    Parameters (JSON body)
    ----------------------
    question : str
        Your FPL question.
    debug : bool, optional
        When True, populate the debug bundle (same as /ask) plus resolver
        metadata.  rewritten_question is also populated at the top level
        when the resolver rewrote the question.  Defaults to False.

    HTTP status codes
    -----------------
    200   Turn processed.  Inspect supported/outcome in the response body.
    404   session_id not found or expired.
    422   Malformed request body.
    503   Bootstrap not initialised or sessions disabled (FPL_SESSION_ENABLED=false).

    Phase P3.1 additions
    --------------------
    * Reads ``X-User-Id`` and ``X-User-Tier`` headers (same as /ask).
    * Applies quota gate before session.respond().
    * Token observability: G2 (session/ask parity fix) routes plain-text
      session turns through ``ask_v2()`` regardless of branch, which
      surfaces real token counts for every turn that actually called an LLM
      (``entry.session.last_tokens``). A turn legitimately records 0 tokens
      when no LLM ran (a deterministic ladder match, or one of the two
      narrow cases -- intent_hint, orchestrator disabled -- that still defer
      to the legacy pipeline; see ``final_response._try_session_orchestration_response()``).

    P3.f remediation
    ----------------
    F1: LARGELY RESOLVED by G2 (session/ask parity fix) — session turns now
        route through ``ask_v2()`` for the common case (plain-text, orch
        enabled, no intent_hint) and surface real token counts there. The
        two narrow legacy-pipeline cases above can still record tokens=0
        while an LLM-free deterministic answer was given, which is correct,
        not the bug. The tokens==0 + is_orch_enabled() case below is retained as a
        regression signal (it should now only fire for legitimately
        zero-LLM-cost turns) rather than removed outright.
    F2: @resource and /prompt prefixes bypass check_quota (deterministic = free).
    F8: Audit write failures are logged via logger.exception instead of silently swallowed.
    """
    if os.environ.get("FPL_SESSION_ENABLED", "true").lower() in ("false", "0", "no"):
        raise HTTPException(
            status_code=503,
            detail="Session endpoints are disabled (FPL_SESSION_ENABLED=false). Use /ask instead.",
        )

    if _bootstrap is None:
        raise HTTPException(status_code=503, detail="Bootstrap not initialised")

    entry = _sessions.get(session_id)
    if entry is None:
        raise HTTPException(status_code=404, detail=f"Session not found: {session_id}")

    # Lazy TTL check — treat expired session the same as not found
    if _SESSION_TTL_SECONDS > 0 and time.time() - entry.last_used_at > _SESSION_TTL_SECONDS:
        del _sessions[session_id]
        raise HTTPException(status_code=404, detail=f"Session expired: {session_id}")

    # Phase P3.1: extract user context + apply quota gate (same enforcement as /ask).
    _sess_user_id, _sess_tier = _extract_user_context(request)

    # Language track F0: resolve once at the boundary, thread down.
    locale = resolve_locale(request, req)
    _question_lang = _note_locale_turn(locale, req.question)

    # The web toggle: the same rule, gated response and (no) quota spend as /ask. A deterministic player
    # pick (selected_player_id) is never a model turn: it is neither gated nor given the toggle.
    if req.selected_player_id is None:
        _sess_web_enabled, _sess_web_gated = _web_search_gate(req.web_search_requested, _sess_tier, locale)
        if _sess_web_gated is not None:
            return SessionAskResponse(
                session_id=session_id,
                final_text=_sess_web_gated,
                outcome="feature_gated",
                supported=False,
                intent="unsupported",
                review_passed=False,
                llm_used=False,
            )
    else:
        _sess_web_enabled = False

    # P3.f (F2 remediation): deterministic-prefix bypass (same as /ask boundary).
    _sess_question_stripped = req.question.lstrip()
    _sess_is_deterministic = req.selected_player_id is None and (
        _sess_question_stripped.startswith("@") or _sess_question_stripped.startswith("/")
    )
    _sess_quota = check_quota(_sess_user_id, _sess_tier) if not _sess_is_deterministic else None
    if _sess_quota is not None and not _sess_quota.allowed:
        _sess_upgrade_text = _quota_upgrade_text(_sess_quota, locale)
        _sess_quota_entry = make_audit_entry(
            user_id=_sess_user_id,
            tier=_sess_tier,
            question=req.question,
            branch="quota_exceeded",
            outcome=OUTCOME_QUOTA_EXCEEDED,
            intent=None,
            tokens={},
            provider=None,   # i105: no LLM ran; nothing to attribute
            model=None,
            error_code="quota_exceeded",
            final_text=_sess_upgrade_text,
        )
        try:
            write_audit_entry(_sess_quota_entry)
        except Exception as _exc:  # noqa: BLE001
            _LOG.exception("audit write failed: %s", _exc)  # P3.f F8: observable signal
        return SessionAskResponse(
            session_id=session_id,
            final_text=_sess_upgrade_text,
            outcome=OUTCOME_QUOTA_EXCEEDED,
            supported=False,
            intent="unsupported",
            review_passed=False,
            llm_used=False,
        )

    _warm_from_turn(request, req.team_id, req.main_league_id)
    _session_bootstrap = _bootstrap
    if req.team_id is not None:
        _session_bootstrap = dict(_bootstrap)
        _session_bootstrap["_my_team_id"] = req.team_id
    if req.main_league_id is not None:
        _session_bootstrap = dict(_session_bootstrap)
        _session_bootstrap["_my_league_id"] = req.main_league_id
    if req.query_context is not None:                    # door v2: the spec of the card on screen
        _session_bootstrap = dict(_session_bootstrap)
        _session_bootstrap["_query_context"] = dict(req.query_context)

    if req.selected_player_id is not None:
        r = entry.session.respond_to_selected_player_id(
            req.selected_player_id,
            _session_bootstrap,
            question_text=req.question,
            include_debug=req.debug,
            locale=locale,
        )
    else:
        r = entry.session.respond(
            req.question, _session_bootstrap,
            include_debug=req.debug,
            candidates_list=req.candidates_list,
            classifier_client=_classifier_client,  # Phase 4l
            squad_context=req.squad_context,        # Phase 8e1
            intent_hint=req.intent_hint,            # V2
            locale=locale,
            web_search_enabled=_sess_web_enabled,   # same rule as /ask (see _web_search_gate)
        )
    entry.last_used_at = time.time()

    # Phase P3.1 / P3.f (F1 remediation): post-call quota accounting + audit for session turns.
    # Grad-D D3-B: token count now surfaced via entry.session.last_tokens.
    if entry.session.last_tokens == 0 and is_orch_enabled() and req.selected_player_id is None:
        _LOG.warning(
            "session turn recorded with tokens=0 despite orch enabled — "
            "possible token surfacing failure for user=%s tier=%s",
            _sess_user_id, _sess_tier,
        )
    try:
        _record_turn(_sess_user_id, entry.session.last_tokens, _sess_tier)
    except Exception as exc:  # noqa: BLE001
        _LOG.exception("quota record_turn failed for session user=%s: %s", _sess_user_id, exc)
    # i80: audit from what ask_v2() produced on this turn (FinalResponse.
    # orchestration, kept verbatim by _try_session_orchestration_response),
    # never from literals. tokens={} / tool_calls=[] are written ONLY when the
    # turn did not go through ask_v2() at all (orchestrator disabled or the
    # intent_hint legacy pipeline), and then orchestration_absent=True says so
    # -- so "not measured" is never read as "measured zero".
    _sess_orch = r.orchestration
    if _sess_orch is None:
        _sess_tokens: dict[str, int] = {}
        _sess_tool_calls: list[dict] = []
        _sess_retry_attempted = False
        _sess_retry_delivery: str | None = None
        _sess_evaluator_verdict = None
        _sess_orchestration_absent = True
        _sess_provider: str | None = None
        _sess_model: str | None = None
        _sess_guard_reason: str | None = None
        _sess_guarded_raw: str | None = None
        _sess_turn_id: str | None = None
        _sess_prose: dict[str, Any] = {}
    else:
        _sess_prose = {
            "card_prose_reason": _sess_orch.get("card_prose_reason"),
            "card_prose_dropped_lines": _sess_orch.get("card_prose_dropped_lines"),
            "card_prose_raw_answer_text": _sess_orch.get("card_prose_raw_answer_text"),
        }
        _sess_trace = _sess_orch.get("routing_trace") or {}
        _sess_tokens = _sess_orch.get("tokens") or {}
        _sess_tool_calls = list(_sess_orch.get("tool_calls") or [])
        _sess_retry_attempted = bool(_sess_trace.get("retry_attempted", False))
        _sess_retry_delivery = _sess_trace.get("retry_delivery")  # i125(b)
        _sess_evaluator_verdict = _sess_trace.get("evaluator_verdict")
        _sess_orchestration_absent = False
        # i105: same source as /ask (the ask_v2 dict, via FinalResponse.
        # orchestration), never DEFAULT_PROVIDER.
        _sess_provider = _sess_orch.get("provider")
        _sess_model = _sess_orch.get("model")
        # i106: same two keys /ask reads, via FinalResponse.orchestration.
        _sess_guard_reason = _sess_orch.get("final_text_guard_reason")
        _sess_guarded_raw = _sess_orch.get("guarded_raw_answer_text")
        # i116: same routing_trace key /ask reads.
        _sess_turn_id = _sess_trace.get("jev_shadow_turn_id")
    _sess_audit_entry = make_audit_entry(
        user_id=_sess_user_id,
        tier=_sess_tier,
        question=req.question,
        branch="session",
        outcome=r.outcome,
        intent=r.intent,
        tool_calls=_sess_tool_calls,
        evaluator_verdict=_sess_evaluator_verdict,
        retry_attempted=_sess_retry_attempted,
        retry_delivery=_sess_retry_delivery,
        tokens=_sess_tokens,
        provider=_sess_provider,
        model=_sess_model,
        final_text=r.final_text,
        orchestration_absent=_sess_orchestration_absent,
        final_text_guard_reason=_sess_guard_reason,
        guarded_raw_answer_text=_sess_guarded_raw,
        **_sess_prose,
        turn_id=_sess_turn_id,
        query_preroute=((_sess_orch.get("routing_trace") or {}).get("query_preroute")
                        if _sess_orch is not None else None),
        locale=locale,
        question_lang=_question_lang,
        # Same routing_trace keys /ask projects; None (no key in the line) when ask_v2 did not run.
        web_search_enabled=(_sess_orch.get("routing_trace") or {}).get("web_search_enabled") if _sess_orch is not None else None,
        search_web_ran=(_sess_orch.get("routing_trace") or {}).get("search_web_ran") if _sess_orch is not None else None,
    )
    try:
        write_audit_entry(_sess_audit_entry)
    except Exception as _exc:  # noqa: BLE001
        _LOG.exception("audit write failed: %s", _exc)  # P3.f F8: observable signal

    debug_bundle: dict[str, Any] | None = None
    rewritten_question: str | None = None

    if req.debug and r.debug is not None:
        debug_bundle = {
            "response_text":         r.debug.response_text,
            "llm_text":              r.debug.llm_text,
            "violations":            list(r.debug.violations),
            "prompt_used":           r.debug.prompt_used,
            "model":                 r.debug.model,
            "classification_source": r.debug.classification_source,  # Phase 4l
        }
        # i36: the full routing_trace of the turn (synthesis_turn,
        # tool_call_count, retry_attempted, tool_sequence, ...) plus the
        # audit-shaped tokens/tool_calls -- the same dict the audit line was
        # written from. None for a turn that never went through ask_v2().
        if _sess_orch is not None:
            debug_bundle["routing_trace"] = _sess_orch.get("routing_trace")
            debug_bundle["selected_tool"] = _sess_orch.get("selected_tool")
            debug_bundle["tool_calls"]    = _sess_orch.get("tool_calls")
            debug_bundle["tokens"]        = _sess_orch.get("tokens")
        else:
            debug_bundle["routing_trace"] = None
            debug_bundle["orchestration_absent"] = True
        if r.debug.resolver is not None:
            rdbg = r.debug.resolver
            debug_bundle["resolver"] = {
                "resolver_used":       rdbg.resolver_used,
                "resolver_source":     rdbg.resolver_source,
                "resolver_confidence": rdbg.resolver_confidence,
                "rewritten_question":  rdbg.rewritten_question,
                "fallback_reason":     rdbg.fallback_reason,
            }
            if rdbg.resolver_used:
                rewritten_question = rdbg.rewritten_question

    sess_comp_bundle: dict[str, Any] | None = None
    if r.comparison is not None:
        sess_comp_bundle = _comparison_dict(r.comparison)

    sess_captain_bundle: dict[str, Any] | None = None
    if r.captain is not None:
        sess_captain_bundle = _captain_meta_dict(r.captain)

    sess_captain_ranking_list: list[dict[str, Any]] | None = None
    if r.captain_ranking is not None:
        sess_captain_ranking_list = _captain_ranking_list(r.captain_ranking)

    sess_sub_responses_list: list[dict[str, Any]] | None = None  # Phase 6c/6d
    if r.sub_responses is not None:
        sess_sub_responses_list = [_sub_response_dict(sr) for sr in r.sub_responses]

    sess_transfer_bundle: dict[str, Any] | None = None           # Phase 7a
    if r.transfer is not None:
        sess_transfer_bundle = _transfer_meta_dict(r.transfer)

    sess_chip_bundle: dict[str, Any] | None = None               # Phase 7b
    if r.chip is not None:
        sess_chip_bundle = _chip_meta_dict(r.chip)

    sess_fixture_run_bundle: dict[str, Any] | None = None        # Phase 7h
    if r.fixture_run is not None:
        sess_fixture_run_bundle = _fixture_run_meta_dict(r.fixture_run)

    sess_differential_bundle: dict[str, Any] | None = None      # Phase 7g
    if r.differential is not None:
        sess_differential_bundle = _differential_meta_dict(r.differential)

    from fpl_grounded_assistant.harness_adapter import _to_dict
    sess_evidence_list = _to_dict(r.evidence)

    sess_player_form_bundle: dict[str, Any] | None = None
    if r.player_form is not None:
        sess_player_form_bundle = _player_form_meta_dict(r.player_form)

    sess_injury_list_bundle: dict[str, Any] | None = None
    if r.injury_list is not None:
        sess_injury_list_bundle = _injury_list_meta_dict(r.injury_list)

    sess_price_changes_bundle: dict[str, Any] | None = None
    if r.price_changes is not None:
        sess_price_changes_bundle = _price_changes_meta_dict(r.price_changes)

    sess_team_calendar_bundle: dict[str, Any] | None = None
    if r.team_calendar is not None:
        sess_team_calendar_bundle = _team_calendar_meta_dict(r.team_calendar)

    sess_team_schedule_bundle: dict[str, Any] | None = None
    if r.team_schedule is not None:
        sess_team_schedule_bundle = _team_schedule_meta_dict(r.team_schedule)

    sess_pos_fixture_run_bundle: dict[str, Any] | None = None
    if r.position_fixture_run is not None:
        sess_pos_fixture_run_bundle = _position_fixture_run_meta_dict(r.position_fixture_run)

    return SessionAskResponse(
        session_id=session_id,
        final_text=r.final_text,
        outcome=r.outcome,
        supported=r.supported,
        intent=r.intent,
        review_passed=r.review_passed,
        llm_used=r.llm_used,
        rewritten_question=rewritten_question,
        debug=debug_bundle,
        comparison=sess_comp_bundle,
        captain=sess_captain_bundle,
        captain_ranking=sess_captain_ranking_list,
        pool_source=r.pool_source,
        pool_size=r.pool_size,
        synthesis_turn=r.synthesis_turn,
        presentation=r.presentation,
        squad_source=r.squad_source,
        squad_excluded=[
            {
                "player_id": entry.player_id,
                "web_name": entry.web_name,
                "status": entry.status,
                "reason": entry.reason,
            }
            for entry in (r.squad_excluded or ())
        ] if r.squad_source is not None else None,
        sub_responses=sess_sub_responses_list,
        transfer=sess_transfer_bundle,
        chip=sess_chip_bundle,
        fixture_run=sess_fixture_run_bundle,
        differential=sess_differential_bundle,
        evidence=sess_evidence_list,
        query=r.query,
        orch_outcome=r.orch_outcome,   # Orch-4c: audit
        degraded=r.degraded,           # Phase 2.6b: provider failed silently
        player_form=sess_player_form_bundle,
        injury_list=sess_injury_list_bundle,
        price_changes=sess_price_changes_bundle,
        team_calendar=sess_team_calendar_bundle,
        team_schedule=sess_team_schedule_bundle,
        position_fixture_run=sess_pos_fixture_run_bundle,
        transfer_suggestion=_transfer_suggestion_meta_dict(r.transfer_suggestion) if r.transfer_suggestion is not None else None,
        # i97: the same generic dataclass serializer POST /ask uses
        # (harness_adapter.to_ask_response), not a hand-written field list.
        # The hand list this replaced carried 6 fields per exploiter and none
        # of i85-i91's / i75's additions (team_filter, weakness_strength,
        # has_exploiters, club_source/club_note), so the session path served
        # a thinner card than /ask for the same DefensiveZonesMeta.
        zonal_opportunity=_to_dict(r.zonal_opportunity),  # T4b
        player_snapshot=_player_snapshot_meta_dict(r.player_snapshot) if r.player_snapshot is not None else None,  # single-player card
        player_zonal=_to_dict(r.player_zonal),  # focused zonal card
        team_card=r.team_card,                  # plain JSON, same as /ask
        team_chip=r.team_chip,
        shot_map=r.shot_map,                    # plain JSON, same as /ask
        generic_card=_generic_card_meta_dict(r.generic_card) if r.generic_card is not None else None,  # Track A
        suggestions=_suggestions_meta_list(r.suggestions) if r.suggestions is not None else None,  # Guided Comparison
        table_conclusions=r.table_conclusions,  # metric ranking's verdict (already plain JSON)
        web_search=r.web_search,                # same projection as /ask
        # i102: the calendar card, already built correctly on FinalResponse by
        # Track D / i93 (composed_primary_call) and never serialized here.
        fixture_outlook=_to_dict(r.fixture_outlook),
        # Phase 2.7d: routing audit fields
        route_source=r.route_source,
        classifier_confidence=r.classifier_confidence,
        route_conflict=r.route_conflict,
        # Phase 2.7f: clarification policy layer
        clarification_asked=r.clarification_asked,
    )


@app.delete("/session/{session_id}", response_model=ClearSessionResponse)
def clear_session(session_id: str) -> ClearSessionResponse:
    """Clear and remove a conversation session.

    After this call, the session_id is no longer valid.  Create a new session
    with POST /session to start fresh.

    HTTP status codes
    -----------------
    200   Session cleared successfully.
    404   session_id not found (or already expired and cleaned up).
    """
    if session_id not in _sessions:
        raise HTTPException(status_code=404, detail=f"Session not found: {session_id}")
    del _sessions[session_id]
    return ClearSessionResponse(status="cleared", session_id=session_id)


@app.get("/session/{session_id}", response_model=SessionInfoResponse)
def get_session(session_id: str) -> SessionInfoResponse:
    """Inspect metadata for an existing session.

    Returns creation/last-used timestamps and turn count.  Performs a lazy
    TTL check — expired sessions are removed and return 404.

    HTTP status codes
    -----------------
    200   Session found; metadata returned.
    404   session_id not found or expired.
    """
    entry = _sessions.get(session_id)
    if entry is None:
        raise HTTPException(status_code=404, detail=f"Session not found: {session_id}")

    if _SESSION_TTL_SECONDS > 0 and time.time() - entry.last_used_at > _SESSION_TTL_SECONDS:
        del _sessions[session_id]
        raise HTTPException(status_code=404, detail=f"Session expired: {session_id}")

    state = entry.session.state

    # Phase 5l: bounded audit snapshot from ConversationState
    last_intent: str | None = state.history[-1][1] if state.history else None
    last_comparison_dict: dict[str, Any] | None = None
    if state.last_comparison is not None:
        last_comparison_dict = {
            "player_a": state.last_comparison[0],
            "player_b": state.last_comparison[1],
        }
    # Phase 7f: transfer context snapshot
    last_transfer_dict: dict[str, Any] | None = None
    if state.last_transfer is not None:
        last_transfer_dict = {
            "player_out": state.last_transfer[0],
            "player_in":  state.last_transfer[1],
        }

    return SessionInfoResponse(
        session_id=session_id,
        created_at=entry.created_at,
        last_used_at=entry.last_used_at,
        turn_count=entry.session.turn_count,
        last_intent=last_intent,
        last_player=state.last_player_query,
        last_comparison=last_comparison_dict,
        last_resolver_source=state.last_resolver_source,
        last_transfer=last_transfer_dict,
        last_fixture_run_player=state.last_fixture_run_player,  # Phase 8d-i
        last_differential=state.last_differential,               # Phase 8d-ii
    )


# ---------------------------------------------------------------------------
# Direct execution
# ---------------------------------------------------------------------------

if __name__ == "__main__":
    import uvicorn
    uvicorn.run("fpl_server:app", host="127.0.0.1", port=8000, reload=False)
