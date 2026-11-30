"""
fpl_grounded_assistant.final_response
======================================
Unified final-response policy layer.

Phase 3c: Unified final response policy.

This module is the outermost caller-facing surface of the fpl-grounded-assistant
stack.  It encapsulates the full pipeline and exposes a single ``FinalResponse``
object that makes the final-response policy explicit and unambiguous.

Stack layers (innermost to outermost)
--------------------------------------
::

    respond()
      └── ask_llm_safe()           ← review gate (Phase 3b)
            └── ask_llm()          ← LLM presentation (Phase 3a)
                  └── adapt()      ← deterministic adapter (Phase 2m)
                        └── dispatch()   ← typed dispatcher (Phase 2k/2l)
                              └── ask()  ← grounded harness (Phase 1h)

Final-response policy
---------------------
``final_text`` is always ``review.safe_text``:

* LLM called, review passed → ``final_text = llm_text``   (``llm_used=True``)
* LLM not called (fallback) → ``final_text = response_text``  (``llm_used=False``)
* LLM called, review failed → ``final_text = response_text``  (``llm_used=False``)

This single rule eliminates ambiguity for callers — they always get the safest
available text without inspecting internal review state.

Caller-facing vs debug-facing
------------------------------
``FinalResponse`` exposes six caller-facing fields::

    final_text    — the text to show the user
    outcome       — OUTCOME_* constant for routing decisions
    supported     — intent within scope (True) or not (False)
    intent        — INTENT_* constant for logging and analytics
    review_passed — did LLM text pass parity checks?
    llm_used      — is final_text LLM-generated (and accepted)?

And one optional debug bundle::

    debug — FinalResponseDebug | None

The debug bundle is ``None`` by default.  Callers may opt in with
``include_debug=True`` to get internal fields (``llm_text``, ``response_text``,
``violations``, ``prompt_used``, ``model``) for diagnostics and regression
testing.  These fields are explicitly **not** part of the caller-facing contract.

``llm_used`` semantics
-----------------------
``llm_used=True`` means exactly: an actual Anthropic API call was made AND the
returned text passed the deterministic parity review.  When ``llm_used=False``
the deterministic ``response_text`` is surfaced, which is always safe regardless
of reason (no API key, API error, review failure, etc.).

Intentionally deferred
-----------------------
* Multi-turn conversation memory
* Pronoun resolution
* Combined intents
* UI integration
* Model-based review (Phase 3b established deterministic-only review)
* Streaming responses
"""
from __future__ import annotations

import logging
from dataclasses import dataclass, field, replace
from typing import Any

from football_data_contract import (
    EvidenceDirection,
    EvidenceItem,
    SignalBasis,
    SubjectType,
)

from . import telemetry as _telemetry  # Phase 2.7g: in-process telemetry (never raises)
from .locale_types import Locale, DEFAULT_LOCALE
from .query_contract import project as project_query
from .news_es import news_label  # i151c
from .dispatcher import OUTCOME_OK, OUTCOME_NEEDS_CLARIFICATION, INTENT_COMPARE_PLAYERS, INTENT_CAPTAIN_SCORE, INTENT_RANK_CANDIDATES, INTENT_MULTI_INTENT, INTENT_TRANSFER_ADVICE, INTENT_CHIP_ADVICE, INTENT_PLAYER_FIXTURE_RUN, INTENT_DIFFERENTIAL_PICKS, INTENT_PLAYER_FORM, INTENT_INJURY_LIST, INTENT_PRICE_CHANGES, INTENT_TEAM_FIXTURE_CALENDAR, INTENT_TEAM_SCHEDULE, INTENT_POSITION_FIXTURE_RUN, INTENT_TRANSFER_SUGGESTION, INTENT_FIXTURE_OUTLOOK, INTENT_ZONAL_OPPORTUNITY, INTENT_PLAYER_SNAPSHOT, INTENT_PLAYER_ZONAL_OUTLOOK, INTENT_TEAM_CARD, INTENT_TEAM_SHOT_MAP  # noqa: F401 — re-exported
from .dispatcher import _TOOL_TO_INTENT, INTENT_UNSUPPORTED  # _orch_result_to_final_response: tool->intent map
from .multi_intent import detect_multi_intent
from .generic_card import GenericCardMeta, build_generic_card  # Track A: additive generic card
from .comparison_stats import StatComparisonMeta, stat_comparison_from_dict  # additive stat table
from .suggestions import Suggestion, build_suggestions  # Guided Comparison: tappable suggestions
from .llm_layer import DEFAULT_MODEL
from .llm_review import ask_llm_safe
from .orchestrator import (  # _orch_result_to_final_response: result type + OK constant
    OrchestratorResult,
    OUTCOME_OK as ORCH_OUTCOME_OK,
)


# ---------------------------------------------------------------------------
# Captain score metadata bundle  (Phase 5n)
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class CaptainScoreMeta:
    """Structured captain score output for programmatic access.

    Populated on ``FinalResponse`` when ``intent == captain_score`` and
    ``outcome == ok``.  ``None`` for all other turns.

    All values are taken directly from the deterministic backend output
    (``tool_get_captain_score``); nothing is computed in this layer.

    Attributes
    ----------
    web_name:
        Player display name (e.g. ``"Haaland"``).
    team_short:
        Short team name (e.g. ``"MCI"``).
    captain_score:
        Deterministic captain score (0–100 range, unrounded from engine).
    tier:
        Tier classification: ``"safe"``, ``"upside"``, ``"differential"``,
        ``"avoid"``, or ``"low_confidence"``.
    role_bonus:
        Numeric role contribution from set-piece involvement
        (e.g. ``5.0`` for penalty taker, ``0.0`` for no role).
    set_piece_notes:
        Tuple of role-key strings (e.g. ``("penalty_taker_1",)``).
        Empty tuple when no set-piece role is recorded.
    owned:
        Whether the player belongs to the connected user's squad.
    """

    web_name:        str
    team_short:      str
    captain_score:   float
    tier:            str
    role_bonus:      float
    set_piece_notes: tuple[str, ...]


# ---------------------------------------------------------------------------
# Ranked captain candidate metadata  (Phase 5p)
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class RankedCaptainEntry:
    """One entry in a ranked captain candidates list.

    Populated as elements of ``FinalResponse.captain_ranking`` when
    ``intent == rank_candidates`` and ``outcome == ok``.

    All values come directly from the deterministic ``tool_rank_captain_candidates``
    output; nothing is computed in this layer.

    Attributes
    ----------
    rank:
        1-based rank position by captain_score descending.
    web_name:
        Player display name (e.g. ``"Salah"``).
    team_short:
        Short team name (e.g. ``"LIV"``).
    captain_score:
        Deterministic captain score for this player.
    tier:
        Tier classification: ``"safe"``, ``"upside"``, ``"differential"``,
        ``"avoid"``, or ``"low_confidence"``.
    role_bonus:
        Numeric role contribution from set-piece involvement.
    set_piece_notes:
        Tuple of role-key strings (e.g. ``("penalty_taker_1",)``).
        Empty tuple when no set-piece role is recorded.
    player_id:
        FPL element id, so a presented list can name its rows.
    position:
        ``"GKP"``, ``"DEF"``, ``"MID"`` or ``"FWD"``. The pool is no longer
        filtered by position, so without this a keeper is indistinguishable
        from a forward.
    selected_by_percent:
        Share of managers who own the player, or ``None`` when the bootstrap
        did not carry a usable figure.
    penalties_order:
        Penalty-taking order (1 = first choice), or ``None``. Shown beside the
        score as its own axis; it is not a term in the score.
    minutes_context:
        Minutes played and available, starts, participation and the reason it
        degraded when it did. Shown so a reader can see why a score sits where
        it does instead of inferring it.
    """

    rank:            int
    web_name:        str
    team_short:      str
    captain_score:   float
    tier:            str
    role_bonus:      float
    set_piece_notes: tuple[str, ...]
    owned:           bool = False
    player_id:       "int | None" = None
    position:        str = ""
    selected_by_percent: "float | None" = None
    penalties_order: "int | None" = None
    minutes_context: "dict[str, Any] | None" = None


@dataclass(frozen=True)
class SquadExcludedEntry:
    """Owned player omitted from captain ranking, with an explicit reason."""

    player_id: int
    web_name:  str
    status:    str
    reason:    str


# ---------------------------------------------------------------------------
# Transfer advice metadata bundle  (Phase 7a)
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class TransferMeta:
    """Structured transfer advice output for programmatic access.

    Populated on ``FinalResponse`` when ``intent == transfer_advice`` and
    ``outcome == ok``.  ``None`` for all other turns.

    All values are taken directly from the deterministic backend output
    (``get_transfer_advice``); nothing is computed in this layer.

    Attributes
    ----------
    player_out:
        Web name of the player being sold (e.g. ``"Saka"``).
    player_in:
        Web name of the player being bought (e.g. ``"Salah"``).
    recommendation:
        Transfer recommendation: ``"transfer_in"`` (score_delta > 5.0),
        ``"marginal_transfer_in"`` (0 < delta ≤ 5.0), or
        ``"hold"`` (delta ≤ 0).
    score_delta:
        Deterministic captain score difference: ``captain_score_in − captain_score_out``.
        Positive when player_in scores higher; negative when player_out is better.
    price_delta:
        Cost difference in tenths of £: ``now_cost_in − now_cost_out``.
        Positive when player_in is more expensive.  Informational only; does
        not affect the recommendation.
    reasons:
        Tuple of deterministic advantage phrases for player_in
        (e.g. ``("stronger form (9.5 vs 8.0)", "easier fixture (FDR 2 vs 4)")``).
        Empty tuple when no single signal clears its threshold, or when the
        recommendation is ``"hold"`` and player_in has no clear edge.
    """

    player_out:        str
    player_in:         str
    recommendation:    str
    score_delta:       float
    price_delta:       int
    reasons:           tuple[str, ...]
    budget_constraint: bool = False  # Phase 8e1: True when price_delta > squad_context.itb
    hit_warning:       bool = False  # Phase 8e2: True when free_transfers==1 AND recommendation==marginal_transfer_in


# ---------------------------------------------------------------------------
# Chip advice metadata bundle  (Phase 7b)
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class ChipAdviceMeta:
    """Structured chip advice output for programmatic access.

    Populated on ``FinalResponse`` when ``intent == chip_advice`` and
    ``outcome == ok``.  ``None`` for all other turns.

    All values are taken directly from the deterministic backend output
    (``get_chip_advice``); nothing is computed in this layer.

    Attributes
    ----------
    chip:
        The FPL chip name: ``"triple_captain"``, ``"wildcard"``,
        ``"bench_boost"``, or ``"free_hit"``.
    recommendation:
        Conditions assessment: ``"conditions_favorable"``,
        ``"conditions_marginal"``, ``"conditions_unfavorable"``, or
        ``"missing_context"`` (when required data is unavailable,
        e.g. free_hit without DGW/BGW detection).
    gw:
        Evaluated gameweek number.  This is the current gameweek when no
        explicit gameweek was requested.  ``None`` when it could not be
        determined from bootstrap.
    signal_value:
        Chip-specific deterministic numeric signal used to derive the
        recommendation:

        * ``triple_captain`` — the requested player's captain score, or the
          top available MID/FWD score when no player was requested
          (e.g. ``83.5``).
        * ``wildcard`` — current gameweek number as a float
          (e.g. ``22.0``).
        * ``bench_boost`` — average FDR for the top 10 outfield
          players (e.g. ``2.4``).
        * ``free_hit`` — number of DGW/BGW affected teams (float), or
          ``0.0`` for normal gameweek.  ``None`` when team_fixtures
          data is unavailable (safe fallback).

        ``None`` when the signal could not be computed.
    signal_label:
        Human-readable description of ``signal_value`` so callers
        can display it without chip-specific branching
        (e.g. ``"top captain score"``, ``"current gameweek"``,
        ``"average FDR (top 10)"``).
        ``None`` when ``signal_value`` is ``None``.
    top_player:
        Best available captain in the evaluated pool, when applicable.
    evaluated_player:
        Explicit triple-captain target, when one was requested.
    evaluated_factors / top_factors:
        Plain-language minutes and penalty facts about each named player, as
        their own axis beside the score rather than a term inside it. Phrased
        by ``captain_factors`` so the card, the deterministic text and the
        model's prose cannot describe one player three different ways. Empty
        outside ``triple_captain``, and never populated for ``free_hit``,
        whose recommendation stays ``missing_context``.
    risk_note:
        That the triple captain multiplies the downside as well as the upside.
        ``None`` for every other chip.
    """

    chip:             str
    recommendation:   str
    gw:               "int | None"
    signal_value:     "float | None"
    signal_label:     "str | None"
    top_player:       "str | None" = None
    evaluated_player: "str | None" = None
    chip_unavailable: bool = False  # Phase 8e1: True when chip not in squad_context.chips_remaining
    evaluated_factors: "tuple[str, ...]" = ()
    top_factors:       "tuple[str, ...]" = ()
    risk_note:         "str | None" = None


# ---------------------------------------------------------------------------
# Fixture run metadata  (Phase 7h)
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class FixtureEntry:
    """A single fixture in a player's upcoming fixture run.

    Attributes
    ----------
    gameweek:
        FPL gameweek number (e.g. ``28``).
    opponent_short:
        3-char opponent team abbreviation (e.g. ``"ARS"``).
    is_home:
        ``True`` when the player's team plays at home.
    difficulty:
        FDR 1-5 from the player's team perspective (1=easy, 5=hard).
    """

    gameweek:       int
    opponent_short: str
    is_home:        bool
    difficulty:     int


@dataclass(frozen=True)
class TeamFDRContext:
    """Team FDR summary for a player fixture run.  Phase 2.6f.

    Nested inside ``FixtureRunMeta`` when the player's team fixture data is
    available.  ``None`` when fixtures is empty or data is absent.
    """
    avg_fdr:          float
    difficulty_label: str   # "easy" | "moderate" | "hard"
    gw_from:          int
    gw_to:            int


@dataclass(frozen=True)
class FixtureRunMeta:
    """Structured fixture run output for programmatic access.

    Populated on ``FinalResponse`` when ``intent == player_fixture_run`` and
    ``outcome == ok``.  ``None`` for all other turns.

    All values are taken directly from the deterministic backend output
    (``get_player_fixture_run``); nothing is computed in this layer.

    Attributes
    ----------
    web_name:
        Player display name (e.g. ``"Haaland"``).
    team_short:
        Short team name (e.g. ``"MCI"``).
    position:
        FPL position string: ``"FWD"``, ``"MID"``, ``"DEF"``, or ``"GKP"``.
    horizon:
        Number of fixtures returned (may be < 5 if fewer remain in bootstrap).
    current_gameweek:
        GW number at the time of the query.  ``None`` if not determinable.
    fixtures:
        Tuple of :class:`FixtureEntry` objects ordered by gameweek ascending.
        Contains only fixtures at or after ``current_gameweek``.
    """

    web_name:         str
    team_short:       str
    position:         str
    horizon:          int
    current_gameweek: "int | None"
    fixtures:         tuple[FixtureEntry, ...]
    # Phase 2.6f: team FDR enrichment (None when fixture list is empty)
    team_fdr_context: "TeamFDRContext | None" = field(default=None)


# ---------------------------------------------------------------------------
# Fixture outlook metadata  (Track D / FI4 — two-axis ticker + run detection)
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class FixtureOutlookCell:
    """One fixture within a gameweek (two in a DGW)."""
    opponent_short: str
    is_home:        bool
    band:           int     # 1=easiest … 5=hardest, on the meta's axis


@dataclass(frozen=True)
class FixtureOutlookGW:
    """One gameweek column for a team in the ticker."""
    gameweek: int
    band:     "int | None"  # None = blank GW
    klass:    str           # good | bad | neutral | blank
    is_dgw:   bool
    is_bgw:   bool
    fixtures: tuple[FixtureOutlookCell, ...]


@dataclass(frozen=True)
class FixtureOutlookRun:
    """A detected good/bad run (≥3 consecutive GWs)."""
    type:      str          # good | bad
    start_gw:  int
    end_gw:    int
    length:    int
    intensity: str          # strong | mild


@dataclass(frozen=True)
class TeamOutlook:
    """One team's row in the ticker: per-GW series + runs + verdict."""
    team_short: str
    team_name:  str
    axis:       str         # attack | defence
    avg_band:   "float | None"
    verdict:    str
    series:     tuple[FixtureOutlookGW, ...]
    runs:       tuple[FixtureOutlookRun, ...]


@dataclass(frozen=True)
class FixtureOutlookMeta:
    """Structured two-axis fixture outlook for the ticker card.

    Populated on ``FinalResponse`` when ``intent == fixture_outlook`` and
    ``outcome == ok``.  Normalises both tool shapes (all-teams grid and
    single-team) into a ``teams`` tuple.  All values come straight from
    ``get_fixture_outlook``; nothing is computed in this layer.
    """
    axis:             str          # attack | defence
    horizon:          int
    current_gameweek: "int | None"
    teams:            tuple[TeamOutlook, ...]
    #: The fixture-cell answer's team zonal question(s) (fixture_cell_zonal.py); () = no link.
    zonal_links:      "tuple[ZonalLink, ...]" = ()


@dataclass(frozen=True)
class ZonalLink:
    """A link to the team zonal question: ``label`` names the destination, ``send_text`` is sent on tap."""
    label:     str
    send_text: str


# ---------------------------------------------------------------------------
# Differential picks metadata  (Phase 7g)
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class DifferentialEntry:
    """One entry in a differential picks result.

    Attributes
    ----------
    rank:
        1-based rank position by ``position_score`` descending
        (Phase 8a1).
    web_name:
        Player display name (e.g. ``"Palmer"``).
    team_short:
        Short team name (e.g. ``"CHE"``).
    position:
        FPL position string: ``"FWD"``, ``"MID"``, ``"DEF"``, or ``"GKP"``.
    captain_score:
        Canonical deterministic captain score.  Preserved for auditability.
    position_score:
        Position-aware heuristic evaluation score (Phase 8a1, Layer 2).
        Used for ranking.  Equal to ``captain_score`` for MID/FWD players
        (same weight profile as canonical formula).  Operationally
        comparable across positions; not a calibrated prediction.
    ownership:
        ``selected_by_percent`` as a float (e.g. ``1.0``).
    now_cost:
        Current price in tenths of £ (e.g. ``75`` = £7.5m).
    """

    rank:            int
    web_name:        str
    team_short:      str
    position:        str
    captain_score:   float   # Layer 1 canonical — preserved for auditability
    position_score:  float   # Layer 2 heuristic — ranking signal
    ownership:       float
    now_cost:        int
    is_home:         bool | None  # Phase 8b: True=home, False=away, None=unknown


@dataclass(frozen=True)
class DifferentialPicksMeta:
    """Structured differential picks output for programmatic access.

    Populated on ``FinalResponse`` when ``intent == differential_picks`` and
    ``outcome == ok``.  ``None`` for all other turns.

    All values are taken directly from the deterministic backend output
    (``get_differential_picks``); nothing is computed in this layer.

    Attributes
    ----------
    ownership_threshold:
        Ownership percentage ceiling used for filtering (default 15.0).
    top_n:
        Number of picks returned (may be < 5 if fewer eligible players exist).
    picks:
        Tuple of :class:`DifferentialEntry` objects ordered by
        ``position_score`` descending (Phase 8a1; rank 1 = highest).
    """

    ownership_threshold: float
    top_n:               int
    picks:               tuple[DifferentialEntry, ...]


# ---------------------------------------------------------------------------
# Defensive zones metadata  (T4b — zonal-opportunity card)
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class DataProvenance:
    """Which season the zonal answer's data is from, and whether it is live (i74).

    ``season`` is read out of the tactical store's own ``_tactical_latest.json``
    pointer — never from the season constant used to *locate* that store, which
    could not disagree with it. ``live_season`` comes from
    ``derive_live_season(bootstrap)``, so ``status`` can actually be
    ``stale_season``. ``label`` is the ready-to-render Spanish stamp; the card
    and the text renderers both show it so they cannot drift apart.
    """
    season:       str | None
    season_label: str | None
    live_season:  str | None
    is_current:   bool
    #: current | aged | stale_season | thin | unverified | unknown
    status:       str
    label:        str
    ingested_at:  str | None
    n_matches:    int | None
    n_shots:      int | None


@dataclass(frozen=True)
class ZoneCell:
    """One in-box lateral cell of the Defensive Zones pitch view.

    ``lateral`` is the attacker/opportunity frame (``left`` / ``central`` /
    ``right`` = the flank you attack down; flank-mirror fix 2026-07-09 —
    verdict, zones and card all speak this one frame, no defender flip).
    ``opportunity_level`` ∈ ``opp`` / ``warm`` / ``cool`` drives the card's
    turquoise/amber/grey coding.
    """
    lateral:           str
    pct_over_avg:      float
    opportunity_level: str


@dataclass(frozen=True)
class Exploiter:
    """One row of the card's "Quién lo explota" zone-fit table.

    ``position`` is ``""`` when the best-effort FPL name-join missed
    (fragile — same family as the _resolve_team alias bug); the player is
    still listed. ``fit_score`` is the engine's 0–10 zone-fit heuristic,
    relative within this answer only.
    """
    rank:       int
    web_name:   str
    team_short: str
    position:   str
    zone:       str
    fit_score:  float | None  #: None on a thin row: too few shots to score
    #: i87: the evidence behind the score. ``sample`` is ``thin`` when the
    #: player has fewer than MIN_ZONE_SHOTS shots in the ranked zone.
    #: Defaulted so pre-i87 fixtures/serialisers still build.
    n_shots:    int | None = None
    zone_share: float | None = None
    sample:     str | None = None
    #: i88: shots struck in the ranked zone, the set-piece share of that
    #: zone's xG, and ``origin`` ∈ open_play / set_piece / mixed -- so a
    #: centre-back ranked on corner headers is labelled as such.
    zone_shots:      int | None = None
    set_piece_share: float | None = None
    origin:          str | None = None
    #: i90: which fixture earns this row a place under fixture-derived
    #: scope (attacker perspective -- already inverted from the callback's
    #: weak-team perspective). ``None`` outside that scope.
    gameweek: int | None = None
    is_home:  bool | None = None
    #: i75: ``team_short`` is the player's CURRENT club (live bootstrap) when
    #: the tool's exact name match reached him, else the club the tactical
    #: store last saw him shoot for. ``club_source`` says which
    #: (``"bootstrap"`` / ``"store"``); ``club_note`` carries "antes en BUR"
    #: when the two disagree, ``None`` otherwise. Both default to ``None`` so
    #: pre-i75 payloads (no such keys) still project.
    club_source: str | None = None
    club_note:   str | None = None
    #: The licensed lineups' role (``player_signals.position_fact``), only when it is not his FPL line.
    played_position: "dict[str, Any] | None" = None


@dataclass(frozen=True)
class FixtureWindow:
    """i90: the gameweek range a fixture-derived scope was read from."""
    from_gw: int
    to_gw:   int
    horizon: int


@dataclass(frozen=True)
class ScopedFixture:
    """i90: one row of ``TeamFilter.fixtures`` -- who plays the opponent,
    which gameweek, and from which side (attacker perspective)."""
    gameweek: int
    team:     str
    is_home:  bool


@dataclass(frozen=True)
class TeamFilter:
    """i85–i87: how the exploiter table was scoped, when it was.

    ``source`` is ``explicit`` when the model passed ``team`` and
    ``inferred`` when the handler recovered it from the user's question.
    ``matched`` is ``None`` when the requested team resolved to nothing in
    the tactical store -- the table is then empty, NOT unfiltered.
    ``min_shots`` / ``zone_share_threshold`` are the gates actually applied
    (team-scoped answers rank the whole team, so these are far looser than
    the league-wide defaults).
    """
    requested:            str | None
    matched:              str | None
    source:               str | None
    min_shots:            int | None = None
    zone_share_threshold: float | None = None
    #: i89: the scope may be several teams. ``requested``/``matched`` above
    #: are the joined display strings; these are the parts.
    requested_teams:      tuple[str, ...] = ()
    matched_teams:        tuple[str, ...] = ()
    unmatched_teams:      tuple[str, ...] = ()
    #: i90: present only when the scope was derived from the fixture
    #: calendar (``source == "fixtures"``). ``requested``/``requested_teams``
    #: stay empty/None there -- nobody named these teams, the system did.
    fixture_window:       "FixtureWindow | None" = None
    fixtures:             tuple[ScopedFixture, ...] = ()
    scheduled_opponents:  tuple[str, ...] = ()
    candidates_per_team:  "dict[str, int] | None" = None


@dataclass(frozen=True)
class ZonalLevel:
    """How much the team on a zonal card concedes: every shot, per match. Rank 1 = concedes most."""
    xga_per_game:   float
    league_avg:     float
    rank:           int
    teams:          int
    matches:        int
    above_average:  bool
    rank_text:      str
    line:           str
    #: From FPL's scores over the same matches; None when any of them is not found.
    goals_per_game: "float | None" = None


@dataclass(frozen=True)
class DefensiveZonesMeta:
    """Structured zonal-opportunity output for the Defensive Zones card (T4b).

    Populated on ``FinalResponse`` when ``intent == zonal_opportunity`` and
    ``outcome == ok``.  ``None`` for all other turns.  All values come from
    the ``get_zonal_opportunity`` tool output (engine + wrapper enrichment);
    ``ai_active`` is fixed ``True`` because this intent only arrives via the
    LLM-orchestrated path. Opportunity/suitability signal only — never
    buy/sell.
    """
    opponent:             str
    weakness_label:       str
    verdict:              str
    zones:                tuple[ZoneCell, ...]      # exactly the 3 in-box laterals
    exploiters:           tuple[Exploiter, ...]
    penalty_xga_per_game: float
    ai_active:            bool
    #: i74 season stamp. Defaulted so pre-i74 fixtures/serialisers still build.
    data_provenance:      "DataProvenance | None" = None
    #: i85–i87: present only when the table was scoped to one team; ``None``
    #: on the league-wide answer, so pre-i85 payloads are byte-identical.
    team_filter:          "TeamFilter | None" = None
    #: i89: clear | marginal | none -- how strong the top weak zone is. A
    #: marginal read must not be served with a strong read's framing.
    weakness_strength:    str | None = None
    #: i91: ``False`` for a get_zonal_weakness-sourced turn (pure "zonas
    #: débiles de X", no players asked about) -- the card must then render
    #: the pitch WITHOUT the exploiter table or its "no matching players"
    #: empty state, since nobody asked and none were looked for. ``True``
    #: (the default, matching every payload before i91) for a
    #: get_zonal_opportunity-sourced turn, where an empty `exploiters` is a
    #: real, meaningful "zero players fit" result worth showing.
    has_exploiters:        bool = True
    #: The 3 edge-of-box cells (left / central / right, same shape as
    #: ``zones``) so the pitch draws every zone the headline can name.
    #: Empty on payloads predating it -- the card then draws the box only.
    frontal_zones:         tuple[ZoneCell, ...] = ()
    #: Null on payloads without it (older ones).
    level:                 "ZonalLevel | None" = None
    #: What the «Encaje» column means, in the backend's words; None when the card has no table.
    fit_legend:            "str | None" = None


# ---------------------------------------------------------------------------
# Player form metadata  (Phase 2.6d Story 2.1)
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class PlayerFormEntry:
    """One gameweek row in a player's form history."""
    gameweek:     int
    minutes:      int
    goals_scored: int
    assists:      int
    bonus:        int
    total_points: int


@dataclass(frozen=True)
class PlayerFormMeta:
    """Structured player form output for programmatic access.

    Populated on ``FinalResponse`` when ``intent == player_form`` and
    ``outcome == ok``.  ``None`` for all other turns.
    """
    web_name:   str
    team_short: str
    position:   str
    n_games:    int
    history:    tuple[PlayerFormEntry, ...]


# ---------------------------------------------------------------------------
# Player snapshot metadata  (single-player grounding-payload card)
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class PlayerZonalZone:
    """One zone where the player concentrates their non-penalty xG.

    ``share`` is a 0-1 FRACTION of the player's non-penalty xG (chips do not
    sum to 1: shots outside every zone count toward the total only). The UI
    converts to a percentage, once, at display time.
    """
    zone:  str
    share: float


@dataclass(frozen=True)
class PlayerZonalMatch:
    """A zone where the rival concedes above the league average AND the
    player concentrates xG (``player_share`` is a 0-1 fraction)."""
    zone:         str
    delta_vs_avg: float
    player_share: float


@dataclass(frozen=True)
class PlayerZonalFixture:
    """One PENDING match in the window. ``status`` is ``favorable`` |
    ``neutral`` | ``no_data`` (the rival is absent from the store: NOT neutral)."""
    gameweek:       int
    fixture_id:     int | None
    opponent:       str
    opponent_short: str
    is_home:        bool
    status:         str
    matches:        tuple[PlayerZonalMatch, ...]
    #: How much the rival concedes ("concede 1.55 xG por partido, 8.º más alto"); None when it is not in the store.
    level_text:     "str | None" = None


@dataclass(frozen=True)
class PlayerZonalOutlookMeta:
    """Bloque 10: zonal profile of the snapshot player vs the pending matches
    of the next 3 gameweeks. Nested in ``PlayerSnapshotMeta.zonal``; ``None``
    there means the section is omitted (no profile, no usable calendar, any
    failure) and the card is otherwise unchanged.

    Calendar contract: the window starts at the first gameweek in which the
    player's CURRENT team has a pending match (``started`` false in the
    official fixture list, joined from ``bootstrap["_gw_fixtures"]`` or one
    cached ``/fixtures/`` read) and spans that gameweek plus the next two.
    In-play and finished matches are excluded; double gameweeks list both
    matches; a blank gameweek simply has no rows.
    """
    zones:           tuple[PlayerZonalZone, ...]
    gw_from:         int
    gw_to:           int
    fixtures:        tuple[PlayerZonalFixture, ...]
    #: favorable | neutral | no_data -- ``no_data`` = availability, not "no standout"
    verdict_kind:    str
    verdict:         str
    data_provenance: "DataProvenance | None" = None


#: Conclusion keys the UI words (see player_conclusions); anything else is dropped at extraction.
PLAYER_CONCLUSION_KEYS: frozenset[str] = frozenset({
    "availability", "points_attack", "points_defence", "points_clean_sheets", "position", "set_pieces", "starts",
    "zonal",
})


@dataclass(frozen=True)
class PlayerConclusion:
    """One line of the verdict above the player card: a key the UI words, its
    label params, and optional "top N %" evidence. Never a rendered string."""
    key:      str
    params:   "dict[str, Any]"
    evidence: "dict[str, Any] | None" = None


@dataclass(frozen=True)
class PlayerSignal:
    """One pill at the foot of the player card (player_signals.py).

    One per emitted verdict line with a deeper card. ``kind`` picks the icon
    (``position`` | ``zone``); ``label`` names the destination («Posición»);
    ``send_text`` is the question the UI sends, verbatim, on tap.
    """
    kind:      str
    label:     str
    send_text: str


@dataclass(frozen=True)
class PlayerSnapshotMeta:
    """Structured single-player snapshot output for the player detail card.

    Populated on ``FinalResponse`` when ``intent == player_snapshot`` and
    ``outcome == ok``.  ``None`` for all other turns. It is produced by
    deterministic typed lookups, stable-id wizard choices,
    and orchestrator calls to ``get_player_snapshot``. Fields mirror
    ``find_players._build_match_dict()``'s grounding payload exactly
    (``match_rank`` omitted — meaningless for a single-answer "ok" result).
    """
    id:                             int
    web_name:                       str
    team_short:                     str
    position:                       str
    minutes_played_season:          int
    status:                         str
    news:                           str
    news_added:                     str | None
    chance_of_playing_this_round:   int | None
    form:                           float
    total_points:                   int
    points_per_game:                float
    expected_goals:                 float
    expected_assists:                float
    expected_goal_involvements:      float
    expected_goals_conceded:         float
    ict_index:                       float
    influence:                       float
    creativity:                      float
    threat:                          float
    saves:                           int
    yellow_cards:                    int
    red_cards:                       int
    expected_goals_per_90:           float
    expected_assists_per_90:         float
    expected_goal_involvements_per_90: float
    ict_index_per_90:                float
    defensive_contribution:          int
    defensive_contribution_per_90:   float
    now_cost:                        int
    selected_by_percent:             float
    transfers_in_event:              int
    transfers_out_event:             int
    penalties_order:                 int | None
    direct_freekicks_order:          int | None
    corners_and_indirect_freekicks_order: int | None
    # Next-N fixture strip (reuses get_player_fixture_run — see FixtureEntry/
    # TeamFDRContext above, Phase 7h). Empty tuple / None when the player's
    # team isn't covered by bootstrap["team_fixtures"] (missing_context).
    fixtures:                        tuple[FixtureEntry, ...]
    team_fdr_context:                TeamFDRContext | None
    #: Bloque 10: zonal profile vs pending matches; None = section omitted.
    zonal:                           "PlayerZonalOutlookMeta | None" = None
    #: i151: ``status`` in the catalogue's Spanish for the card badge. ``status``
    #: itself stays the English code the UI keys its tone/visibility logic on;
    #: an unmapped value passes through unchanged (visible, not blank).
    status_label:                    str = ""
    #: i151c: ``news`` in Spanish when it matches a known FPL template (see
    #: news_es); otherwise the original English ``news``, untouched.
    news_label:                      str = ""
    #: The fixture strip's outlook axis from the role he was listed to start in
    #: ("attack" / "defence"); None = the UI's FPL fallback (DEF/GKP defence).
    strip_axis:                      str | None = None
    #: The verdict: 0-3 conclusions the card doesn't show, priority order; () = no block.
    conclusions:                     "tuple[PlayerConclusion, ...]" = ()
    #: Player-card signals (player_signals.py), display order, max 3. Empty
    #: tuple = no pill row; the card is unchanged.
    signals:                         "tuple[PlayerSignal, ...]" = ()


@dataclass(frozen=True)
class PlayerZonalCardMeta:
    """The card of a focused zonal question (get_player_zonal_outlook): a short
    header plus the snapshot card's «Zonas» block, same shape."""
    id:         int
    web_name:   str
    team_short: str
    position:   str
    zonal:      PlayerZonalOutlookMeta
    #: Only the «Zonas» section's closing link (kind ``zone``), when it applies.
    signals:    "tuple[PlayerSignal, ...]" = ()
    #: The player's stored shots as dots ({x, y, xg, outcome}, store frame). Empty = no toggle.
    shots:      "tuple[dict[str, Any], ...]" = ()


# ---------------------------------------------------------------------------
# Injury list metadata  (Phase 2.6d Story 2.3)
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class InjuryEntry:
    """One player in an injury/doubt list."""
    web_name:         str
    team_short:       str
    position:         str
    status_label:     str
    chance_of_playing: "int | None" = field(default=None)  # doubtful only
    # Track A: deterministic availability context from the bootstrap element.
    # ``news`` is the free-text FPL note (may be empty); ``news_added`` is an
    # ISO-8601 string or None.  Never LLM-sourced.
    news:             str            = field(default="")
    news_added:       "str | None"   = field(default=None)


@dataclass(frozen=True)
class InjuryListMeta:
    """Structured injury list output for programmatic access.

    Populated on ``FinalResponse`` when ``intent == injury_list`` and
    ``outcome == ok``.  ``None`` for all other turns.
    """
    injured:  tuple[InjuryEntry, ...]
    doubtful: tuple[InjuryEntry, ...]
    other:    tuple[InjuryEntry, ...]
    total:    int


# ---------------------------------------------------------------------------
# Price changes metadata  (Phase 2.6d Story 2.4)
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class PriceChangeEntry:
    """One player in a price-change list."""
    web_name:          str
    team_short:        str
    position:          str
    now_cost:          int
    now_cost_m:        float
    cost_change_event: int
    cost_change_start: int


@dataclass(frozen=True)
class PriceChangesMeta:
    """Structured price changes output for programmatic access.

    Populated on ``FinalResponse`` when ``intent == price_changes`` and
    ``outcome == ok``.  ``None`` for all other turns.
    """
    risers:  tuple[PriceChangeEntry, ...]
    fallers: tuple[PriceChangeEntry, ...]


# ---------------------------------------------------------------------------
# Team fixture calendar metadata  (Phase 2.6e)
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class TeamCalendarFixture:
    """One fixture in a team's calendar entry."""
    gameweek:       int
    opponent_short: str
    is_home:        bool
    difficulty:     int


@dataclass(frozen=True)
class TeamCalendarEntry:
    """One team in a ranked fixture calendar result."""
    rank:          int
    team_short:    str
    team_name:     str
    fixture_count: int
    avg_fdr:       float
    total_fdr:     int
    fixtures:      tuple[TeamCalendarFixture, ...]
    # Phase 2.6e.2: DGW/BGW labels
    has_dgw:       bool                  = field(default=False)
    has_bgw:       bool                  = field(default=False)
    dgw_gameweeks: tuple[int, ...]       = field(default=())
    bgw_gameweeks: tuple[int, ...]       = field(default=())


@dataclass(frozen=True)
class TeamFixtureCalendarMeta:
    """Structured team fixture calendar output for programmatic access.

    Populated on ``FinalResponse`` when ``intent == team_fixture_calendar``
    and ``outcome == ok``.  ``None`` for all other turns.
    """
    mode:             str   # "easiest" | "hardest"
    horizon:          int
    current_gameweek: "int | None"
    top_n:            int
    teams:            tuple[TeamCalendarEntry, ...]


@dataclass(frozen=True)
class TeamScheduleMeta:
    """Structured single-team fixture schedule output.  Phase 2.6e.3.

    Populated on ``FinalResponse`` when ``intent == team_schedule``
    and ``outcome == ok``.  ``None`` for all other turns.
    """
    team_short:       str
    team_name:        str
    horizon:          int
    current_gameweek: "int | None"
    fixture_count:    int
    avg_fdr:          float
    total_fdr:        int
    fixtures:         tuple[TeamCalendarFixture, ...]
    has_dgw:          bool               = field(default=False)
    has_bgw:          bool               = field(default=False)
    dgw_gameweeks:    tuple[int, ...]    = field(default=())
    bgw_gameweeks:    tuple[int, ...]    = field(default=())


@dataclass(frozen=True)
class PositionFixtureRunMeta:
    """Structured position-filtered fixture calendar output.  Phase 2.6e.4.

    Populated on ``FinalResponse`` when ``intent == position_fixture_run``
    and ``outcome == ok``.  ``None`` for all other turns.
    """
    position:         str
    position_label:   str
    mode:             str
    horizon:          int
    current_gameweek: "int | None"
    top_n:            int
    teams:            tuple[TeamCalendarEntry, ...]


# ---------------------------------------------------------------------------
# ---------------------------------------------------------------------------
# Transfer suggestion metadata  (Phase 2.6h)
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class TransferSuggestionEntry:
    """One pick in a transfer suggestion result."""
    rank:             int
    web_name:         str
    team_short:       str
    position:         str
    now_cost:         int
    now_cost_m:       float
    form:             float
    avg_fdr:          float
    difficulty_label: str
    composite_score:  float
    ownership:        float


@dataclass(frozen=True)
class TransferSuggestionMeta:
    """Structured transfer suggestion output.  Phase 2.6h/2.6i.

    Populated on ``FinalResponse`` when ``intent == transfer_suggestion``
    and ``outcome == ok``.  ``None`` for all other turns.
    """
    position:         str   # canonical FPL code or "ALL"
    position_label:   str
    team_short:       "str | None"   # Phase 2.6i: None when no club filter
    team_name:        "str | None"   # Phase 2.6i: None when no club filter
    max_price:        "float | None"
    horizon:          int
    top_n:            int
    picks:            tuple[TransferSuggestionEntry, ...]


# ---------------------------------------------------------------------------
# Per-player context bundle  (Phase 5i)
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class ComparisonPlayerContext:
    """Bounded per-player context for a comparison turn.

    Exposed on ``ComparisonMeta.player_a`` and ``ComparisonMeta.player_b``
    when ``intent == compare_players`` and ``outcome == ok``.

    Fields are a strict subset of the deterministic comparison payload —
    no values are computed here; all come from ``compare_players()`` raw
    output.

    Attributes
    ----------
    web_name:
        Player display name (e.g. ``"Haaland"``).
    position:
        FPL position string: ``"FWD"``, ``"MID"``, ``"DEF"``, or ``"GKP"``.
    captain_score:
        Canonical deterministic captain score (form 40% / fixture 30% /
        xGI/90 20% / minutes 10%).  Layer 1, preserved for auditability.
    position_score:
        Position-aware heuristic evaluation score (Phase 8a1, Layer 2).
        Uses position-specific weight profiles over shared normalised
        components.  Equal to ``captain_score`` for MID/FWD players
        (same weight profile as canonical formula).  Operationally
        comparable across positions; not a calibrated prediction.
    is_home:
        ``True`` if the player's team plays at home this GW, ``False`` if
        away, ``None`` if venue is unknown (no team_fixtures data available).
        Phase 8b.
    effective_fdr:
        Home/away adjusted fixture difficulty rating (1.0–5.0, float).
        Home teams receive ``raw_fdr − 0.5``; away teams ``raw_fdr + 0.5``,
        clamped to [1.0, 5.0].  Used by Layer 2 (``position_score``).
        Layer 1 (``captain_score``) always uses the raw integer FDR.
        Phase 8b.
    role_bonus:
        Numeric role contribution to captain score from set-piece involvement
        (e.g. ``5.0`` for penalty taker, ``0.5`` for secondary free-kick
        taker, ``0.0`` for no set-piece role).
    set_piece_notes:
        Tuple of role-key strings that describe the player's set-piece
        involvement (e.g. ``("penalty_taker_1",)``).  Empty tuple when no
        set-piece role is recorded.
    """

    web_name:        str
    position:        str
    captain_score:   float                # Layer 1 canonical — preserved for auditability
    position_score:  float                # Layer 2 heuristic — ranking signal
    is_home:         bool | None          # Phase 8b: True=home, False=away, None=unknown
    effective_fdr:   float                # Phase 8b: home/away adjusted FDR (1.0–5.0)
    role_bonus:      float
    set_piece_notes: tuple[str, ...]


# ---------------------------------------------------------------------------
# Comparison metadata bundle  (Phase 5g / 5i)
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class ComparisonMeta:
    """Structured comparison output for programmatic access.

    Populated on ``FinalResponse`` when ``intent == compare_players`` and
    ``outcome == ok``.  ``None`` for all other turns.

    Attributes
    ----------
    winner:
        Display name of the winning player, or ``None`` when the two players
        are tied on captain score.
    margin:
        Absolute difference between the two captain scores.  Zero on a tie.
    label:
        Categorical margin label — one of ``"narrow"``, ``"moderate"``, or
        ``"clear"`` (Phase 5d thresholds).
    reasons:
        Tuple of deterministic advantage phrases explaining why the winner
        scored higher (e.g. ``"stronger form (9.5 vs 8.0)"``).
        Empty tuple when no single factor clears the advantage threshold or
        when the comparison is tied.
    player_a:
        Bounded per-player context for the first comparison player (Phase 5i).
        ``None`` only on legacy construction without this field.
    player_b:
        Bounded per-player context for the second comparison player (Phase 5i).
        ``None`` only on legacy construction without this field.
    stat_comparison:
        Additive, position-conditional raw-stat table rendered BELOW the
        verdict — v1/first-pass, not a stable contract like the fields above.
        ``None`` when no comparable rows exist. Never influences
        winner/margin/label/reasons.
    """

    winner:  str | None
    margin:  float
    label:   str
    reasons: tuple[str, ...]
    player_a: "ComparisonPlayerContext | None" = field(default=None)  # Phase 5i
    player_b: "ComparisonPlayerContext | None" = field(default=None)  # Phase 5i
    stat_comparison: "StatComparisonMeta | None" = field(default=None)  # v1, additive


# ---------------------------------------------------------------------------
# Resolver debug bundle (Phase 4g)
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class ResolverDebug:
    """Resolver-path metadata for debugging reference resolution.

    Only populated when ``ConversationSession.respond()`` is called with
    ``include_debug=True``.  Always ``None`` in the debug bundle for direct
    ``respond()`` calls (no session context available).

    Attributes
    ----------
    resolver_used:
        Whether a resolver (LLM or deterministic) actually changed the question.
        ``True`` when ``resolver_source`` is not ``"none"``.
    resolver_source:
        Which resolver path was taken:
        ``"comparison_followup"``     — Phase 5c deterministic comparison follow-up rewrite
        ``"comparison_followup_llm"`` — Phase 5f LLM comparison follow-up rewrite
        ``"llm"``                     — Phase 4f LLM reference resolution (confidence >= threshold)
        ``"fallback_regex"``          — Phase 4e deterministic pronoun substitution used
        ``"none"``                    — No resolver ran; original question used unchanged
    resolver_confidence:
        LLM-reported confidence (0.0-1.0) when ``resolver_source == "llm"``.
        ``None`` for non-LLM paths.
    rewritten_question:
        The canonical English question sent to the deterministic backend.
        Equals the original question when ``resolver_used=False``.
    fallback_reason:
        Why the LLM resolver was not used (if applicable):
        ``"llm_unavailable"`` — no client, LLM error, or parse failure
        ``"low_confidence"``  — LLM returned but confidence < threshold
        ``None``              — LLM was used (no fallback) or no resolution needed
    """
    resolver_used:       bool
    resolver_source:     str
    resolver_confidence: float | None
    rewritten_question:  str
    fallback_reason:     str | None


# ---------------------------------------------------------------------------
# Debug bundle
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class FinalResponseDebug:
    """Internal fields for debugging and regression testing.

    Only populated when ``respond()`` is called with ``include_debug=True``.
    Not intended for production caller consumption.

    Attributes
    ----------
    llm_text:
        The raw text returned by the LLM (or the deterministic fallback when
        ``llm_called=False``).  May differ from ``FinalResponse.final_text``
        when the review rejected it.
    response_text:
        The deterministic backend text (``adapter_response.response_text``).
        Always the ultimate safety net — identical to ``final_text`` whenever
        ``FinalResponse.llm_used=False``.
    violations:
        Tuple of violation strings from the review layer.  Empty when the
        review passed.
    prompt_used:
        The user-turn prompt that was (or would have been) sent to the LLM.
        Useful for diagnosing unexpected LLM behaviour.
    model:
        The Anthropic model identifier, or ``"none"`` when the deterministic
        fallback was used.
    resolver:
        Optional resolver debug bundle (Phase 4g).  Populated only when
        ``ConversationSession.respond()`` is used with ``include_debug=True``.
        Always ``None`` for direct stateless ``respond()`` calls.
    classification_source:
        How intent was determined (Phase 4k).  ``None`` when deterministic
        ``route()`` succeeded directly.  ``"llm_classifier"`` when the LLM
        classifier produced the canonical question that unlocked routing.
        Always ``None`` when ``include_debug=False``.
    """
    llm_text:              str
    response_text:         str
    violations:            tuple[str, ...]
    prompt_used:           str
    model:                 str
    resolver:              ResolverDebug | None = field(default=None)
    classification_source: str | None           = field(default=None)  # Phase 4k


# ---------------------------------------------------------------------------
# Caller-facing response
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class FinalResponse:
    """The canonical caller-facing output of a single ``respond()`` call.

    Attributes
    ----------
    final_text:
        The text to surface to the user.  Guaranteed non-empty.  Policy:
        equals ``llm_text`` when ``llm_used=True``; equals ``response_text``
        (deterministic ground truth) when ``llm_used=False``.
    outcome:
        The ``OUTCOME_*`` constant from the grounded backend.  Use for
        routing decisions: e.g. distinguish ``OUTCOME_OK`` vs.
        ``OUTCOME_NOT_FOUND`` vs. ``OUTCOME_UNSUPPORTED_INTENT``.
    supported:
        Whether the intent was within the supported scope of the dispatcher.
        ``True`` for all outcomes except ``OUTCOME_UNSUPPORTED_INTENT``.
    intent:
        The ``INTENT_*`` constant from the grounded backend.  Useful for
        logging, analytics, and debugging routing decisions.
    review_passed:
        Whether the LLM text passed the deterministic parity review.  When
        ``False``, ``final_text`` contains the deterministic fallback.
    llm_used:
        Whether LLM-generated text appears in ``final_text``.
        ``True`` iff ``llm_called=True`` AND ``review_passed=True``.
        When ``False``, ``final_text`` is purely deterministic.
    debug:
        Optional internal debug bundle.  ``None`` by default; populated when
        ``respond()`` is called with ``include_debug=True``.
    comparison:
        Structured comparison output (Phase 5g).  Populated when
        ``intent == compare_players`` and ``outcome == ok``; ``None``
        otherwise.  Provides programmatic access to ``winner``,
        ``margin``, ``label``, and ``reasons`` without parsing
        ``final_text``.
    captain:
        Structured captain score output (Phase 5n).  Populated when
        ``intent == captain_score`` and ``outcome == ok``; ``None``
        otherwise.  Provides programmatic access to ``web_name``,
        ``team_short``, ``captain_score``, ``tier``, ``role_bonus``,
        and ``set_piece_notes`` without parsing ``final_text``.
    captain_ranking:
        Structured ranked candidates output (Phase 5p).  Populated when
        ``intent == rank_candidates`` and ``outcome == ok``; ``None``
        otherwise.  A tuple of :class:`RankedCaptainEntry` objects ordered
        by ``rank`` (1 = highest captain score).  Contains only successfully
        scored candidates — failed entries are omitted.
    pool_source:
        Captain-ranking provenance: ``caller`` when the model supplied the
        candidates, or ``derived`` when the deterministic bootstrap pool was
        used. ``None`` outside successful captain rankings.
    pool_size:
        Number of candidates before the derived-pool output cap. ``None``
        outside successful captain rankings.
    synthesis_turn:
        ``True`` when the model wrote ``final_text`` itself, ``False`` when it
        is a deterministic render of the tool output, ``None`` when unknown.
        A render is a copy of the card in words, so a client that shows both
        would print the same answer twice.
    orchestration:
        i80/i36: the ``ask_v2()`` observability of a session turn --
        ``routing_trace``, ``tokens``, ``selected_tool`` and ``tool_calls``
        exactly as produced -- or ``None`` when the turn did not go through
        ``ask_v2()``. Read by ``/session/{id}/ask`` for the audit line and
        the ``debug=true`` bundle.
    presentation:
        Which entries each shown list names — ``owned_top``, ``global_top``,
        and a hipster pick per list with its reason when there isn't one. A
        view over the full ranking, never a cap on it. ``None`` outside
        successful captain rankings.
    squad_source:
        Captain-ranking squad context: ``connected``, ``not_connected``, or
        ``unavailable``. ``None`` outside successful captain rankings.
    squad_excluded:
        Owned players excluded from captain consideration by availability.
    sub_responses:
        Tuple of per-sub-intent ``FinalResponse`` objects (Phase 6c).
        Populated when ``intent == multi_intent``; ``None`` for all
        single-intent turns.  Each entry holds the full ``FinalResponse``
        for one independently-resolved sub-question, including its own
        ``final_text``, ``outcome``, ``intent``, and structured metadata.
        Debug bundles inside sub-responses are always ``None`` in Phase 6c.
    transfer:
        Structured transfer advice output (Phase 7a).  Populated when
        ``intent == transfer_advice`` and ``outcome == ok``; ``None``
        otherwise.  Provides programmatic access to ``player_out``,
        ``player_in``, ``recommendation``, ``score_delta``, ``price_delta``,
        and ``reasons`` without parsing ``final_text``.
    chip:
        Structured chip advice output (Phase 7b).  Populated when
        ``intent == chip_advice`` and ``outcome == ok``; ``None``
        otherwise.  Provides programmatic access to ``chip``,
        ``recommendation``, ``gw``, ``signal_value``, and
        ``signal_label`` without parsing ``final_text``.
    fixture_run:
        Structured fixture run output (Phase 7h).  Populated when
        ``intent == player_fixture_run`` and ``outcome == ok``; ``None``
        otherwise.  Provides programmatic access to ``web_name``,
        ``team_short``, ``position``, ``horizon``, ``current_gameweek``,
        and ``fixtures`` without parsing ``final_text``.
    differential:
        Structured differential picks output (Phase 7g).  Populated when
        ``intent == differential_picks`` and ``outcome == ok``; ``None``
        otherwise.  Provides programmatic access to ``ownership_threshold``,
        ``top_n``, and ``picks`` (tuple of :class:`DifferentialEntry`)
        without parsing ``final_text``.
    evidence:
        Optional immutable provider-neutral evidence items (FI-7a).  ``None``
        preserves the pre-FI-7a response shape.  When present, the tuple is
        carried unchanged to serialization; assembly, ordering, and truncation
        are deferred to later FI-7 slices.
    orch_outcome:
        Orchestration audit field (Orch-4c).  Captures the outcome of the
        LLM-orchestration attempt when ``FPL_ORCH_ENABLED`` is ON.
        Absence/presence semantics:

        * ``None``   — orchestration was not attempted (flag OFF, or
          multi-intent turn which bypasses the gate).
        * ``"ok"``   — orchestration succeeded; ``final_text`` and all
          structured metadata came from the orch path.
        * Any other ORCH_OUTCOME_* string — orchestration was attempted but
          returned a non-OK outcome; the deterministic path ran and is
          authoritative for ``final_text``, ``outcome``, and all metadata.

        This field is independent of ``outcome``: ``outcome`` always reflects
        the deterministic dispatcher result; ``orch_outcome`` reflects only
        the orchestrator gate result.
    degraded:
        ``True`` when an LLM presentation call was attempted, failed due to
        a provider error, and the response silently fell back to the
        deterministic text (Phase 2.6b Story 1.3).  ``False`` when:

        * the deterministic path ran without an LLM attempt (no client),
        * the LLM call succeeded (``llm_used=True``), or
        * the LLM review rejected the text (``review_passed=False``).

        Use this to surface a muted "proveedor no disponible" notice in the UI
        so users know they received a deterministic-only response due to a
        transient provider outage rather than by design.
    """
    final_text:      str
    outcome:         str
    supported:       bool
    intent:          str
    review_passed:   bool
    llm_used:        bool
    debug:           FinalResponseDebug | None
    comparison:      ComparisonMeta | None                 = field(default=None)  # Phase 5g
    captain:         CaptainScoreMeta | None               = field(default=None)  # Phase 5n
    captain_ranking: tuple[RankedCaptainEntry, ...] | None = field(default=None)  # Phase 5p
    pool_source:     "str | None"                          = field(default=None)
    pool_size:       "int | None"                          = field(default=None)
    synthesis_turn:  "bool | None"                         = field(default=None)
    presentation:    "dict[str, Any] | None"               = field(default=None)
    squad_source:    "str | None"                          = field(default=None)
    squad_excluded:  "tuple[SquadExcludedEntry, ...] | None" = field(default=None)
    sub_responses:   "tuple[FinalResponse, ...] | None"    = field(default=None)  # Phase 6c
    transfer:        "TransferMeta | None"                 = field(default=None)  # Phase 7a
    chip:            "ChipAdviceMeta | None"               = field(default=None)  # Phase 7b
    fixture_run:     "FixtureRunMeta | None"               = field(default=None)  # Phase 7h
    differential:    "DifferentialPicksMeta | None"        = field(default=None)  # Phase 7g
    orch_outcome:    "str | None"                          = field(default=None)  # Orch-4c
    degraded:        bool                                  = field(default=False)  # Phase 2.6b Story 1.3
    player_form:     "PlayerFormMeta | None"               = field(default=None)  # Phase 2.6d
    injury_list:     "InjuryListMeta | None"               = field(default=None)  # Phase 2.6d
    price_changes:   "PriceChangesMeta | None"             = field(default=None)  # Phase 2.6d
    team_calendar:   "TeamFixtureCalendarMeta | None"      = field(default=None)  # Phase 2.6e
    team_schedule:   "TeamScheduleMeta | None"             = field(default=None)  # Phase 2.6e.3
    position_fixture_run: "PositionFixtureRunMeta | None"  = field(default=None)  # Phase 2.6e.4
    transfer_suggestion:  "TransferSuggestionMeta | None"  = field(default=None)  # Phase 2.6h
    fixture_outlook:      "FixtureOutlookMeta | None"      = field(default=None)  # Track D / FI4
    zonal_opportunity:    "DefensiveZonesMeta | None"      = field(default=None)  # T4b
    player_snapshot:      "PlayerSnapshotMeta | None"      = field(default=None)  # single-player card
    player_zonal:         "PlayerZonalCardMeta | None"     = field(default=None)  # focused zonal card
    # A bare club name's card (the POST /card body), and the club offered when a player of that name won.
    team_card:            "dict[str, Any] | None"          = field(default=None)
    shot_map:             "dict[str, Any] | None"          = field(default=None)
    team_chip:            "dict[str, Any] | None"          = field(default=None)
    # Phase 2.7d: routing audit fields (additive, safe defaults)
    route_source:          "str | None"                    = field(default=None)   # which routing stage decided
    classifier_confidence: "float | None"                  = field(default=None)   # LLM classifier confidence when attempted
    route_conflict:        bool                            = field(default=False)  # True when deterministic and LLM disagree
    # Phase 2.7f: clarification policy layer (additive, safe default)
    clarification_asked:   bool                            = field(default=False)  # True when outcome==needs_clarification
    total_tokens:           int                             = field(default=0)        # Grad-D
    # Track A: additive renderable generic card composed only from deterministic
    # metadata (never LLM text).  Populated for composer-backed plain-text
    # intents on OK turns; None otherwise.
    generic_card:           "GenericCardMeta | None"        = field(default=None)
    # Guided Comparison flow: additive tappable suggestions attached only when
    # outcome==needs_clarification AND intent==compare_players (deterministic,
    # never LLM).  None on OK outcomes and all other intents.
    suggestions:            "tuple[Suggestion, ...] | None"  = field(default=None)
    # A metric ranking's verdict (table_conclusions): 0-3 {key, params,
    # evidence} dicts about the table, deterministic; None when none fires.
    table_conclusions:      "list[dict[str, Any]] | None"    = field(default=None)
    # The web_search sources of a turn where search_web ran (same projection as POST /ask).
    web_search:             "dict[str, Any] | None"          = field(default=None)
    # i80/i36: what ask_v2() produced on a session turn, kept as-is so the
    # HTTP layer audits from it instead of from constants:
    #   {"routing_trace": dict, "tokens": dict, "selected_tool": str | None,
    #    "tool_calls": list[dict], "provider": str | None, "model": str | None}
    #   -- tool_calls in AuditEntry's shape, via audit.tool_calls_from_ask_v2
    # (the same projection POST /ask applies); provider/model (i105) are the
    # ask_v2 dict's orchestrator_provider / orchestrator_model, i.e. what the
    # orchestrator actually called, None when no LLM ran.
    # None when the turn never went through ask_v2() (the two preserved
    # early-outs in _try_session_orchestration_response) -- the caller must
    # treat None as "not measured", never as "measured empty". Declared
    # before `evidence` on purpose: test_fi7a_evidence_contract pins
    # `evidence` as the last field.
    orchestration:           "dict[str, Any] | None"          = field(default=None)
    #: The ``query`` block of a turn the query door answered; None on every other turn.
    query:                   "dict[str, Any] | None"           = field(default=None)
    # FI-7a: additive provider-neutral evidence contract. Assembly is deferred.
    evidence:                "tuple[EvidenceItem, ...] | None" = field(default=None)


# ---------------------------------------------------------------------------
# Phase 2.7f: Clarification text generator
#
# Produces a deterministic, intent-shaped clarification question for the
# needs_clarification outcome.  Pure Python — no LLM calls, no imports of
# LLM modules.  Same intent always returns the same prompt family.
#
# Core rule (preserved throughout):
#   Classifier can suggest intent. Clarification can ask.
#   Only deterministic grounded execution can answer.
# ---------------------------------------------------------------------------

#: intent -> catalogue key (``clarify.*``). The prompts themselves live in the
#: catalogue (es + en); the same intent always yields the same prompt per locale.
_CLARIFICATION_KEYS: dict[str, str] = {
    # captain-family intents share the same clarification
    INTENT_CAPTAIN_SCORE:         "clarify.captain",
    INTENT_RANK_CANDIDATES:       "clarify.captain",
    "captain_advice":             "clarify.captain",
    INTENT_COMPARE_PLAYERS:       "clarify.compare",
    INTENT_TRANSFER_ADVICE:       "clarify.transfer",
    INTENT_PLAYER_FORM:           "clarify.form",
    INTENT_PLAYER_FIXTURE_RUN:    "clarify.player_fixture_run",
    INTENT_INJURY_LIST:           "clarify.injury",
    INTENT_PRICE_CHANGES:         "clarify.price",
    INTENT_CHIP_ADVICE:           "clarify.chip",
    INTENT_DIFFERENTIAL_PICKS:    "clarify.differential",
    INTENT_TEAM_FIXTURE_CALENDAR: "clarify.calendar",
    INTENT_TRANSFER_SUGGESTION:   "clarify.suggestion",
}

_CLARIFICATION_FALLBACK_KEY: str = "clarify.fallback"


def _clarification_text_for_intent(
    intent: "str | None", locale: Locale = DEFAULT_LOCALE,
) -> str:
    """Return a deterministic clarification prompt shaped by the classified intent.

    Parameters
    ----------
    intent:
        The classified intent string from the DispatchResult (e.g. ``"captain_score"``).
        ``None`` or any unrecognised intent falls through to the generic fallback.

    Returns
    -------
    str
        A short (1-2 sentence) clarification question.  Same intent always
        produces the same prompt.  No LLM calls, no external dependencies.
    """
    from .catalogue import t  # noqa: PLC0415
    key = _CLARIFICATION_KEYS.get(intent, _CLARIFICATION_FALLBACK_KEY) if intent else _CLARIFICATION_FALLBACK_KEY
    return t(key, locale)


# ---------------------------------------------------------------------------
# Final-response policy constant
# ---------------------------------------------------------------------------

#: Human-readable summary of the ``final_text`` selection policy.
FINAL_TEXT_POLICY: str = (
    "final_text = review.safe_text: "
    "llm_text when (llm_called AND review_passed), "
    "response_text otherwise"
)


# ---------------------------------------------------------------------------
# Multi-intent orchestrator  (Phase 6c)
# ---------------------------------------------------------------------------

def _respond_multi(
    sub_questions: list[str],
    bootstrap: dict[str, Any],
    *,
    client: Any,
    model: str,
    candidate_inputs: dict[str, Any] | None,
    candidates_list: list[dict[str, Any]] | None,
    api_key: str | None,
    classifier_client: Any,
    squad_context: dict[str, Any] | None = None,  # Phase 8e1: forwarded to each sub-call
    locale: Locale = DEFAULT_LOCALE,
    raw_question: str | None = None,  # the whole typed message, forwarded to each sub-call
) -> "FinalResponse":
    """Execute each sub-question independently and combine into a multi-intent response.

    Called only from ``respond()`` when ``detect_multi_intent`` succeeds.
    Each sub-question is passed through the full single-intent pipeline.
    Sub-responses always have ``debug=None`` (opt-in debug is not supported
    for multi-intent turns in Phase 6c).

    Parameters
    ----------
    sub_questions:
        Two independently-routable sub-question strings, as returned by
        ``detect_multi_intent()``.
    bootstrap:
        FPL bootstrap dict forwarded unchanged to each sub-turn.
    client, model, candidate_inputs, candidates_list, api_key, classifier_client:
        Forwarded unchanged to each ``respond()`` sub-call.
    squad_context:
        Optional per-turn squad state (Phase 8e1).  Forwarded unchanged to
        each ``respond()`` sub-call so hard constraints apply consistently
        across all sub-intents in a multi-intent turn.

    Returns
    -------
    FinalResponse
        ``intent=INTENT_MULTI_INTENT``, combined ``final_text``,
        ``outcome=OUTCOME_OK`` when all sub-intents succeed, else the first
        non-OK sub-outcome.  ``sub_responses`` holds the per-sub-intent
        ``FinalResponse`` tuple.
    """
    sub_list: list[FinalResponse] = []
    for q in sub_questions:
        sub = respond(
            q,
            bootstrap,
            client=client,
            model=model,
            candidate_inputs=candidate_inputs,
            candidates_list=candidates_list,
            api_key=api_key,
            include_debug=False,      # sub-responses do not surface debug bundles
            classifier_client=classifier_client,
            _multi_intent_depth=1,    # prevent nested multi-intent splitting
            squad_context=squad_context,  # Phase 8e1: forward per-turn constraint state
            locale=locale,
            _raw_question=raw_question,
        )
        sub_list.append(sub)

    sub_responses = tuple(sub_list)

    # Combine final_text with blank-line separator
    final_text = "\n\n".join(r.final_text for r in sub_responses)

    # outcome: OK only if every sub-intent succeeded
    combined_outcome: str = OUTCOME_OK
    for r in sub_responses:
        if r.outcome != OUTCOME_OK:
            combined_outcome = r.outcome
            break

    # supported: True when all sub-intents are within scope
    combined_supported: bool = all(r.supported for r in sub_responses)

    return FinalResponse(
        final_text=final_text,
        outcome=combined_outcome,
        supported=combined_supported,
        intent=INTENT_MULTI_INTENT,
        review_passed=all(r.review_passed for r in sub_responses),
        llm_used=any(r.llm_used for r in sub_responses),
        debug=None,
        sub_responses=sub_responses,
    )


# ---------------------------------------------------------------------------
# Orch-4b: intent-specific metadata extraction helpers
#
# Each helper takes a raw tool_output dict and returns the structured metadata
# object, or None on any failure.  Safe degradation is the contract — callers
# must not raise even when required keys are missing or malformed.
#
# These helpers are shared by:
#   * respond()              — deterministic path (refactored from inline code)
# ---------------------------------------------------------------------------

def _extract_comparison_player_ctx(pd: dict) -> "ComparisonPlayerContext":
    """Build a ComparisonPlayerContext from one player dict in compare_players output."""
    rs  = pd.get("role_signals", {})
    si  = pd.get("score_inputs", {})
    raw_canonical = float(pd.get("captain_score", 0.0))
    raw_fdr       = int(si.get("fixture_difficulty", 3))
    return ComparisonPlayerContext(
        web_name        = pd.get("web_name", ""),
        position        = pd.get("position", ""),
        captain_score   = raw_canonical,
        position_score  = float(pd.get("position_score", raw_canonical)),
        is_home         = si.get("is_home"),
        effective_fdr   = float(si.get("effective_fdr", raw_fdr)),
        role_bonus      = float(rs.get("role_bonus", 0.0)),
        set_piece_notes = tuple(rs.get("set_piece_notes") or []),
    )


def _extract_comparison_meta(ro: "dict[str, Any]") -> "ComparisonMeta | None":
    """Extract ComparisonMeta from a compare_players tool_output dict."""
    try:
        return ComparisonMeta(
            winner   = ro.get("winner"),
            margin   = float(ro.get("margin", 0.0)),
            label    = ro.get("margin_label", "narrow"),
            reasons  = tuple(ro.get("comparison_reasons") or []),
            player_a = _extract_comparison_player_ctx(ro.get("player_a", {})),
            player_b = _extract_comparison_player_ctx(ro.get("player_b", {})),
            stat_comparison = stat_comparison_from_dict(ro.get("stat_comparison")),
        )
    except Exception:  # noqa: BLE001
        return None


def _extract_captain_meta(ro: "dict[str, Any]") -> "CaptainScoreMeta | None":
    """Extract CaptainScoreMeta from a get_captain_score tool_output dict."""
    try:
        rs = ro.get("role_signals") or {}
        return CaptainScoreMeta(
            web_name        = ro.get("web_name", ""),
            team_short      = ro.get("team_short", ""),
            captain_score   = float(ro.get("captain_score", 0.0)),
            tier            = ro.get("tier", ""),
            role_bonus      = float(rs.get("role_bonus", 0.0)),
            set_piece_notes = tuple(rs.get("set_piece_notes") or []),
        )
    except Exception:  # noqa: BLE001
        return None


def _extract_captain_ranking_meta(
    ro: "dict[str, Any]",
) -> "tuple[RankedCaptainEntry, ...] | None":
    """Extract a ranked captain entries tuple from a rank_captain_candidates output."""
    try:
        entries = []
        for c in ro.get("ranked_candidates", []):
            if c.get("status") != "ok":
                continue
            rs = c.get("role_signals") or {}
            entries.append(RankedCaptainEntry(
                rank            = int(c.get("rank", 0)),
                web_name        = c.get("web_name", ""),
                team_short      = c.get("team_short", ""),
                captain_score   = float(c.get("captain_score", 0.0)),
                tier            = c.get("tier", ""),
                role_bonus      = float(rs.get("role_bonus", 0.0)),
                set_piece_notes = tuple(rs.get("set_piece_notes") or []),
                owned           = bool(c.get("owned", False)),
                player_id       = c.get("player_id"),
                position        = str(c.get("position") or ""),
                selected_by_percent = c.get("selected_by_percent"),
                penalties_order = rs.get("penalties_order"),
                minutes_context = c.get("minutes_context"),
            ))
        return tuple(entries)
    except Exception:  # noqa: BLE001
        return None


def _extract_squad_excluded_meta(
    ro: "dict[str, Any]",
) -> "tuple[SquadExcludedEntry, ...]":
    """Extract unavailable owned players from a captain-ranking payload."""
    try:
        return tuple(
            SquadExcludedEntry(
                player_id=int(entry.get("player_id", 0)),
                web_name=str(entry.get("web_name", "")),
                status=str(entry.get("status", "")),
                reason=str(entry.get("reason", "unresolved")),
            )
            for entry in (ro.get("squad_excluded") or [])
        )
    except Exception:  # noqa: BLE001
        return ()


def _extract_transfer_meta(ro: "dict[str, Any]") -> "TransferMeta | None":
    """Extract TransferMeta from a get_transfer_advice tool_output dict."""
    try:
        return TransferMeta(
            player_out     = ro["player_out"]["web_name"],
            player_in      = ro["player_in"]["web_name"],
            recommendation = ro["recommendation"],
            score_delta    = float(ro.get("score_delta", 0.0)),
            price_delta    = int(ro.get("price_delta", 0)),
            reasons        = tuple(ro.get("transfer_reasons") or []),
        )
    except Exception:  # noqa: BLE001
        return None


def _extract_chip_meta(ro: "dict[str, Any]") -> "ChipAdviceMeta | None":
    """Extract ChipAdviceMeta from a get_chip_advice tool_output dict."""
    try:
        chip_name = ro.get("chip", "")
        signals   = ro.get("signals") or {}
        gw_raw    = ro.get("evaluated_gameweek", ro.get("current_gameweek"))

        if chip_name == "triple_captain":
            evaluated_player = signals.get("evaluated_player")
            sv = (
                signals.get("evaluated_captain_score")
                if evaluated_player is not None
                else signals.get("top_captain_score")
            )
            sl: "str | None" = (
                ("puntuación de capitán" if evaluated_player is not None else "mejor puntuación de capitán")
                if sv is not None
                else None
            )
        elif chip_name == "wildcard":
            sv = signals.get("current_gameweek")
            sl = "jornada actual" if sv is not None else None
        elif chip_name == "bench_boost":
            sv = signals.get("average_fdr_top10")
            sl = "FDR medio (top 10)" if sv is not None else None
        elif chip_name == "free_hit":
            # Phase 8c/8c1: DGW/BGW/mixed detection.
            # Prefer granular dgw_count/bgw_count (Phase 8c1) with fallback
            # to affected_team_count for backward compat.
            gw_type   = signals.get("gameweek_type")
            dgw_count = signals.get("dgw_count")
            bgw_count = signals.get("bgw_count")
            ac        = signals.get("affected_team_count")   # backward compat
            if gw_type == "double":
                raw = dgw_count if dgw_count is not None else ac
                sv  = float(raw) if raw is not None else None
                sl  = "equipos con doble jornada" if sv is not None else None
            elif gw_type == "blank":
                raw = bgw_count if bgw_count is not None else ac
                sv  = float(raw) if raw is not None else None
                sl  = "equipos sin partido" if sv is not None else None
            elif gw_type == "mixed":
                sv = float(dgw_count) if dgw_count is not None else None
                sl = "jornada mixta (equipos con doble jornada)" if sv is not None else None
            elif gw_type == "normal":
                sv = 0.0
                sl = "jornada normal"
            else:
                sv = None
                sl = None
        else:  # unknown chip
            sv = None
            sl = None

        # Factors travel only for the chip that has them. free_hit in
        # particular must not gain anything that reads as stronger support
        # than its missing_context recommendation already admits to.
        is_tc = chip_name == "triple_captain"
        return ChipAdviceMeta(
            chip           = chip_name,
            recommendation = ro.get("recommendation", ""),
            gw             = int(gw_raw) if gw_raw is not None else None,
            signal_value   = float(sv) if sv is not None else None,
            signal_label   = sl,
            top_player     = signals.get("top_player"),
            evaluated_player = signals.get("evaluated_player"),
            evaluated_factors = tuple(signals.get("evaluated_factors_es") or ()) if is_tc else (),
            top_factors       = tuple(signals.get("top_factors_es") or ()) if is_tc else (),
            risk_note         = signals.get("triple_captain_risk_note_es") if is_tc else None,
        )
    except Exception:  # noqa: BLE001
        return None


def _extract_fixture_run_meta(ro: "dict[str, Any]") -> "FixtureRunMeta | None":
    """Extract FixtureRunMeta from a get_player_fixture_run tool_output dict."""
    try:
        ctx_raw = ro.get("team_fdr_context")
        team_fdr_context: TeamFDRContext | None = None
        if ctx_raw is not None:
            team_fdr_context = TeamFDRContext(
                avg_fdr          = float(ctx_raw["avg_fdr"]),
                difficulty_label = str(ctx_raw["difficulty_label"]),
                gw_from          = int(ctx_raw["gw_from"]),
                gw_to            = int(ctx_raw["gw_to"]),
            )
        return FixtureRunMeta(
            web_name         = ro.get("web_name", ""),
            team_short       = ro.get("team_short", ""),
            position         = ro.get("position", ""),
            horizon          = int(ro.get("horizon", 0)),
            current_gameweek = ro.get("current_gameweek"),
            fixtures         = tuple(
                FixtureEntry(
                    gameweek       = int(fx["gameweek"]),
                    opponent_short = fx["opponent_short"],
                    is_home        = bool(fx["is_home"]),
                    difficulty     = int(fx["difficulty"]),
                )
                for fx in ro.get("fixtures", [])
            ),
            team_fdr_context = team_fdr_context,
        )
    except Exception:  # noqa: BLE001
        return None


def _extract_differential_meta(ro: "dict[str, Any]") -> "DifferentialPicksMeta | None":
    """Extract DifferentialPicksMeta from a get_differential_picks tool_output dict."""
    try:
        return DifferentialPicksMeta(
            ownership_threshold = float(ro.get("ownership_threshold", 15.0)),
            top_n               = int(ro.get("top_n", 0)),
            picks               = tuple(
                DifferentialEntry(
                    rank           = int(p["rank"]),
                    web_name       = p["web_name"],
                    team_short     = p["team_short"],
                    position       = p["position"],
                    captain_score  = float(p["captain_score"]),
                    position_score = float(p.get("position_score", p["captain_score"])),
                    ownership      = float(p["ownership"]),
                    now_cost       = int(p["now_cost"]),
                    is_home        = p.get("is_home"),
                )
                for p in ro.get("picks", [])
            ),
        )
    except Exception:  # noqa: BLE001
        return None


def _extract_data_provenance(raw: "Any") -> "DataProvenance | None":
    """Extract the i74 season stamp from a tool payload's ``data_provenance``.

    Absent or malformed provenance yields ``None`` — the card then simply
    shows no stamp, exactly as pre-i74 payloads do. It never invents one.
    """
    if not isinstance(raw, dict) or not raw.get("label"):
        return None
    try:
        return DataProvenance(
            season       = raw.get("season"),
            season_label = raw.get("season_label"),
            live_season  = raw.get("live_season"),
            is_current   = bool(raw.get("is_current", False)),
            status       = str(raw.get("status", "unknown")),
            label        = str(raw["label"]),
            ingested_at  = raw.get("ingested_at"),
            n_matches    = raw.get("n_matches"),
            n_shots      = raw.get("n_shots"),
        )
    except Exception:  # noqa: BLE001
        return None


def _extract_zonal_opportunity_meta(ro: "dict[str, Any]") -> "DefensiveZonesMeta | None":
    """Extract DefensiveZonesMeta from a get_zonal_opportunity OR (i91)
    get_zonal_weakness tool_output dict -- both map to the same card intent.

    The two shapes differ in exactly the ways their contracts always did:
    ``opponent`` (opportunity) vs ``team`` (weakness) for the subject;
    ``zones`` (opportunity, already the 3-lateral card shape) vs
    ``card_zones`` (weakness, added by the i91 wrapper enrichment,
    SAME shape) for the pitch cells. ``"exploiters" in ro`` is the signal
    for which one this is: get_zonal_opportunity always sets it (possibly
    to ``[]``, a real "zero players fit" result); get_zonal_weakness never
    does, because the question never asked. Requires SOME zones payload
    (T4b/i91-enriched) — pre-enrichment payloads degrade to ``None`` so the
    card never renders half-empty.
    """
    try:
        zones_source = ro.get("card_zones") or ro.get("zones")
        if not zones_source:
            return None
        has_exploiters = "exploiters" in ro and not ro.get("exploiters_withheld")
        return DefensiveZonesMeta(
            opponent       = ro.get("opponent") or ro.get("team", ""),
            weakness_label = ro.get("weakness_label", ""),
            verdict        = ro.get("verdict", ""),
            zones          = tuple(
                ZoneCell(
                    lateral           = z["lateral"],
                    pct_over_avg      = float(z["pct_over_avg"]),
                    opportunity_level = z["opportunity_level"],
                )
                for z in zones_source
            ),
            exploiters     = tuple(
                Exploiter(
                    rank       = int(e["rank"]),
                    web_name   = e.get("web_name") or e.get("player", ""),
                    team_short = e.get("team_short", ""),
                    position   = e.get("position", ""),
                    zone       = e["zone"],
                    fit_score  = None if e["fit_score"] is None else float(e["fit_score"]),
                    n_shots    = e.get("n_shots"),
                    zone_share = e.get("zone_share"),
                    sample     = e.get("sample"),
                    zone_shots      = e.get("zone_shots"),
                    set_piece_share = e.get("set_piece_share"),
                    origin          = e.get("origin"),
                    gameweek        = e.get("gameweek"),
                    is_home         = e.get("is_home"),
                    club_source     = e.get("club_source"),
                    club_note       = e.get("club_note"),
                    played_position = e.get("played_position"),
                )
                for e in (ro.get("exploiters") or [])
            ),
            penalty_xga_per_game = float(
                (ro.get("penalty_context") or {}).get("penalty_xga_per_game", 0.0)
            ),
            ai_active      = True,  # zonal_opportunity only arrives via the orch path
            data_provenance = _extract_data_provenance(ro.get("data_provenance")),
            team_filter    = _extract_team_filter(ro.get("team_filter")),
            weakness_strength = ro.get("weakness_strength"),
            has_exploiters = has_exploiters,
            fit_legend     = ro.get("fit_legend") if has_exploiters else None,
            level          = _extract_zonal_level(ro.get("level")),
            frontal_zones  = tuple(
                ZoneCell(
                    lateral           = z["lateral"],
                    pct_over_avg      = float(z["pct_over_avg"]),
                    opportunity_level = z["opportunity_level"],
                )
                for z in (ro.get("card_frontal_zones") or ro.get("frontal_zones") or [])
            ),
        )
    except Exception:  # noqa: BLE001
        return None


def _extract_zonal_level(raw: "Any") -> "ZonalLevel | None":
    if not isinstance(raw, dict):
        return None
    try:
        return ZonalLevel(**{k: raw[k] for k in ZonalLevel.__dataclass_fields__})
    except (KeyError, TypeError):
        return None


def _extract_team_filter(raw: "Any") -> "TeamFilter | None":
    """i85–i87 team scope of the exploiter table; ``None`` when unscoped."""
    if not isinstance(raw, dict):
        return None
    try:
        fixture_window_raw = raw.get("fixture_window")
        fixture_window = (
            FixtureWindow(
                from_gw = int(fixture_window_raw["from_gw"]),
                to_gw   = int(fixture_window_raw["to_gw"]),
                horizon = int(fixture_window_raw["horizon"]),
            )
            if isinstance(fixture_window_raw, dict)
            else None
        )
        return TeamFilter(
            requested            = raw.get("requested"),
            matched              = raw.get("matched"),
            source               = raw.get("source"),
            min_shots            = raw.get("min_shots"),
            zone_share_threshold = raw.get("zone_share_threshold"),
            requested_teams      = tuple(raw.get("requested_teams") or ()),
            matched_teams        = tuple(raw.get("matched_teams") or ()),
            unmatched_teams      = tuple(raw.get("unmatched_teams") or ()),
            fixture_window       = fixture_window,
            fixtures             = tuple(
                ScopedFixture(
                    gameweek = int(f["gameweek"]),
                    team     = str(f["team"]),
                    is_home  = bool(f["is_home"]),
                )
                for f in (raw.get("fixtures") or [])
            ),
            scheduled_opponents  = tuple(raw.get("scheduled_opponents") or ()),
            candidates_per_team  = raw.get("candidates_per_team"),
        )
    except Exception:  # noqa: BLE001
        return None


# ---------------------------------------------------------------------------
# Phase 2.6d: extraction helpers for new intents
# ---------------------------------------------------------------------------

def _extract_player_form_meta(ro: "dict[str, Any]") -> "PlayerFormMeta | None":
    """Extract PlayerFormMeta from a get_player_form tool_output dict."""
    try:
        return PlayerFormMeta(
            web_name   = ro.get("web_name", ""),
            team_short = ro.get("team_short", ""),
            position   = ro.get("position", ""),
            n_games    = int(ro.get("n_games", 0)),
            history    = tuple(
                PlayerFormEntry(
                    gameweek     = int(e.get("gameweek", 0)),
                    minutes      = int(e.get("minutes", 0)),
                    goals_scored = int(e.get("goals_scored", 0)),
                    assists      = int(e.get("assists", 0)),
                    bonus        = int(e.get("bonus", 0)),
                    total_points = int(e.get("total_points", 0)),
                )
                for e in ro.get("history", [])
            ),
        )
    except Exception:  # noqa: BLE001
        return None


def _extract_player_zonal_meta(raw: "Any") -> "PlayerZonalOutlookMeta | None":
    """Extract ``player.zonal``; any malformed value degrades to ``None`` so
    a bad zonal block can never take the snapshot card down with it."""
    if not isinstance(raw, dict):
        return None
    try:
        window = raw["window"]
        fixtures = tuple(
            PlayerZonalFixture(
                gameweek       = int(fx["gameweek"]),
                fixture_id     = int(fx["fixture_id"]) if fx.get("fixture_id") is not None else None,
                opponent       = str(fx["opponent"]),
                opponent_short = str(fx["opponent_short"]),
                is_home        = bool(fx["is_home"]),
                status         = str(fx["status"]),
                level_text     = fx.get("level_text"),
                matches        = tuple(
                    PlayerZonalMatch(
                        zone         = str(m["zone"]),
                        delta_vs_avg = float(m["delta_vs_avg"]),
                        player_share = float(m["player_share"]),
                    )
                    for m in fx.get("matches", [])
                ),
            )
            for fx in raw["fixtures"]
        )
        zones = tuple(
            PlayerZonalZone(zone=str(z["zone"]), share=float(z["share"]))
            for z in raw["zones"]
        )
        if not zones or (not fixtures and str(raw.get("verdict_kind")) != "profile"):
            return None
        return PlayerZonalOutlookMeta(
            zones           = zones,
            gw_from         = int(window["gw_from"]),
            gw_to           = int(window["gw_to"]),
            fixtures        = fixtures,
            verdict_kind    = str(raw["verdict_kind"]),
            verdict         = str(raw["verdict"]),
            data_provenance = _extract_data_provenance(raw.get("data_provenance")),
        )
    except Exception:  # noqa: BLE001
        return None


def _extract_player_zonal_card(ro: "dict[str, Any]") -> "PlayerZonalCardMeta | None":
    """``card`` of a get_player_zonal_outlook output; None (text answer) when the
    tool composed none or it is malformed. Never a header without zones."""
    raw = ro.get("card")
    if not isinstance(raw, dict):
        return None
    zonal = _extract_player_zonal_meta(raw.get("zonal"))
    if zonal is None or not zonal.zones:
        return None
    try:
        return PlayerZonalCardMeta(
            id         = int(raw["id"]),
            web_name   = str(raw["web_name"]),
            team_short = str(raw["team_short"]),
            position   = str(raw["position"]),
            zonal      = zonal,
            signals    = _extract_player_signals(raw.get("signals")),
            shots      = tuple(raw.get("shots") or ()),
        )
    except Exception:  # noqa: BLE001
        return None


def _extract_player_signals(raw: Any) -> "tuple[PlayerSignal, ...]":
    """``signals`` from the snapshot output; anything malformed is dropped."""
    if not isinstance(raw, list):
        return ()
    out: list[PlayerSignal] = []
    for item in raw[:3]:
        if not isinstance(item, dict):
            continue
        kind, label, send = item.get("kind"), item.get("label"), item.get("send_text")
        if kind in ("position", "zone") and isinstance(label, str) and label and isinstance(send, str) and send:
            out.append(PlayerSignal(kind=kind, label=label, send_text=send))
    return tuple(out)


def _extract_player_conclusions(raw: "Any") -> "tuple[PlayerConclusion, ...]":
    """``player.conclusions``; malformed entries are dropped one by one, never the card."""
    if not isinstance(raw, list):
        return ()
    out: list[PlayerConclusion] = []
    for item in raw[:3]:
        if (
            isinstance(item, dict)
            and item.get("key") in PLAYER_CONCLUSION_KEYS
            and isinstance(item.get("params"), dict)
            and (item.get("evidence") is None or isinstance(item.get("evidence"), dict))
        ):
            out.append(PlayerConclusion(
                key=item["key"], params=dict(item["params"]),
                evidence=dict(item["evidence"]) if item.get("evidence") is not None else None,
            ))
    return tuple(out)


def _extract_player_snapshot_meta(
    ro: "dict[str, Any]", locale: Locale = DEFAULT_LOCALE,
) -> "PlayerSnapshotMeta | None":
    """Extract PlayerSnapshotMeta from a get_player_snapshot tool_output dict.

    Requires ``status == "ok"`` with a ``player`` payload — ``ambiguous`` /
    ``not_found`` / ``error`` statuses (and any malformed payload) degrade
    to ``None`` so the card never renders on a non-match.
    """
    try:
        if ro.get("status") != "ok" or not ro.get("player"):
            return None
        p = ro["player"]
        ctx_raw = p.get("team_fdr_context")
        team_fdr_context: TeamFDRContext | None = None
        if ctx_raw is not None:
            team_fdr_context = TeamFDRContext(
                avg_fdr          = float(ctx_raw["avg_fdr"]),
                difficulty_label = str(ctx_raw["difficulty_label"]),
                gw_from          = int(ctx_raw["gw_from"]),
                gw_to            = int(ctx_raw["gw_to"]),
            )
        return PlayerSnapshotMeta(
            id                           = int(p.get("id", 0)),
            web_name                     = p.get("web_name", ""),
            team_short                   = p.get("team_short", ""),
            position                     = p.get("position", ""),
            minutes_played_season        = int(p.get("minutes_played_season", 0)),
            status                       = p.get("status", ""),
            status_label                 = _status_label_es(p.get("status", ""), locale),
            news                         = p.get("news", "") or "",
            news_label                   = news_label(p.get("news", "") or "", locale),
            news_added                   = p.get("news_added"),
            chance_of_playing_this_round = p.get("chance_of_playing_this_round"),
            form                         = float(p.get("form", 0.0)),
            total_points                 = int(p.get("total_points", 0)),
            points_per_game              = float(p.get("points_per_game", 0.0)),
            expected_goals               = float(p.get("expected_goals", 0.0)),
            expected_assists             = float(p.get("expected_assists", 0.0)),
            expected_goal_involvements   = float(p.get("expected_goal_involvements", 0.0)),
            expected_goals_conceded      = float(p.get("expected_goals_conceded", 0.0)),
            ict_index                    = float(p.get("ict_index", 0.0)),
            influence                    = float(p.get("influence", 0.0)),
            creativity                   = float(p.get("creativity", 0.0)),
            threat                       = float(p.get("threat", 0.0)),
            saves                        = int(p.get("saves", 0)),
            yellow_cards                 = int(p.get("yellow_cards", 0)),
            red_cards                    = int(p.get("red_cards", 0)),
            expected_goals_per_90        = float(p.get("expected_goals_per_90", 0.0)),
            expected_assists_per_90      = float(p.get("expected_assists_per_90", 0.0)),
            expected_goal_involvements_per_90 = float(
                p.get("expected_goal_involvements_per_90", 0.0)
            ),
            ict_index_per_90             = float(p.get("ict_index_per_90", 0.0)),
            defensive_contribution       = int(p.get("defensive_contribution", 0)),
            defensive_contribution_per_90 = float(
                p.get("defensive_contribution_per_90", 0.0)
            ),
            now_cost                     = int(p.get("now_cost", 0)),
            selected_by_percent          = float(p.get("selected_by_percent", 0.0)),
            transfers_in_event           = int(p.get("transfers_in_event", 0)),
            transfers_out_event          = int(p.get("transfers_out_event", 0)),
            penalties_order              = (
                int(p["penalties_order"]) if p.get("penalties_order") is not None else None
            ),
            direct_freekicks_order       = (
                int(p["direct_freekicks_order"])
                if p.get("direct_freekicks_order") is not None else None
            ),
            corners_and_indirect_freekicks_order = (
                int(p["corners_and_indirect_freekicks_order"])
                if p.get("corners_and_indirect_freekicks_order") is not None else None
            ),
            fixtures                     = tuple(
                FixtureEntry(
                    gameweek       = int(fx["gameweek"]),
                    opponent_short = fx["opponent_short"],
                    is_home        = bool(fx["is_home"]),
                    difficulty     = int(fx["difficulty"]),
                )
                for fx in p.get("fixtures", [])
            ),
            team_fdr_context             = team_fdr_context,
            zonal                        = _extract_player_zonal_meta(p.get("zonal")),
            strip_axis                   = (
                p["strip_axis"] if p.get("strip_axis") in ("attack", "defence") else None
            ),
            conclusions                  = _extract_player_conclusions(p.get("conclusions")),
            signals                      = _extract_player_signals(ro.get("signals")),
        )
    except Exception:  # noqa: BLE001
        return None


def _extract_injury_list_meta(ro: "dict[str, Any]") -> "InjuryListMeta | None":
    """Extract InjuryListMeta from a get_injury_list tool_output dict."""
    try:
        def _entries(lst: list) -> "tuple[InjuryEntry, ...]":
            return tuple(
                InjuryEntry(
                    web_name          = e.get("web_name", ""),
                    team_short        = e.get("team_short", ""),
                    position          = e.get("position", ""),
                    status_label      = e.get("status_label", ""),
                    chance_of_playing = e.get("chance_of_playing"),
                    news              = e.get("news", "") or "",
                    news_added        = e.get("news_added"),
                )
                for e in lst
            )
        return InjuryListMeta(
            injured  = _entries(ro.get("injured", [])),
            doubtful = _entries(ro.get("doubtful", [])),
            other    = _entries(ro.get("other", [])),
            total    = int(ro.get("total", 0)),
        )
    except Exception:  # noqa: BLE001
        return None


def _extract_price_changes_meta(ro: "dict[str, Any]") -> "PriceChangesMeta | None":
    """Extract PriceChangesMeta from a get_price_changes tool_output dict."""
    try:
        def _entries(lst: list) -> "tuple[PriceChangeEntry, ...]":
            return tuple(
                PriceChangeEntry(
                    web_name          = e.get("web_name", ""),
                    team_short        = e.get("team_short", ""),
                    position          = e.get("position", ""),
                    now_cost          = int(e.get("now_cost", 0)),
                    now_cost_m        = float(e.get("now_cost_m", 0.0)),
                    cost_change_event = int(e.get("cost_change_event", 0)),
                    cost_change_start = int(e.get("cost_change_start", 0)),
                )
                for e in lst
            )
        return PriceChangesMeta(
            risers  = _entries(ro.get("risers", [])),
            fallers = _entries(ro.get("fallers", [])),
        )
    except Exception:  # noqa: BLE001
        return None


def _extract_team_calendar_meta(ro: "dict[str, Any]") -> "TeamFixtureCalendarMeta | None":
    """Extract TeamFixtureCalendarMeta from get_team_fixture_calendar output."""
    try:
        def _fx(f: dict) -> TeamCalendarFixture:
            return TeamCalendarFixture(
                gameweek       = int(f.get("gameweek", 0)),
                opponent_short = f.get("opponent_short", "?"),
                is_home        = bool(f.get("is_home", False)),
                difficulty     = int(f.get("difficulty", 3)),
            )

        teams = tuple(
            TeamCalendarEntry(
                rank          = int(t.get("rank", 0)),
                team_short    = t.get("team_short", ""),
                team_name     = t.get("team_name", ""),
                fixture_count = int(t.get("fixture_count", 0)),
                avg_fdr       = float(t.get("avg_fdr", 0.0)),
                total_fdr     = int(t.get("total_fdr", 0)),
                fixtures      = tuple(_fx(f) for f in t.get("fixtures", [])),
                # Phase 2.6e.2
                has_dgw       = bool(t.get("has_dgw", False)),
                has_bgw       = bool(t.get("has_bgw", False)),
                dgw_gameweeks = tuple(int(g) for g in t.get("dgw_gameweeks", [])),
                bgw_gameweeks = tuple(int(g) for g in t.get("bgw_gameweeks", [])),
            )
            for t in ro.get("teams", [])
        )
        return TeamFixtureCalendarMeta(
            mode             = ro.get("mode", "easiest"),
            horizon          = int(ro.get("horizon", 5)),
            current_gameweek = ro.get("current_gameweek"),
            top_n            = int(ro.get("top_n", 0)),
            teams            = teams,
        )
    except Exception:  # noqa: BLE001
        return None


def _extract_position_fixture_run_meta(ro: "dict[str, Any]") -> "PositionFixtureRunMeta | None":
    """Extract PositionFixtureRunMeta from get_position_fixture_run output.  Phase 2.6e.4."""
    try:
        def _fx(f: dict) -> TeamCalendarFixture:
            return TeamCalendarFixture(
                gameweek       = int(f.get("gameweek", 0)),
                opponent_short = f.get("opponent_short", "?"),
                is_home        = bool(f.get("is_home", False)),
                difficulty     = int(f.get("difficulty", 3)),
            )

        teams = tuple(
            TeamCalendarEntry(
                rank          = int(t.get("rank", 0)),
                team_short    = t.get("team_short", ""),
                team_name     = t.get("team_name", ""),
                fixture_count = int(t.get("fixture_count", 0)),
                avg_fdr       = float(t.get("avg_fdr", 0.0)),
                total_fdr     = int(t.get("total_fdr", 0)),
                fixtures      = tuple(_fx(f) for f in t.get("fixtures", [])),
                has_dgw       = bool(t.get("has_dgw", False)),
                has_bgw       = bool(t.get("has_bgw", False)),
                dgw_gameweeks = tuple(int(g) for g in t.get("dgw_gameweeks", [])),
                bgw_gameweeks = tuple(int(g) for g in t.get("bgw_gameweeks", [])),
            )
            for t in ro.get("teams", [])
        )
        return PositionFixtureRunMeta(
            position         = ro.get("position", ""),
            position_label   = ro.get("position_label", ""),
            mode             = ro.get("mode", "easiest"),
            horizon          = int(ro.get("horizon", 5)),
            current_gameweek = ro.get("current_gameweek"),
            top_n            = int(ro.get("top_n", 0)),
            teams            = teams,
        )
    except Exception:  # noqa: BLE001
        return None


#: i93: tools whose card IS the contract of a composed turn. When one round
#: executed one of these together with other tools (the /fixtures cell tap:
#: get_fixture_outlook + get_team_snapshot in one response), the singular
#: slot -- selected_tool / tool_input / raw_output and therefore the intent
#: the UI renders -- must be THIS call, whatever position the model gave it.
#: The orchestrator's slot is ``executed[0]``, i.e. the model's ordering; a
#: snapshot-first ordering would otherwise drop the calendar card.
COMPOSITION_PRIMARY_TOOLS: frozenset[str] = frozenset({"get_fixture_outlook"})

#: i131: tools that only anchor the turn on a gameweek. The model often calls
#: one first ("which GW is it?") and the tool that answers the question
#: second; the orchestrator's slot is ``executed[0]``, so the anchor took the
#: slot and its card ("JORNADA ACTUAL") replaced the answer's -- seen on a
#: captain turn, get_current_gameweek + rank_captain_candidates, no
#: candidates card. When one of these opens a turn that also ran another
#: tool, it does not own the slot.
GAMEWEEK_CONTEXT_TOOLS: frozenset[str] = frozenset({
    "get_current_gameweek",
    "get_gameweek_context",
})

#: i131 follow-up: tools that set the user's context (their squad) rather
#: than answer the question. Under rule 2 they own the slot only when no
#: other tool ran: [gwc, get_my_squad, get_chip_advice] -> the chip card,
#: [gwc, get_my_squad] -> the squad.
SQUAD_CONTEXT_TOOLS: frozenset[str] = frozenset({"get_my_squad"})


def _last_ok_or_last(calls: "list[dict[str, Any]]") -> "dict[str, Any]":
    ok = [e for e in calls if e.get("success")]
    return (ok or calls)[-1]


def composed_primary_call(trace: "Any") -> "dict[str, Any] | None":
    """The ``tool_calls_trace`` entry that owns the singular slot of a
    multi-tool turn, or ``None`` when the orchestrator's own slot stands.

    Only turns whose trace holds at least two DISTINCT tool names qualify.
    Three rules, in order:

    1. Composed (i93): one of the tools is in ``COMPOSITION_PRIMARY_TOOLS``
       -> that tool owns the slot, wherever the model put it.
    2. Gameweek anchor first (i131): the FIRST call is a
       ``GAMEWEEK_CONTEXT_TOOLS`` tool -> the first tool outside that set,
       in the model's order, owns the slot -- skipping ``SQUAD_CONTEXT_TOOLS``
       unless they are all that is left.
    3. Squad first (i131 follow-up): the FIRST call is a
       ``SQUAD_CONTEXT_TOOLS`` tool (whatever its status, no_team_connected
       included) -> the first tool outside both context sets owns the slot;
       with none, the orchestrator's slot (the squad) stands.

    The owning call is the LAST successful call of the owning tool (the one
    whose output the user saw described); with no successful one, the last
    call of it. Every other turn returns ``None`` so callers keep the
    orchestrator's own slot untouched -- this helper never invents an owner.
    """
    entries = [e for e in (trace or ()) if isinstance(e, dict) and e.get("name")]
    names = {e["name"] for e in entries}
    if len(names) < 2:
        return None
    primaries = [e for e in entries if e["name"] in COMPOSITION_PRIMARY_TOOLS]
    if primaries:
        return _last_ok_or_last(primaries)
    if entries[0]["name"] in GAMEWEEK_CONTEXT_TOOLS:
        answering = [e["name"] for e in entries if e["name"] not in GAMEWEEK_CONTEXT_TOOLS]
        if answering:
            owner = next((n for n in answering if n not in SQUAD_CONTEXT_TOOLS), answering[0])
            return _last_ok_or_last([e for e in entries if e["name"] == owner])
    if entries[0]["name"] in SQUAD_CONTEXT_TOOLS:
        context = GAMEWEEK_CONTEXT_TOOLS | SQUAD_CONTEXT_TOOLS
        answering = [e["name"] for e in entries if e["name"] not in context]
        if answering:
            return _last_ok_or_last([e for e in entries if e["name"] == answering[0]])
    return None


def _extract_fixture_outlook_meta(ro: "dict[str, Any]") -> "FixtureOutlookMeta | None":
    """Extract FixtureOutlookMeta from a get_fixture_outlook tool_output dict.

    Normalises both shapes: all-teams (``ro['teams']`` is a list) and
    single-team (``ro`` itself carries ``series``/``runs``/``verdict``).
    """
    try:
        raw_teams = ro.get("teams")
        if not isinstance(raw_teams, list):
            # Single-team shape → wrap into a one-element list.
            raw_teams = [ro] if ro.get("series") is not None else []

        def _team(t: dict) -> TeamOutlook:
            series = tuple(
                FixtureOutlookGW(
                    gameweek = int(gw.get("gameweek", 0)),
                    band     = (None if gw.get("band") is None else int(gw["band"])),
                    klass    = str(gw.get("klass", "")),
                    is_dgw   = bool(gw.get("is_dgw", False)),
                    is_bgw   = bool(gw.get("is_bgw", False)),
                    fixtures = tuple(
                        FixtureOutlookCell(
                            opponent_short = str(c.get("opponent_short", "?")),
                            is_home        = bool(c.get("is_home", False)),
                            band           = int(c.get("band", 3)),
                        )
                        for c in gw.get("fixtures", [])
                    ),
                )
                for gw in t.get("series", [])
            )
            runs = tuple(
                FixtureOutlookRun(
                    type      = str(r.get("type", "")),
                    start_gw  = int(r.get("start_gw", 0)),
                    end_gw    = int(r.get("end_gw", 0)),
                    length    = int(r.get("length", 0)),
                    intensity = str(r.get("intensity", "")),
                )
                for r in t.get("runs", [])
            )
            avg = t.get("avg_band")
            return TeamOutlook(
                team_short = str(t.get("team_short", "")),
                team_name  = str(t.get("team_name", "")),
                axis       = str(t.get("axis", ro.get("axis", "attack"))),
                avg_band   = (None if avg is None else float(avg)),
                verdict    = str(t.get("verdict", "")),
                series     = series,
                runs       = runs,
            )

        return FixtureOutlookMeta(
            axis             = str(ro.get("axis", "attack")),
            horizon          = int(ro.get("horizon", 0)),
            current_gameweek = ro.get("current_gameweek"),
            teams            = tuple(_team(t) for t in raw_teams),
            zonal_links      = _extract_zonal_links(ro.get("zonal_links")),
        )
    except Exception:  # noqa: BLE001
        return None


def _extract_zonal_links(raw: Any) -> "tuple[ZonalLink, ...]":
    """``zonal_links`` from the outlook output (at most 2); anything malformed is dropped."""
    if not isinstance(raw, list):
        return ()
    return tuple(
        ZonalLink(label=item["label"], send_text=item["send_text"])
        for item in raw[:2]
        if isinstance(item, dict) and isinstance(item.get("label"), str) and item["label"]
        and isinstance(item.get("send_text"), str) and item["send_text"]
    )


def _status_label_es(status: Any, locale: Locale = DEFAULT_LOCALE) -> str:
    """i151: the FPL availability word in the catalogue's language (es by default).

    Same unmapped-fallback as the text renderer: an unknown value is shown as
    it comes rather than guessed or blanked.
    """
    from .renderer import _localized_status_label  # noqa: PLC0415
    return _localized_status_label(str(status or ""), locale)


def _difficulty_label_es(label: Any, locale: Locale = DEFAULT_LOCALE) -> str:
    """i141: easy/moderate/hard in the catalogue's Spanish (fácil/moderado/difícil).

    Anything outside the enum passes through unchanged rather than being
    guessed.
    """
    from .catalogue import t  # noqa: PLC0415
    if label in ("easy", "moderate", "hard"):
        return t(f"difficulty_label.{label}", locale)
    return str(label or "")


def _position_noun_es(code: Any, fallback: Any, locale: Locale = DEFAULT_LOCALE) -> str:
    """i141: GKP/DEF/MID/FWD/ALL as the catalogue's Spanish plural noun.

    An unknown code keeps the tool's own label rather than a guess.
    """
    from .catalogue import t  # noqa: PLC0415
    if code in ("GKP", "DEF", "MID", "FWD", "ALL"):
        return t(f"position_noun.{code}", locale)
    return str(fallback or "")


def _extract_transfer_suggestion_meta(
    ro: "dict[str, Any]", locale: Locale = DEFAULT_LOCALE,
) -> "TransferSuggestionMeta | None":
    """Extract TransferSuggestionMeta from get_transfer_suggestion output.  Phase 2.6h."""
    try:
        picks = tuple(
            TransferSuggestionEntry(
                rank             = int(p.get("rank", 0)),
                web_name         = p.get("web_name", ""),
                team_short       = p.get("team_short", ""),
                position         = p.get("position", ""),
                now_cost         = int(p.get("now_cost", 0)),
                now_cost_m       = float(p.get("now_cost_m", 0.0)),
                form             = float(p.get("form", 0.0)),
                avg_fdr          = float(p.get("avg_fdr", 0.0)),
                # i141: the card shows it as it comes; the tool keeps the
                # easy/moderate/hard enum (renderer + model read it).
                difficulty_label = _difficulty_label_es(p.get("difficulty_label", ""), locale),
                composite_score  = float(p.get("composite_score", 0.0)),
                ownership        = float(p.get("ownership", 0.0)),
            )
            for p in ro.get("picks", [])
        )
        return TransferSuggestionMeta(
            position         = ro.get("position", "ALL"),
            # i141: shown as it comes on the card's scope line; the catalogue's
            # Spanish noun for the position code (the tool keeps its own label).
            position_label   = _position_noun_es(ro.get("position", "ALL"), ro.get("position_label", ""), locale),
            team_short       = ro.get("team_short"),       # Phase 2.6i
            team_name        = ro.get("team_name"),        # Phase 2.6i
            max_price        = ro.get("max_price"),
            horizon          = int(ro.get("horizon", 5)),
            top_n            = int(ro.get("top_n", 0)),
            picks            = picks,
        )
    except Exception:  # noqa: BLE001
        return None


def _extract_team_schedule_meta(ro: "dict[str, Any]") -> "TeamScheduleMeta | None":
    """Extract TeamScheduleMeta from get_team_schedule output.  Phase 2.6e.3."""
    try:
        def _fx(f: dict) -> TeamCalendarFixture:
            return TeamCalendarFixture(
                gameweek       = int(f.get("gameweek", 0)),
                opponent_short = f.get("opponent_short", "?"),
                is_home        = bool(f.get("is_home", False)),
                difficulty     = int(f.get("difficulty", 3)),
            )

        return TeamScheduleMeta(
            team_short       = ro.get("team_short", ""),
            team_name        = ro.get("team_name", ""),
            horizon          = int(ro.get("horizon", 5)),
            current_gameweek = ro.get("current_gameweek"),
            fixture_count    = int(ro.get("fixture_count", 0)),
            avg_fdr          = float(ro.get("avg_fdr", 0.0)),
            total_fdr        = int(ro.get("total_fdr", 0)),
            fixtures         = tuple(_fx(f) for f in ro.get("fixtures", [])),
            has_dgw          = bool(ro.get("has_dgw", False)),
            has_bgw          = bool(ro.get("has_bgw", False)),
            dgw_gameweeks    = tuple(int(g) for g in ro.get("dgw_gameweeks", [])),
            bgw_gameweeks    = tuple(int(g) for g in ro.get("bgw_gameweeks", [])),
        )
    except Exception:  # noqa: BLE001
        return None


# ---------------------------------------------------------------------------
# G1: Structured-metadata extraction helper
#
# Pure function — no side effects, no LLM calls.  Extracts every
# intent-specific structured-metadata field from a raw dispatcher output dict,
# gated on outcome == OUTCOME_OK.  Called from respond() and (from commit 2
# onward) from the harness_adapter for the ask_v2() path.
#
# Intents covered (complete list as of G1):
#   captain, captain_ranking, comparison, transfer, chip, fixture_run,
#   differential, player_form, injury_list, price_changes, team_calendar,
#   team_schedule, position_fixture_run, transfer_suggestion
# ---------------------------------------------------------------------------

def _extract_structured_meta(
    intent: str,
    raw_output: "dict[str, Any]",
    outcome: str,
    locale: Locale = DEFAULT_LOCALE,
) -> "dict[str, Any]":
    """Extract intent-specific structured metadata from a raw dispatcher output.

    Pure function — no side effects, no LLM calls, no I/O.  Every extraction
    sub-call degrades safely to ``None`` on any failure (the per-helper
    ``try/except`` guarantees this).

    Parameters
    ----------
    intent:
        The ``INTENT_*`` constant for the current turn.
    raw_output:
        The raw ``dict`` produced by the grounded dispatcher (``dr.raw_output``
        on the deterministic path; ``result.tool_output`` on the orch path).
    outcome:
        The ``OUTCOME_*`` constant for the current turn.  Extractions only
        run when ``outcome == OUTCOME_OK``; all fields return ``None``
        otherwise.

    Returns
    -------
    dict[str, Any]
        Keys match the corresponding ``FinalResponse`` field names:
        ``"comparison"``, ``"captain"``, ``"captain_ranking"``,
        ``"pool_source"``, ``"pool_size"``, ``"presentation"``,
        ``"squad_source"``,
        ``"transfer"``, ``"chip"``, ``"fixture_run"``, ``"differential"``,
        ``"player_form"``, ``"injury_list"``, ``"price_changes"``,
        ``"team_calendar"``, ``"team_schedule"``, ``"position_fixture_run"``,
        ``"transfer_suggestion"``, ``"zonal_opportunity"``, ``"player_snapshot"``.
        All values are ``None`` for intents / outcomes that do not populate
        the field.
    """
    ok = (outcome == OUTCOME_OK)

    comparison:              "ComparisonMeta | None"              = None
    captain:                 "CaptainScoreMeta | None"            = None
    captain_ranking:         "tuple[RankedCaptainEntry, ...] | None" = None
    pool_source:             "str | None"                         = None
    pool_size:               "int | None"                         = None
    presentation:            "dict[str, Any] | None"              = None
    squad_source:            "str | None"                         = None
    squad_excluded:          "tuple[SquadExcludedEntry, ...] | None" = None
    transfer:                "TransferMeta | None"                = None
    chip:                    "ChipAdviceMeta | None"              = None
    fixture_run:             "FixtureRunMeta | None"              = None
    differential:            "DifferentialPicksMeta | None"       = None
    player_form_meta:        "PlayerFormMeta | None"              = None
    injury_list_meta:        "InjuryListMeta | None"              = None
    price_changes_meta:      "PriceChangesMeta | None"            = None
    team_calendar_meta:      "TeamFixtureCalendarMeta | None"     = None
    team_schedule_meta:      "TeamScheduleMeta | None"            = None
    position_fixture_run_meta: "PositionFixtureRunMeta | None"    = None
    transfer_suggestion_meta:  "TransferSuggestionMeta | None"    = None
    fixture_outlook_meta:      "FixtureOutlookMeta | None"        = None
    zonal_opportunity_meta:    "DefensiveZonesMeta | None"        = None
    player_snapshot_meta:      "PlayerSnapshotMeta | None"        = None
    player_zonal_meta:         "PlayerZonalCardMeta | None"       = None
    team_card_meta:            "dict[str, Any] | None"            = None
    shot_map_meta:             "dict[str, Any] | None"            = None

    if ok:
        if intent == INTENT_COMPARE_PLAYERS:
            comparison = _extract_comparison_meta(raw_output)
        elif intent == INTENT_CAPTAIN_SCORE:
            captain = _extract_captain_meta(raw_output)
        elif intent == INTENT_RANK_CANDIDATES:
            captain_ranking = _extract_captain_ranking_meta(raw_output)
            pool_source = raw_output.get("pool_source")
            pool_size = raw_output.get("pool_size")
            presentation = raw_output.get("presentation")
            squad_source = raw_output.get("squad_source")
            if raw_output.get("pool_source") == "derived":
                squad_excluded = _extract_squad_excluded_meta(raw_output)
        elif intent == INTENT_TRANSFER_ADVICE:
            transfer = _extract_transfer_meta(raw_output)
        elif intent == INTENT_CHIP_ADVICE:
            chip = _extract_chip_meta(raw_output)
        elif intent == INTENT_PLAYER_FIXTURE_RUN:
            fixture_run = _extract_fixture_run_meta(raw_output)
        elif intent == INTENT_DIFFERENTIAL_PICKS:
            differential = _extract_differential_meta(raw_output)
        elif intent == INTENT_PLAYER_FORM:
            player_form_meta = _extract_player_form_meta(raw_output)
        elif intent == INTENT_INJURY_LIST:
            injury_list_meta = _extract_injury_list_meta(raw_output)
        elif intent == INTENT_PRICE_CHANGES:
            price_changes_meta = _extract_price_changes_meta(raw_output)
        elif intent == INTENT_TEAM_FIXTURE_CALENDAR:
            team_calendar_meta = _extract_team_calendar_meta(raw_output)
        elif intent == INTENT_TEAM_SCHEDULE:
            team_schedule_meta = _extract_team_schedule_meta(raw_output)
        elif intent == INTENT_POSITION_FIXTURE_RUN:
            position_fixture_run_meta = _extract_position_fixture_run_meta(raw_output)
        elif intent == INTENT_TRANSFER_SUGGESTION:
            transfer_suggestion_meta = _extract_transfer_suggestion_meta(raw_output, locale)
        elif intent == INTENT_FIXTURE_OUTLOOK:
            fixture_outlook_meta = _extract_fixture_outlook_meta(raw_output)
        elif intent == INTENT_ZONAL_OPPORTUNITY:
            zonal_opportunity_meta = _extract_zonal_opportunity_meta(raw_output)
        elif intent == INTENT_PLAYER_SNAPSHOT:
            player_snapshot_meta = _extract_player_snapshot_meta(raw_output, locale)
        elif intent == INTENT_PLAYER_ZONAL_OUTLOOK:
            player_zonal_meta = _extract_player_zonal_card(raw_output)
        elif intent == INTENT_TEAM_CARD:
            team_card_meta = raw_output.get("team_card")
        elif intent == INTENT_TEAM_SHOT_MAP:
            shot_map_meta = raw_output.get("shot_map")

    result: "dict[str, Any]" = {
        "comparison":           comparison,
        "captain":              captain,
        "captain_ranking":      captain_ranking,
        "pool_source":          pool_source,
        "pool_size":            pool_size,
        "presentation":         presentation,
        "squad_source":         squad_source,
        "squad_excluded":       squad_excluded,
        "transfer":             transfer,
        "chip":                 chip,
        "fixture_run":          fixture_run,
        "differential":         differential,
        "player_form":          player_form_meta,
        "injury_list":          injury_list_meta,
        "price_changes":        price_changes_meta,
        "team_calendar":        team_calendar_meta,
        "team_schedule":        team_schedule_meta,
        "position_fixture_run": position_fixture_run_meta,
        "transfer_suggestion":  transfer_suggestion_meta,
        "fixture_outlook":      fixture_outlook_meta,
        "zonal_opportunity":    zonal_opportunity_meta,
        "player_snapshot":      player_snapshot_meta,
        "player_zonal":         player_zonal_meta,
        "team_card":            team_card_meta,
        "shot_map":             shot_map_meta,
    }
    # Track A: additive renderable generic card, composed only from the
    # deterministic metadata just built (never LLM text).  Returns None for
    # non-ok outcomes, excluded intents, or missing metadata.
    result["generic_card"] = build_generic_card(intent, result, raw_output, outcome, locale)
    return result


# ---------------------------------------------------------------------------
# Orch-4d: shared squad_context override helper
#
# Applies budget_constraint, hit_warning, and chip_unavailable post-processing
# to (transfer, chip, final_text) for BOTH the deterministic and orch-success
# paths.  Centralising the logic here eliminates semantic drift between paths.
#
# Override semantics (unchanged from Phase 8e1/8e2 deterministic policy):
#   budget_constraint  — hard block; replaces final_text when price_delta > itb
#   hit_warning        — advisory; sets flag only, final_text unchanged
#   chip_unavailable   — hard block; replaces final_text when chip not available
# ---------------------------------------------------------------------------

#: i137: the chip names the user sees on the chip card (fpl-ui
#: components/intents/ChipCard.tsx CHIP_LABELS), with the article and object
#: pronoun each one takes. Pinned to the TSX by test_i137. Chip names stay in
#: English, as FPL calls them (Leo, 2026-10-04); all take "el ... lo".
_CHIP_LABEL_ES: dict[str, tuple[str, str, str]] = {
    "triple_captain": ("el", "Triple Captain", "lo"),
    "wildcard":       ("el", "Wildcard", "lo"),
    "bench_boost":    ("el", "Bench Boost", "lo"),
    "free_hit":       ("el", "Free Hit", "lo"),
}

_CHIP_UNAVAILABLE_PLANNING: str = "Para planificar, esta es la lectura de la jornada:"

#: i139: same treatment for the budget block (Leo, via review 2026-10-04).
_BUDGET_PLANNING: str = "Para planificar, este es el análisis del cambio:"

# i144: the availability decision lives in chip_availability, shared with the
# chip tool so the model writes knowing the chip is spent. The private names
# below are kept as aliases for the code and tests that used them (i137/i140).
from .chip_availability import (  # noqa: E402
    CHIP_API_NAME as _CHIP_API_NAME,
    STATUS_USED as _CHIP_STATUS_USED,
    chip_return_gw as _chip_return_gw,
    chip_used_gw as _chip_used_gw,
    chip_window_availability as _chip_window_availability,
    chip_windows as _chip_windows,
    decide_chip_availability,
)


def _target_gw(chip: "ChipAdviceMeta", bootstrap: "dict[str, Any] | None") -> "int | None":
    """i140 alias: the chip advice's gw, else FPL's next / current event."""
    from .chip_availability import target_gw  # noqa: PLC0415
    return target_gw(chip.gw, bootstrap)


def _chip_unavailable_text(
    chip_name: str,
    squad_context: "dict[str, Any]",
    bootstrap: "dict[str, Any] | None",
    planning_text: str,
    used_gw: "int | None" = None,
) -> str:
    """i137: when the chip was already played, say when and when it comes back.

    Replaces the old English literal ("Chip unavailable: … is not in your chips
    remaining."), which also threw away the composed answer. Both gameweeks
    are read, never invented: the use from ``squad_context.chips_used``, the
    return from the bootstrap's chip windows; a missing one gives the sentence
    without its number. The turn's own answer stays below as planning.
    """
    article, label, pronoun = _CHIP_LABEL_ES.get(chip_name, ("el", chip_name, "lo"))
    if used_gw is None:
        # i140: the window decision passes the use inside the target window;
        # the chips_remaining fallback names the latest use, as i137 did.
        used_gw = _chip_used_gw(chip_name, squad_context.get("chips_used"))
    if used_gw is None:
        lead = f"Ya usaste {article} {label}, así que ahora no {pronoun} tienes disponible."
    else:
        lead = f"Ya usaste {article} {label} en la GW{used_gw}."
        return_gw = _chip_return_gw(chip_name, used_gw, bootstrap)
        if return_gw is not None:
            lead += f" Vuelves a tener{pronoun} desde la GW{return_gw}."
    body = (planning_text or "").strip()
    return f"{lead}\n\n{_CHIP_UNAVAILABLE_PLANNING}\n\n{body}" if body else lead


def _apply_squad_overrides(
    *,
    transfer: "TransferMeta | None",
    chip: "ChipAdviceMeta | None",
    final_text: str,
    squad_context: "dict[str, Any] | None",
    bootstrap: "dict[str, Any] | None" = None,
) -> "tuple[TransferMeta | None, ChipAdviceMeta | None, str]":
    """Apply squad_context hard-block and advisory overrides post-metadata-build.

    Shared by ``respond()`` (deterministic path) so that override
    semantics are consistent across all session and direct-call paths.

    Parameters
    ----------
    transfer:
        Populated ``TransferMeta`` from the current turn, or ``None``.
    chip:
        Populated ``ChipAdviceMeta`` from the current turn, or ``None``.
    final_text:
        Current ``final_text`` string before overrides.
    squad_context:
        Optional per-turn squad state dict.  ``None`` disables all overrides.
    bootstrap:
        i137: optional; only its ``chips`` windows are read, to say when a
        used chip comes back. ``None`` gives the sentence without that GW.

    Returns
    -------
    (transfer, chip, final_text)
        Tuple with overrides applied.  Unchanged if ``squad_context`` is
        ``None`` or no override condition fires.
    """
    _squad           = squad_context or {}
    _itb             = _squad.get("itb")              # tenths of £, optional
    _chips_remaining = _squad.get("chips_remaining")  # list[str] or None
    _free_transfers  = _squad.get("free_transfers")   # int or None

    # ------------------------------------------------------------------ budget
    if transfer is not None and _itb is not None:
        if transfer.price_delta > _itb:
            price_m  = transfer.price_delta / 10.0
            itb_m    = float(_itb) / 10.0
            # i139: Spanish lead, and the turn's own answer kept below as
            # planning (it used to replace the whole answer, in English).
            lead = (
                f"No te alcanza el presupuesto: {transfer.player_in} cuesta "
                f"+\u00a3{price_m:.1f}m m\u00e1s y tienes \u00a3{itb_m:.1f}m en el banco."
            )
            body = (final_text or "").strip()
            final_text = f"{lead}\n\n{_BUDGET_PLANNING}\n\n{body}" if body else lead
            transfer = TransferMeta(
                player_out=transfer.player_out,
                player_in=transfer.player_in,
                recommendation=transfer.recommendation,
                score_delta=transfer.score_delta,
                price_delta=transfer.price_delta,
                reasons=transfer.reasons,
                budget_constraint=True,
            )

    # ---------------------------------------------------------------- hit_warn
    # Advisory only — sets flag, does NOT override final_text.
    # Fires exclusively when free_transfers==1 AND recommendation==marginal_transfer_in.
    if (
        transfer is not None
        and _free_transfers == 1
        and transfer.recommendation == "marginal_transfer_in"
    ):
        transfer = TransferMeta(
            player_out=transfer.player_out,
            player_in=transfer.player_in,
            recommendation=transfer.recommendation,
            score_delta=transfer.score_delta,
            price_delta=transfer.price_delta,
            reasons=transfer.reasons,
            budget_constraint=transfer.budget_constraint,
            hit_warning=True,
        )

    # --------------------------------------------------------- chip_unavailable
    # i140: decided per FPL window (bootstrap chips + chips_used) when both are
    # there; otherwise the chips_remaining rule, and the log says why. i144:
    # the decision is chip_availability's -- the same one the chip tool used.
    if chip is not None:
        decision = decide_chip_availability(chip.chip, squad_context, bootstrap, chip.gw)
        if decision["status"] == _CHIP_STATUS_USED:
            final_text = _chip_unavailable_text(
                chip.chip, _squad, bootstrap, final_text, used_gw=decision["used_gw"],
            )
            chip = ChipAdviceMeta(
                chip=chip.chip,
                recommendation=chip.recommendation,
                gw=chip.gw,
                signal_value=chip.signal_value,
                signal_label=chip.signal_label,
                top_player=chip.top_player,
                evaluated_player=chip.evaluated_player,
                chip_unavailable=True,
            )

    return transfer, chip, final_text



# ---------------------------------------------------------------------------
# Orch-4a/4b/4d: orchestration result -> FinalResponse mapper
#
# NOTE (G2): The Orch-4a gate in respond() was removed in mcp-graduation G2.
# This function is retained because run_phase_orch4a_tests.py and
# run_phase_orch4b_tests.py import and call it directly.  It is dead from
# the respond() perspective (respond() no longer calls it) but alive as a
# tested public interface of this module.  Removal is deferred to a follow-on
# branch that retires those test suites.
# ---------------------------------------------------------------------------

def _orch_result_to_final_response(
    result: OrchestratorResult,
    *,
    include_debug: bool = False,
    squad_context: "dict[str, Any] | None" = None,
) -> "FinalResponse":
    """Map a successful ``OrchestratorResult`` to a ``FinalResponse``.

    Called only when ``result.outcome == ORCH_OUTCOME_OK``.  Structured
    metadata fields are populated from ``result.tool_output`` using the same
    extraction helpers as the deterministic path.  Each helper degrades
    safely to ``None`` when required fields are absent — no exceptions escape.

    Squad-context overrides (budget_constraint, hit_warning, chip_unavailable)
    are applied via :func:`_apply_squad_overrides` so that orch-success
    responses honour the same hard-block and advisory rules as the
    deterministic path (Orch-4d parity).

    Parameters
    ----------
    result:
        A successful ``OrchestratorResult`` (outcome == ORCH_OUTCOME_OK).
    include_debug:
        When ``True``, populate a minimal ``FinalResponseDebug`` from
        orchestration fields (no review/violations data available).
    squad_context:
        Optional per-turn squad state dict forwarded from ``respond()``.
        ``None`` disables all overrides (default).

    Returns
    -------
    FinalResponse
        Contract-compliant response.  ``final_text`` is the grounded
        orchestrated answer with any applicable squad overrides applied.
        ``llm_used`` mirrors ``result.llm_used``.
        Structured metadata fields are populated for applicable intents.
    """
    # i93: a composed turn (calendar + players in one round) keeps the
    # calendar call as its singular slot, whatever order the model used.
    _primary   = composed_primary_call(getattr(result, "tool_calls_trace", None))
    _tool      = _primary["name"] if _primary else result.tool_chosen
    intent     = _TOOL_TO_INTENT.get(_tool or "", INTENT_UNSUPPORTED)
    ro         = dict(_primary.get("output") or {}) if _primary else result.tool_output
    final_text = result.answer_text

    # Populate intent-specific structured metadata from grounded tool_output.
    # Dispatched by intent so only the relevant helper runs.
    comparison:      "ComparisonMeta | None"                 = None
    captain:         "CaptainScoreMeta | None"               = None
    captain_ranking: "tuple[RankedCaptainEntry, ...] | None" = None
    pool_source:     "str | None"                            = None
    pool_size:       "int | None"                            = None
    presentation:    "dict[str, Any] | None"                 = None
    squad_source:    "str | None"                            = None
    squad_excluded:  "tuple[SquadExcludedEntry, ...] | None" = None
    transfer:        "TransferMeta | None"                   = None
    chip:            "ChipAdviceMeta | None"                 = None
    fixture_run:     "FixtureRunMeta | None"                 = None
    differential:    "DifferentialPicksMeta | None"          = None
    fixture_outlook: "FixtureOutlookMeta | None"             = None
    zonal_opportunity: "DefensiveZonesMeta | None"           = None
    player_zonal: "PlayerZonalCardMeta | None"               = None

    if intent == INTENT_CAPTAIN_SCORE:
        captain = _extract_captain_meta(ro)
    elif intent == INTENT_RANK_CANDIDATES:
        captain_ranking = _extract_captain_ranking_meta(ro)
        pool_source = ro.get("pool_source")
        pool_size = ro.get("pool_size")
        presentation = ro.get("presentation")
        squad_source = ro.get("squad_source")
        if ro.get("pool_source") == "derived":
            squad_excluded = _extract_squad_excluded_meta(ro)
    elif intent == INTENT_COMPARE_PLAYERS:
        comparison = _extract_comparison_meta(ro)
    elif intent == INTENT_TRANSFER_ADVICE:
        transfer = _extract_transfer_meta(ro)
    elif intent == INTENT_CHIP_ADVICE:
        chip = _extract_chip_meta(ro)
    elif intent == INTENT_PLAYER_FIXTURE_RUN:
        fixture_run = _extract_fixture_run_meta(ro)
    elif intent == INTENT_DIFFERENTIAL_PICKS:
        differential = _extract_differential_meta(ro)
    elif intent == INTENT_FIXTURE_OUTLOOK:
        fixture_outlook = _extract_fixture_outlook_meta(ro)
    elif intent == INTENT_ZONAL_OPPORTUNITY:
        zonal_opportunity = _extract_zonal_opportunity_meta(ro)
    elif intent == INTENT_PLAYER_ZONAL_OUTLOOK:
        player_zonal = _extract_player_zonal_card(ro)

    # Orch-4d: apply squad_context overrides (budget, hit_warning, chip_unavail)
    # using the same shared helper as the deterministic path for parity.
    transfer, chip, final_text = _apply_squad_overrides(
        transfer=transfer,
        chip=chip,
        final_text=final_text,
        squad_context=squad_context,
    )

    debug: "FinalResponseDebug | None" = None
    if include_debug:
        debug = FinalResponseDebug(
            llm_text=final_text,
            response_text=final_text,
            violations=(),
            prompt_used="",          # not captured in orchestrator path
            model=result.model,
            resolver=None,
            classification_source="orchestrator",  # marks orch path in debug
        )

    return FinalResponse(
        final_text=final_text,
        outcome=OUTCOME_OK,
        supported=True,
        intent=intent,
        review_passed=True,          # orchestrator output is always grounded
        llm_used=result.llm_used,
        debug=debug,
        comparison=comparison,
        captain=captain,
        captain_ranking=captain_ranking,
        pool_source=pool_source,
        pool_size=pool_size,
        presentation=presentation,
        squad_source=squad_source,
        squad_excluded=squad_excluded,
        transfer=transfer,
        chip=chip,
        fixture_run=fixture_run,
        differential=differential,
        fixture_outlook=fixture_outlook,   # Track D / FI4
        zonal_opportunity=zonal_opportunity,  # T4b
        player_zonal=player_zonal,
        orch_outcome=ORCH_OUTCOME_OK,  # Orch-4c: audit — orch path was used
        total_tokens=result.total_tokens,
    )


# ---------------------------------------------------------------------------
# Public entrypoint
# ---------------------------------------------------------------------------

_FI_TOOL_NAMES = frozenset(
    {
        "get_expected_minutes",
        "get_tactical_role",
        "get_fixture_context",
        "get_player_intelligence",
    }
)


def _evidence_from_wire(value: Any) -> tuple[EvidenceItem, ...] | None:
    """Restore the immutable FI evidence tuple without changing its order."""
    if value is None:
        return None
    return tuple(
        EvidenceItem(
            code=item["code"],
            label=item["label"],
            subject_type=SubjectType(item["subject_type"]),
            subject_id=item["subject_id"],
            fixture_id=item.get("fixture_id"),
            impact=item["impact"],
            direction=EvidenceDirection(item["direction"]),
            confidence=item["confidence"],
            basis=SignalBasis(item["basis"]),
            summary=item["summary"],
            source_features=tuple(item["source_features"]),
            model_version=item["model_version"],
            calculated_at=item["calculated_at"],
        )
        for item in value
    )


def _try_football_intelligence_response(
    user_message: str,
    bootstrap: dict[str, Any],
    *,
    client: Any,
    candidate_inputs: dict[str, Any] | None,
    candidates_list: list[dict[str, Any]] | None,
    api_key: str | None,
    classifier_client: Any,
    locale: Locale = DEFAULT_LOCALE,
    raw_question: str | None = None,
) -> FinalResponse | None:
    """Use the shared FI harness path when the FI flag selects an FI tool."""
    from .orch_config import is_football_intelligence_enabled

    if not is_football_intelligence_enabled():
        return None

    from .harness import ask_v2

    result = ask_v2(
        user_message,
        bootstrap,
        candidate_inputs=candidate_inputs,
        candidates_list=candidates_list,
        classifier_client=classifier_client,
        orch_client=client,
        orch_api_key=api_key,
        _enrich_existing_intents=False,
        locale=locale,
        raw_question=raw_question,
    )
    selected_tool = result.get("selected_tool")
    if selected_tool not in _FI_TOOL_NAMES:
        return None

    routing_trace = result.get("routing_trace") or {}
    tokens = result.get("tokens") or {}
    return FinalResponse(
        final_text=result["answer_text"],
        outcome=result.get("outcome", OUTCOME_OK),
        supported=result.get("outcome") != "unsupported",
        intent=_TOOL_TO_INTENT.get(selected_tool, INTENT_UNSUPPORTED),
        review_passed=True,
        llm_used=False,
        debug=None,
        orch_outcome=routing_trace.get("orchestrator_outcome"),
        total_tokens=int(tokens.get("total", 0)),
        evidence=_evidence_from_wire(result.get("evidence")),
    )


def _player_snapshot_response_from_raw(
    raw_output: dict[str, Any],
    *,
    include_debug: bool,
    resolver_debug: ResolverDebug | None = None,
    locale: Locale = DEFAULT_LOCALE,
) -> FinalResponse:
    """Build the shared rich-card response from a snapshot tool result."""
    from .renderer import render
    from .suggestions import player_disambiguation_suggestions

    outcome = str(raw_output.get("status") or "error")
    final_text = render("get_player_snapshot", raw_output, locale=locale)
    meta = _extract_structured_meta(INTENT_PLAYER_SNAPSHOT, raw_output, outcome, locale)
    suggestions = (
        player_disambiguation_suggestions(raw_output.get("candidates", []))
        if outcome == "ambiguous"
        else None
    )
    debug = None
    if include_debug:
        debug = FinalResponseDebug(
            llm_text=final_text,
            response_text=final_text,
            violations=(),
            prompt_used="",
            model="none",
            resolver=resolver_debug,
            classification_source=None,
        )
    result = FinalResponse(
        final_text=final_text,
        outcome=outcome,
        supported=True,
        intent=INTENT_PLAYER_SNAPSHOT,
        review_passed=True,
        llm_used=False,
        debug=debug,
        player_snapshot=meta["player_snapshot"],
        generic_card=meta["generic_card"],
        suggestions=suggestions,
        route_source="deterministic",
    )
    try:
        _telemetry.record_response(
            intent=result.intent,
            outcome=result.outcome,
            route_source=result.route_source,
            classifier_confidence=None,
            supported=result.supported,
            clarification_asked=False,
        )
    except Exception:  # noqa: BLE001
        pass
    return result


def respond_to_selected_player_id(
    player_id: int,
    bootstrap: dict[str, Any],
    *,
    include_debug: bool = False,
    locale: Locale = DEFAULT_LOCALE,
) -> FinalResponse:
    """Execute a wizard selection by stable id with no name/LLM fallback."""
    from .get_player_snapshot import get_player_snapshot

    raw_output = get_player_snapshot(player_id, bootstrap=bootstrap)
    return _player_snapshot_response_from_raw(
        raw_output, include_debug=include_debug, locale=locale,
    )


def _try_deterministic_player_lookup_response(
    user_message: str,
    bootstrap: dict[str, Any],
    *,
    include_debug: bool,
    resolver_debug: ResolverDebug | None,
    intent_hint: str | None,
    allow_explicit_not_found: bool = False,
    locale: Locale = DEFAULT_LOCALE,
) -> FinalResponse | None:
    """Return a rich deterministic player response, or fall through unchanged."""
    # Accepted intent hints are specialized and retain priority over a general
    # bare-name probe. Unknown hints are ignored by the dispatcher, so they
    # must not suppress deterministic lookup on the session path either.
    from .dispatcher import INTENT_HINT_ALLOWLIST

    if intent_hint in INTENT_HINT_ALLOWLIST:
        return None

    from .player_lookup import classify_player_lookup, execute_player_lookup
    from .get_player_snapshot import get_player_snapshot
    from .bare_team import bare_team, player_matches_exactly, team_card_output, team_chip

    from .shot_map_request import read_request

    mapped = read_request(user_message, bootstrap)
    if mapped is not None:
        return _shot_map_response(mapped, bootstrap, locale, include_debug=include_debug,
                                  resolver_debug=resolver_debug)

    decision = classify_player_lookup(user_message, bootstrap)
    club = bare_team(user_message, bootstrap)
    if club is not None and not player_matches_exactly(decision):
        card_output = team_card_output(club, bootstrap, locale)
        if card_output is not None:
            return _card_only_response(INTENT_TEAM_CARD, card_output["team_name"], include_debug=include_debug,
                                       resolver_debug=resolver_debug, team_card=card_output["team_card"])
    explicit_not_found = (
        allow_explicit_not_found
        and decision.explicit
        and decision.status == "not_found"
        and decision.query is not None
    )
    if not decision.terminal and not explicit_not_found:
        return None

    if explicit_not_found:
        raw_output = get_player_snapshot(decision.query, bootstrap=bootstrap)
    else:
        raw_output = execute_player_lookup(decision, bootstrap)
    response = _player_snapshot_response_from_raw(
        raw_output,
        include_debug=include_debug,
        resolver_debug=resolver_debug,
        locale=locale,
    )
    return response if club is None else replace(response, team_chip=team_chip(club))


def _shot_map_response(request: Any, bootstrap: dict[str, Any], locale: Locale, *,
                       include_debug: bool = False, resolver_debug: ResolverDebug | None = None) -> FinalResponse:
    from .shot_map_request import answer

    output = answer(request, bootstrap, locale)
    if output["status"] == "ok":
        return _card_only_response(INTENT_TEAM_SHOT_MAP, output["answer_text"], include_debug=include_debug,
                                   resolver_debug=resolver_debug, shot_map=output["shot_map"])
    return FinalResponse(final_text=output["answer_text"], outcome=output["status"],
                         supported=output["status"] != "needs_clarification",
                         intent=INTENT_TEAM_SHOT_MAP, review_passed=True, llm_used=False,
                         clarification_asked=output["status"] == "needs_clarification", route_source="deterministic")


def _card_only_response(
    intent: str,
    final_text: str,                       # the club's name: every figure is on the card under it
    *,
    include_debug: bool,
    resolver_debug: ResolverDebug | None,
    **card: Any,
) -> FinalResponse:
    """The session answer that is a deterministic card (a bare club name, a shot map)."""
    debug = None
    if include_debug:
        debug = FinalResponseDebug(
            llm_text=final_text, response_text=final_text, violations=(), prompt_used="",
            model="none", resolver=resolver_debug, classification_source=None,
        )
    result = FinalResponse(
        final_text=final_text, outcome=OUTCOME_OK, supported=True, intent=intent,
        review_passed=True, llm_used=False, debug=debug, route_source="deterministic", **card,
    )
    try:
        _telemetry.record_response(
            intent=result.intent, outcome=result.outcome, route_source=result.route_source,
            classifier_confidence=None, supported=True, clarification_asked=False,
        )
    except Exception:  # noqa: BLE001
        pass
    return result


# Branches where an LLM ran somewhere in the pipeline (mirrors
# harness_adapter._LLM_BRANCHES exactly — kept as a separate constant because
# final_response.py must not import harness_adapter.py, see the docstring on
# _try_session_orchestration_response below).
_SESSION_LLM_BRANCHES: frozenset[str] = frozenset({"orchestrator", "classifier_rewrite"})


def _web_search_payload(result: dict[str, Any], answer_text: str) -> "dict[str, Any] | None":
    from .search_web import web_search_payload  # noqa: PLC0415  (same projection as /ask)

    return web_search_payload(result, answer_text)


def _try_session_orchestration_response(
    user_message: str,
    bootstrap: dict[str, Any],
    *,
    client: Any,
    api_key: str | None,
    candidate_inputs: dict[str, Any] | None,
    candidates_list: list[dict[str, Any]] | None,
    classifier_client: Any,
    include_debug: bool,
    resolver_debug: ResolverDebug | None,
    squad_context: dict[str, Any] | None,
    intent_hint: str | None,
    locale: Locale = DEFAULT_LOCALE,
    raw_question: str | None = None,
    web_search_enabled: bool = False,
) -> FinalResponse | None:
    """Route a session turn through the unified ``ask_v2()`` pipeline.

    G2 (session/ask parity fix): for a plain-text session turn (no
    ``intent_hint``, orchestrator enabled -- i.e. every real free-text chat
    question in production), this is now the ONLY session routing path (see
    ``ConversationSession.respond()``). It used to return ``None`` whenever
    ``ask_v2()``'s ladder resolved through anything other than the
    ``"orchestrator"`` branch, letting the caller fall through to the legacy
    ``ask_llm_safe()`` pipeline. That legacy pipeline renders a single
    deterministic tool's raw output with no LLM synthesis turn -- it produced
    user-visible dumps like "Jornada actual: GW1 (in_progress)..." for
    questions the model answered sensibly through ``POST /ask``, which always
    routes through ``ask_v2()`` regardless of branch. This helper now mirrors
    that unconditionally for sessions too on the branch dimension, so both
    endpoints take the same routing path and never diverge on branch alone.

    Two early-outs are DELIBERATELY PRESERVED unchanged (do not remove --
    see ``test_valid_specialized_session_intent_hint_retains_priority`` and
    ``test_unavailable_session_explicit_miss_never_emits_legacy_resolve``):

    * ``intent_hint in INTENT_HINT_ALLOWLIST``: ``ask_v2()`` has no
      ``intent_hint`` parameter and no deterministic full-intent ladder for
      hint-driven text (e.g. "captain score for Haaland") -- only the legacy
      dispatcher pipeline resolves those without an LLM call, via
      ``dispatcher._try_route_with_hint()`` inside ``ask_llm_safe()``. The
      production bug this fixes is about free-text chat questions, which
      never carry an ``intent_hint``, so deferring hinted calls to the
      legacy pipeline is not a parity gap for that bug.
    * ``not is_orch_enabled()``: when the orchestrator is administratively
      disabled, the legacy pipeline's explicit-not-found player lookup
      (``_try_deterministic_player_lookup_response(allow_explicit_not_found=True)``)
      is the only path that still answers "tell me about <retired player>"
      -type questions without an LLM. ``ask_v2()`` has no equivalent
      LLM-free fallback for that case.

    The outcome/supported/review_passed/llm_used/route_source/orch_outcome
    projection below is a deliberate DUPLICATE of
    ``harness_adapter.to_ask_response()``'s equivalent steps -- not a shared
    import, because ``final_response.py`` sits below ``fpl_server.py`` in the
    dependency graph (many unit tests import it directly without ever
    touching FastAPI) and must not import ``harness_adapter.py``, which is
    only ever called from ``fpl_server.py`` itself at request time. Keep the
    two projections in sync; the /ask-vs-/session parity test pins the drift.
    """
    from .dispatcher import INTENT_HINT_ALLOWLIST, _CLASSIFIER_HIGH_CONFIDENCE
    from .orch_config import is_orch_enabled

    if intent_hint in INTENT_HINT_ALLOWLIST or not is_orch_enabled():
        return None

    from .harness import ask_v2
    from .prompt_registry import get_prompt_spec

    result = ask_v2(
        user_message,
        bootstrap,
        candidate_inputs=candidate_inputs,
        candidates_list=candidates_list,
        classifier_client=classifier_client,
        orch_client=client,
        orch_api_key=api_key,
        _enrich_existing_intents=False,
        locale=locale,
        # Brief 0a: the user's text untouched (``user_message`` may be the
        # session resolver's rewrite).
        raw_question=raw_question,
        # The turn's web toggle, decided at the HTTP boundary with /ask's rule.
        web_search_enabled=web_search_enabled,
    )

    routing_trace: dict[str, Any] = dict(result.get("routing_trace") or {})
    branch: str = routing_trace.get("branch", "unsupported")

    # ---- squad overrides (mirrors harness_adapter.to_ask_response step 1) ----
    transfer = result.get("transfer")
    chip = result.get("chip")
    answer_text: str = str(result.get("answer_text") or "")
    if squad_context is not None and (transfer is not None or chip is not None):
        transfer, chip, answer_text = _apply_squad_overrides(
            transfer=transfer,
            chip=chip,
            final_text=answer_text,
            squad_context=squad_context,
            bootstrap=bootstrap,  # i137: chip windows
        )

    # ---- intent derivation (mirrors harness_adapter.to_ask_response step 2) ----
    selected_tool: str | None = result.get("selected_tool")
    prompt_name: str | None = result.get("prompt_name")
    prompt_spec = get_prompt_spec(prompt_name) if prompt_name else None
    explicit_intent = result.get("intent")
    if explicit_intent is not None:
        intent: str = explicit_intent
    elif selected_tool is not None:
        intent = _TOOL_TO_INTENT.get(selected_tool, INTENT_UNSUPPORTED)
    elif result.get("medium_gate_intent") is not None:
        intent = result["medium_gate_intent"]
    elif prompt_spec is not None:
        intent = prompt_spec.workflow_intent
    else:
        intent = INTENT_UNSUPPORTED

    # ---- outcome / supported (mirrors harness_adapter.to_ask_response step 3) ----
    raw_outcome: str = str(result.get("outcome") or "unsupported")
    kind: str = result.get("kind", "")
    if raw_outcome == "unsupported" and branch == "unsupported" and kind == "text":
        outcome: str = "unsupported_intent"
    else:
        outcome = raw_outcome
    supported: bool = outcome not in ("unsupported", "unsupported_intent", "needs_clarification", "condition_not_applied")

    # A structured answer supplies its own clarification.
    query_block = result.get("query")
    if outcome == "needs_clarification" and query_block is None and intent != INTENT_TEAM_SHOT_MAP:
        answer_text = _clarification_text_for_intent(intent, locale)

    # ---- semantic-shift fields (mirrors harness_adapter.to_ask_response step 4) ----
    # i127: same projection as harness_adapter (orchestrator branches carry it).
    llm_used: bool = bool(result["llm_used"]) if "llm_used" in result else branch in _SESSION_LLM_BRANCHES
    review_passed: bool = bool(routing_trace.get("grounded", False)) or (
        outcome not in ("unsupported", "unsupported_intent", "condition_not_applied")
    )

    # ---- route_source (mirrors harness_adapter.to_ask_response step 5) ----
    classification_source = routing_trace.get("classification_source")
    if classification_source == "intent_hint":
        route_source: str | None = "intent_hint"
    elif branch == "classifier_rewrite":
        conf = routing_trace.get("classifier_confidence")
        if conf is not None and conf >= _CLASSIFIER_HIGH_CONFIDENCE:
            route_source = "llm_classifier_high"
        elif conf is not None:
            route_source = "llm_classifier_medium"
        else:
            route_source = "llm_classifier"
    elif branch == "route":
        route_source = "deterministic"
    else:
        route_source = None
    classifier_confidence: float | None = routing_trace.get("classifier_confidence")
    route_conflict = False  # M3 ladder is strict-order; conflicts cannot arise post-graduation.

    clarification_asked: bool = outcome == "needs_clarification"

    orch_outcome: str | None = (
        routing_trace.get("orchestrator_outcome") if branch == "orchestrator" else None
    )

    if query_block is not None:
        projected = project_query(query_block)
        supported, review_passed = projected["supported"], projected["review_passed"]
        clarification_asked = projected["clarification_asked"]

    debug = None
    if include_debug:
        debug = FinalResponseDebug(
            llm_text=answer_text,
            response_text=answer_text,
            violations=(),
            prompt_used="",
            model=str(result.get("orchestrator_model") or ""),
            resolver=resolver_debug,
            classification_source=classification_source or branch,
        )
    suggestions = result.get("player_suggestions")
    suggestion_items = (
        tuple(Suggestion(**item) for item in suggestions) if suggestions else None
    )
    tokens = result.get("tokens") or {}
    # i80/i36: keep what ask_v2() produced, unreconstructed, for the HTTP
    # layer: the audit line and the debug bundle read from this dict, never
    # from a literal. tool_calls uses the same projection POST /ask applies.
    from .audit import tool_calls_from_ask_v2  # noqa: PLC0415  (leaf module)
    orchestration: dict[str, Any] = {
        "routing_trace": routing_trace,
        "tokens":        tokens,
        "selected_tool": selected_tool,
        "tool_calls":    tool_calls_from_ask_v2(result),
        # i105: read off the same dict; absent keys (deterministic branches,
        # orchestrator unreachable) read as None, never as a default provider.
        "provider":      result.get("orchestrator_provider"),
        "model":         result.get("orchestrator_model"),
        # i106: same dict, same two keys the /ask audit line reads.
        "final_text_guard_reason": result.get("final_text_guard_reason"),
        "guarded_raw_answer_text": result.get("guarded_raw_answer_text"),
        # The ranking-card prose rule: enum, dropped-line count and the original text (audit line only).
        "card_prose_reason": result.get("card_prose_reason"),
        "card_prose_dropped_lines": result.get("card_prose_dropped_lines"),
        "card_prose_raw_answer_text": result.get("card_prose_raw_answer_text"),
    }
    response = FinalResponse(
        final_text=answer_text,
        outcome=outcome,
        supported=supported,
        intent=intent,
        review_passed=review_passed,
        llm_used=llm_used,
        debug=debug,
        # i36: /ask projects this from routing_trace (harness_adapter step 8);
        # the session path never did, so SessionAskResponse.synthesis_turn was
        # always null on follow-up turns. Same source, same projection.
        synthesis_turn=routing_trace.get("synthesis_turn"),
        comparison=result.get("comparison"),
        captain=result.get("captain"),
        captain_ranking=result.get("captain_ranking"),
        pool_source=result.get("pool_source"),
        pool_size=result.get("pool_size"),
        presentation=result.get("presentation"),
        squad_source=result.get("squad_source"),
        squad_excluded=result.get("squad_excluded"),
        transfer=transfer,
        chip=chip,
        fixture_run=result.get("fixture_run"),
        differential=result.get("differential"),
        player_form=result.get("player_form"),
        injury_list=result.get("injury_list"),
        price_changes=result.get("price_changes"),
        team_calendar=result.get("team_calendar"),
        team_schedule=result.get("team_schedule"),
        position_fixture_run=result.get("position_fixture_run"),
        transfer_suggestion=result.get("transfer_suggestion"),
        fixture_outlook=result.get("fixture_outlook"),
        zonal_opportunity=result.get("zonal_opportunity"),
        player_snapshot=result.get("player_snapshot"),
        player_zonal=result.get("player_zonal"),
        team_card=result.get("team_card"),
        shot_map=result.get("shot_map"),
        team_chip=result.get("team_chip"),
        generic_card=result.get("generic_card"),
        table_conclusions=result.get("table_conclusions"),
        web_search=_web_search_payload(result, answer_text),
        suggestions=suggestion_items,
        evidence=_evidence_from_wire(result.get("evidence")),
        query=query_block,
        orch_outcome=orch_outcome,
        degraded=False,
        route_source=route_source,
        classifier_confidence=classifier_confidence,
        route_conflict=route_conflict,
        clarification_asked=clarification_asked,
        total_tokens=int(tokens.get("total", 0)),
        orchestration=orchestration,
    )
    try:
        _telemetry.record_response(
            intent=response.intent,
            outcome=response.outcome,
            route_source=response.route_source,
            classifier_confidence=response.classifier_confidence,
            supported=response.supported,
            clarification_asked=response.clarification_asked,
        )
    except Exception:  # noqa: BLE001
        pass
    return response

def respond(
    user_message: str,
    bootstrap: dict[str, Any],
    *,
    client: Any = None,
    model: str = DEFAULT_MODEL,
    candidate_inputs: dict[str, Any] | None = None,
    candidates_list: list[dict[str, Any]] | None = None,
    api_key: str | None = None,
    include_debug: bool = False,
    _resolver_debug: ResolverDebug | None = None,
    classifier_client: Any = None,
    _multi_intent_depth: int = 0,  # Phase 6c: prevents recursive multi-intent splitting
    squad_context: dict[str, Any] | None = None,  # Phase 8e1: optional per-turn squad state
    intent_hint: str | None = None,  # V2: optional slash-command routing bias
    _session_orchestration: bool = False,
    locale: Locale = DEFAULT_LOCALE,
    _raw_question: str | None = None,
    web_search_enabled: bool = False,
) -> FinalResponse:
    """Run the full pipeline and return a single caller-facing ``FinalResponse``.

    This is the recommended entrypoint for external callers.  It orchestrates
    the complete stack — ``adapt()`` → ``ask_llm()`` → ``review_llm_response()``
    — and applies the unified final-response policy to produce a single clean
    object without exposing internal ambiguity.

    Parameters
    ----------
    user_message:
        Raw user question.
    bootstrap:
        FPL bootstrap dict (or assembled context from
        ``assemble_captain_context()``).
    client:
        Optional pre-built ``anthropic.Anthropic`` instance.  When ``None``,
        ``ask_llm()`` uses ``api_key`` or ``ANTHROPIC_API_KEY`` env var.
    model:
        Anthropic model identifier.  Defaults to ``DEFAULT_MODEL``.
    candidate_inputs:
        Optional scoring overrides forwarded to ``adapt()``.
    candidates_list:
        Optional list of candidate dicts forwarded to ``adapt()``.
    api_key:
        Explicit API key (only used when ``client`` is ``None``).
    include_debug:
        When ``True``, populate ``FinalResponse.debug`` with internal fields
        (``llm_text``, ``response_text``, ``violations``, ``prompt_used``,
        ``model``).  Defaults to ``False``.
    _resolver_debug:
        Internal — populated by ``ConversationSession.respond()`` with
        resolver metadata.  Not part of the public caller contract.
        External callers should leave this as ``None``.
    locale:
        Language-track F0 carrier param. Forwarded to the deterministic
        player-lookup path and to multi-intent sub-calls. Currently ignored
        — no string changes with *locale*'s value yet (see F1).

    Returns
    -------
    FinalResponse
        Always returns — never raises.

    Notes
    -----
    ``FinalResponse.final_text`` policy (authoritative):

    * LLM called + review passed  →  ``final_text = llm_text``
    * LLM not called (fallback)   →  ``final_text = response_text``
    * LLM called + review failed  →  ``final_text = response_text``

    ``llm_used`` captures whether LLM text is actually in ``final_text``:
    ``llm_used = lr.llm_called and review.passed``.
    """
    if squad_context is not None:
        bootstrap = dict(bootstrap)
        bootstrap["_squad_context"] = dict(squad_context)

    # -----------------------------------------------------------------------
    # Phase 6c: multi-intent detection (only at depth 0 to prevent recursion)
    # -----------------------------------------------------------------------
    if _multi_intent_depth == 0:
        sub_questions = detect_multi_intent(user_message)
        if sub_questions is not None:
            return _respond_multi(
                sub_questions,
                bootstrap,
                client=client,
                model=model,
                candidate_inputs=candidate_inputs,
                candidates_list=candidates_list,
                api_key=api_key,
                classifier_client=classifier_client,
                squad_context=squad_context,  # Phase 8e1: forward per-turn constraint state
                locale=locale,
                raw_question=_raw_question if _raw_question is not None else user_message,
            )

    player_lookup_response = _try_deterministic_player_lookup_response(
        user_message,
        bootstrap,
        include_debug=include_debug,
        resolver_debug=_resolver_debug,
        intent_hint=intent_hint,
        locale=locale,
    )
    if player_lookup_response is not None:
        return player_lookup_response

    if _session_orchestration:
        # G2 (session/ask parity fix): for plain-text turns (no intent_hint,
        # orchestrator enabled) this now routes through ask_v2() on every
        # branch, exactly like POST /ask. It used to be conditional on
        # branch == "orchestrator" and fall through to the legacy
        # ask_llm_safe() pipeline otherwise; that pipeline renders single-tool
        # deterministic output with no LLM synthesis turn, which is the root
        # cause of raw dumps like "Jornada actual: GW1..." reaching session
        # users. See _try_session_orchestration_response()'s docstring for
        # the two early-outs that are deliberately preserved (intent_hint,
        # orchestrator disabled) and must not be removed.
        orchestration_response = _try_session_orchestration_response(
            user_message,
            bootstrap,
            client=client,
            api_key=api_key,
            candidate_inputs=candidate_inputs,
            candidates_list=candidates_list,
            classifier_client=classifier_client,
            include_debug=include_debug,
            resolver_debug=_resolver_debug,
            squad_context=squad_context,
            intent_hint=intent_hint,
            locale=locale,
            raw_question=_raw_question if _raw_question is not None else user_message,
            web_search_enabled=web_search_enabled,
        )
        if orchestration_response is not None:
            return orchestration_response
        # Only reachable for the two preserved early-outs above. Explicit
        # player-search phrases still terminate through the snapshot
        # contract so legacy player_summary/player_resolve intents remain
        # direct-call-only when the orchestrator can't be used.
        unavailable_lookup_response = _try_deterministic_player_lookup_response(
            user_message,
            bootstrap,
            include_debug=include_debug,
            resolver_debug=_resolver_debug,
            intent_hint=intent_hint,
            allow_explicit_not_found=True,
            locale=locale,
        )
        if unavailable_lookup_response is not None:
            return unavailable_lookup_response
    else:
        fi_response = _try_football_intelligence_response(
            user_message,
            bootstrap,
            client=client,
            candidate_inputs=candidate_inputs,
            candidates_list=candidates_list,
            api_key=api_key,
            classifier_client=classifier_client,
            locale=locale,
            raw_question=_raw_question if _raw_question is not None else user_message,
        )
        if fi_response is not None:
            return fi_response

    lr, review = ask_llm_safe(
        user_message,
        bootstrap,
        client=client,
        model=model,
        candidate_inputs=candidate_inputs,
        candidates_list=candidates_list,
        api_key=api_key,
        classifier_client=classifier_client,
        intent_hint=intent_hint,
    )

    ar = lr.adapter_response
    dr = ar.dispatch_result

    # -----------------------------------------------------------------------
    # Final-response policy — single explicit rule
    # -----------------------------------------------------------------------
    final_text    = review.safe_text                   # encodes the full fallback logic
    review_passed = review.passed
    llm_used      = lr.llm_called and review.passed    # LLM text generated AND accepted
    degraded      = lr.provider_failed                 # Phase 2.6b: provider called but failed

    # Phase 2.7f: clarification policy — replace generic placeholder with
    # intent-shaped prompt when the medium-confidence gate fires.
    clarification_asked: bool = False
    if dr.outcome == OUTCOME_NEEDS_CLARIFICATION:
        clarification_asked = True
        final_text = _clarification_text_for_intent(dr.intent, locale)

    # Guided Comparison flow: attach deterministic tappable suggestions when the
    # clarification is a compare turn (intent==compare_players).  None otherwise.
    suggestions = build_suggestions(dr.intent, dr.outcome, bootstrap)

    # -----------------------------------------------------------------------
    # Debug bundle (opt-in only)
    # -----------------------------------------------------------------------
    debug: FinalResponseDebug | None = None
    if include_debug:
        debug = FinalResponseDebug(
            llm_text=lr.llm_text,
            response_text=ar.response_text,
            violations=review.violations,
            prompt_used=lr.prompt_used,
            model=lr.model,
            resolver=_resolver_debug,
            classification_source=dr.classification_source,
        )

    # Populate structured metadata via shared helper (G1: extracted from inline
    # ladder).  Pure function — degrades safely to None on any failure.
    _meta = _extract_structured_meta(dr.intent, dr.raw_output, dr.outcome, locale)

    # Orch-4d: squad_context overrides via shared helper (Phase 8e1/8e2 semantics).
    # budget_constraint / chip_unavailable replace final_text (hard blocks).
    # hit_warning is advisory — sets flag only, final_text unchanged.
    _meta["transfer"], _meta["chip"], final_text = _apply_squad_overrides(
        transfer=_meta["transfer"],
        chip=_meta["chip"],
        final_text=final_text,
        squad_context=squad_context,
        bootstrap=bootstrap,  # i137: chip windows
    )

    _existing_intent_evidence: "tuple[EvidenceItem, ...] | None" = None
    if dr.outcome == OUTCOME_OK:
        from .orch_config import is_football_intelligence_enabled

        if is_football_intelligence_enabled():
            from .existing_intent_evidence import enrich_existing_intent_evidence

            _existing_intent_evidence = _evidence_from_wire(
                enrich_existing_intent_evidence(
                    dr.selected_tool,
                    dr.raw_output,
                    bootstrap,
                )
            )

    _result = FinalResponse(
        final_text=final_text,
        outcome=dr.outcome,
        supported=ar.supported,
        intent=dr.intent,
        review_passed=review_passed,
        llm_used=llm_used,
        debug=debug,
        comparison=_meta["comparison"],
        captain=_meta["captain"],
        captain_ranking=_meta["captain_ranking"],
        pool_source=_meta["pool_source"],
        pool_size=_meta["pool_size"],
        presentation=_meta["presentation"],
        squad_source=_meta["squad_source"],
        squad_excluded=_meta["squad_excluded"],
        transfer=_meta["transfer"],
        chip=_meta["chip"],
        fixture_run=_meta["fixture_run"],
        differential=_meta["differential"],
        orch_outcome=None,            # G2: Orch-4a gate removed; respond() is deterministic-only
        degraded=degraded,                     # Phase 2.6b
        player_form=_meta["player_form"],      # Phase 2.6d
        injury_list=_meta["injury_list"],      # Phase 2.6d
        price_changes=_meta["price_changes"],  # Phase 2.6d
        team_calendar=_meta["team_calendar"],  # Phase 2.6e
        team_schedule=_meta["team_schedule"],  # Phase 2.6e.3
        position_fixture_run=_meta["position_fixture_run"],  # Phase 2.6e.4
        transfer_suggestion=_meta["transfer_suggestion"],    # Phase 2.6h
        fixture_outlook=_meta["fixture_outlook"],            # Track D / FI4
        zonal_opportunity=_meta["zonal_opportunity"],        # T4b
        player_snapshot=_meta["player_snapshot"],            # single-player card
        player_zonal=_meta["player_zonal"],                  # focused zonal card
        # Phase 2.7d: routing audit fields threaded from DispatchResult
        route_source=dr.route_source,
        classifier_confidence=dr.classifier_confidence,
        route_conflict=dr.route_conflict,
        # Phase 2.7f: clarification policy layer
        clarification_asked=clarification_asked,
        # Track A: additive renderable generic card (deterministic metadata only)
        generic_card=_meta["generic_card"],
        # Guided Comparison flow: tappable suggestions on compare clarification
        suggestions=suggestions,
        evidence=_existing_intent_evidence,
    )
    # Phase 2.7g: in-process telemetry — record after result is built, never raises
    try:
        _telemetry.record_response(
            intent=_result.intent,
            outcome=_result.outcome,
            route_source=_result.route_source,
            classifier_confidence=_result.classifier_confidence,
            supported=_result.supported,
            clarification_asked=_result.clarification_asked,
        )
    except Exception:  # noqa: BLE001 — telemetry must never raise into caller
        pass
    return _result
