/**
 * FPL Grounded Assistant — TypeScript contract types (V2 Phase 1 UI)
 *
 * Derived from:
 *   packages/fpl-grounded-assistant/http_contract_fixtures.json  (V2 Phase 1f)
 *   packages/fpl-grounded-assistant/FINAL_RESPONSE_CONTRACT.md
 *   packages/fpl-grounded-assistant/fpl_grounded_assistant/final_response.py
 *
 * STABILITY GUIDE:
 *   - Stable fields: safe for production logic and rendering decisions.
 *   - Conditional fields: non-null only when intent+outcome=ok matches.
 *     Treat as null for any other outcome.
 *   - DebugBundle: NEVER gate production logic on these fields.
 *     Only present when the request includes debug=true.
 *     Do not set debug=true in production.
 *
 * DEFERRED (Phase 2+):
 *   - Session mode (SessionAskResponse.session_id)
 *   - Squad context auto-fetch
 *   - Structured intent component rendering
 */

import type { EvidenceItem } from './evidence';
import type { ComposedSpec } from './composed-card';
export type { EvidenceItem } from './evidence';

// ---------------------------------------------------------------------------
// Outcome + Intent enums
// ---------------------------------------------------------------------------

/** HTTP-200 domain outcome — use for routing decisions in the UI. */
export type Outcome =
  | 'ok'
  | 'unsupported_intent'
  // The season ranking refused a conditioned question (one gameweek, last N, home/away, per million):
  // `final_text` is the honest line, no card. Rendered as plain text like any non-ok outcome.
  | 'condition_not_applied'
  | 'not_found'
  | 'ambiguous'
  | 'missing_arguments'
  // A prompt (e.g. bare `/comparar`) needs more info before it can run. Carries
  // `suggestions` for the Guided Comparison chip wizard.
  | 'needs_clarification'
  | 'error'
  | 'quota_exceeded'
  // A premium feature (web search) was requested by an ineligible tier.
  | 'feature_gated';

/**
 * Intent resolved by the backend. null on unsupported_intent turns.
 *
 * Source: packages/fpl-grounded-assistant/fpl_grounded_assistant/dispatcher.py
 * → SUPPORTED_INTENTS frozenset (excludes INTENT_UNSUPPORTED which is the
 *   internal no-match sentinel and never appears in a response body).
 *
 * current_gameweek / player_summary / player_resolve: simpler intents with no
 * structured conditional metadata field. final_text is the full response for
 * these turns. Phase 2 intent components are not needed for them.
 */
export type Intent =
  | 'captain_score'
  | 'rank_candidates'
  | 'current_gameweek'
  | 'player_summary'
  | 'player_resolve'
  | 'compare_players'
  | 'transfer_advice'
  | 'chip_advice'
  | 'player_fixture_run'
  | 'differential_picks'
  | 'multi_intent'
  | 'player_form'
  | 'player_season_points'
  | 'injury_list'
  | 'price_changes'
  | 'team_fixture_calendar'
  | 'team_schedule'
  | 'position_fixture_run'
  | 'transfer_suggestion'
  // Track D / FI4: renderable orchestrator-routed intent (the ticker card).
  // Intentionally NOT in the deterministic classifier (keeps backend parity).
  | 'fixture_outlook'
  // T4b: orchestrator-only renderable intent (in dispatcher._TOOL_TO_INTENT
  // but deliberately NOT in SUPPORTED_INTENTS/the classifier).
  | 'zonal_opportunity'
  // Orchestrator-only renderable intent for the single-player detail card
  // (same non-classifier pattern as zonal_opportunity).
  | 'player_snapshot'
  // Orchestrator-only: the card of a focused player zonal question.
  | 'player_zonal_outlook'
  // A bare club name's card (deterministic; not a model tool).
  | 'team_card'
  // A club's shot map (deterministic; not a model tool).
  | 'team_shot_map';

/**
 * Runtime-accessible list of every intent value that can appear in
 * `response.intent`. Used by contract tests to guard against intent drift.
 * Tracks the dispatcher.py INTENT_* constants (minus the "unsupported"
 * sentinel) — this is a superset of the backend SUPPORTED_INTENTS frozenset:
 * `multi_intent` (synthesised by the orchestration layer), `fixture_outlook`
 * (Track D/FI4), and `zonal_opportunity` (T4b) are renderable
 * orchestrator-routed intents that appear in responses but are not
 * deterministic classifier targets.
 */
export const SUPPORTED_INTENT_VALUES = [
  'captain_score',
  'rank_candidates',
  'current_gameweek',
  'player_summary',
  'player_resolve',
  'compare_players',
  'transfer_advice',
  'chip_advice',
  'player_fixture_run',
  'differential_picks',
  'multi_intent',
  'player_form',
  'player_season_points',
  'injury_list',
  'price_changes',
  'team_fixture_calendar',
  'team_schedule',
  'position_fixture_run',
  'transfer_suggestion',
  'fixture_outlook',   // Track D/FI4 — renderable orchestrator-routed intent
  'zonal_opportunity', // T4b — renderable orchestrator-routed intent
  'player_snapshot',   // renderable orchestrator-routed intent (player card)
  'player_zonal_outlook', // renderable orchestrator-routed intent (player zonal card)
  'team_card',          // a bare club name's card
  'team_shot_map',      // a club's shot map
] as const satisfies readonly Intent[];

export type FplPosition = 'FWD' | 'MID' | 'DEF' | 'GKP';

export type CaptainTier =
  | 'safe'
  | 'upside'
  | 'differential'
  | 'avoid'
  | 'low_confidence';

// ---------------------------------------------------------------------------
// intent_hint (V2 Phase 1c)
// ---------------------------------------------------------------------------

/**
 * Allowlisted intent_hint values.
 * Source: http_contract_fixtures.json → _meta.intent_hint_contract.allowlist
 *
 * Invariants (all enforced backend-side):
 *   - deterministic router wins: if the question routes deterministically,
 *     intent_hint is completely ignored.
 *   - allowlisted only: values outside this list are silently ignored.
 *   - safe ignore: invalid hints never raise, never block.
 *   - pre-classifier: fires before LLM, no LLM call needed for routing.
 *   - per-turn in sessions: hint is NOT stored in session state.
 */
export const INTENT_HINT_ALLOWLIST = [
  'captain_score',
  'rank_candidates',
  'compare_players',
  'transfer_advice',
  'chip_advice',
  'player_fixture_run',
  'differential_picks',
  'fixture_outlook', // Track D/FI4-3 — /calendario ticker
] as const;

export type IntentHint = (typeof INTENT_HINT_ALLOWLIST)[number];

// ---------------------------------------------------------------------------
// Request types
// ---------------------------------------------------------------------------

/** Request body for POST /ask (stateless). */
export interface AskRequest {
  /** Required. FPL question in natural language or slash command text. */
  question: string;
  /**
   * Language of the whole answer, prose and cards. The UI always sends the language it is showing;
   * the backend falls back to Spanish when it is absent.
   */
  locale?: 'es' | 'en';
  /** Stable FPL element id chosen from a player-disambiguation wizard. */
  selected_player_id?: number | null;
  /**
   * Optional pre-classifier routing bias (V2 Phase 1c).
   * Must be in INTENT_HINT_ALLOWLIST. Values outside the list are silently
   * ignored by the backend. Set by slash command selection in the UI.
   */
  intent_hint?: IntentHint | null;
  /**
   * Optional per-turn squad state.
   * Enables budget_constraint and hit_warning signals on transfer advice,
   * and chip_unavailable on chip advice.
   */
  squad_context?: SquadContext | null;
  /**
   * Explicit candidate list for rank_candidates intent.
   * Each entry: { query: string }
   */
  candidates_list?: Array<{ query: string }> | null;
  /**
   * DO NOT set to true in production.
   * Populates the debug bundle — a diagnostic field excluded from
   * the stable production contract.
   */
  debug?: boolean;
  /**
   * Explicit per-turn opt-in for the premium web-search tool (globe toggle).
   * Only takes effect when the caller's tier is in the backend's
   * WEB_SEARCH_TIERS allowlist — see lib/tiers.ts QUOTA_BUCKETS.webSearch.
   */
  web_search_requested?: boolean;
  /** On a typed message right after a query answer (lib/query-context.ts). Door v1: `{spec, not_this}`.
   *  Door v2: the bare spec of the card on screen. */
  query_context?: QueryContext | ComposedSpec;
  /**
   * The connected user's FPL team (entry) id, when a team is linked (i39).
   * Enables the get_my_squad tool server-side — unrelated to squad_context
   * above, which only carries ITB/free-transfers/chips, not the team id.
   * `null`/omitted for every anonymous turn.
   */
  team_id?: number | null;
  /**
   * The user's chosen main mini-league (get_league_eo), kept in the browser next to the team id
   * (lib/main-league.ts). `null`/omitted when none is stored or no team is connected.
   */
  main_league_id?: number | null;
  /**
   * The `plan_state` of the immediately preceding plan_to_sign answer, sent back
   * so a follow-up ("who else can I sell?") keeps its target. See lib/plan-state.ts.
   */
  plan_state?: Record<string, unknown> | null;
}

/** The marker of a "computing" EO answer: which tool to poll, with which league, how often, for how long. */
export interface EoPending {
  tool: 'get_league_eo' | 'get_near_rank_eo';
  league_id?: number;
  /** Set instead of `league_id` while only the leagues list was loading and the user named a league. */
  league_name?: string;
  eta_s: number;
  poll_s: number;
  max_s: number;
}

/** The answer of POST /eo/poll. `ready` carries the card, the one-line text and the "another view" chips. */
export interface EoPollResponse {
  /** `needs_league`: several leagues, so the poll ends with the question (`text`) and the pick chips (`suggestions`). */
  status: 'computing' | 'ready' | 'needs_league' | 'unavailable' | 'disabled';
  eta_s?: number;
  poll_s?: number;
  text?: string;
  generic_card?: AskResponse['generic_card'];
  suggestions?: Suggestion[] | null;
  reason?: string;
}

/** Optional squad state included on every /ask request once the user
 *  connects their FPL team. Deferred to Phase 2 (SquadContextPanel). */
export interface SquadContext {
  itb?: number | null;
  free_transfers?: number | null;
  chips_remaining?: string[] | null;
  /** i137: each chip played this season and its gameweek (backend chip names),
   *  so a used-chip answer can say when it was used. */
  chips_used?: { chip: string; event: number }[] | null;
}

// ---------------------------------------------------------------------------
// Response types — stable fields
// Source: http_contract_fixtures.json → _meta.response_stable_fields
// ---------------------------------------------------------------------------

/**
 * Stable response shape for POST /ask.
 *
 * HTTP 200 does NOT imply outcome='ok'.
 * Always check `supported` and `outcome` before rendering structured metadata.
 *
 * Rendering rule:
 *   - Always render `final_text` — it is always non-empty.
 *   - Show "Respuesta mejorada por IA" label when llm_used=true.
 *   - Structured metadata fields are only relevant when outcome='ok'.
 *   - Phase 2 will render structured metadata components per intent.
 */
export interface AskResponse {
  /** Query-layer answers only (backend flag FPL_QUERY_LAYER); the key is absent on every other turn. */
  query?: QueryBlock | null;
  /**
   * A "computing" EO answer (get_league_eo / get_near_rank_eo): what the UI polls POST /eo/poll for, with no
   * model (lib/use-eo-poll.ts). Null/absent on every other turn.
   */
  pending?: EoPending | null;
  /**
   * plan_to_sign answers only: the state a follow-up needs. Send it back on the
   * next /ask as `plan_state` (lib/plan-state.ts); null/absent on every other turn.
   */
  plan_state?: Record<string, unknown> | null;
  // Stable fields — always present
  final_text: string;
  outcome: Outcome;
  supported: boolean;
  intent: Intent | null;
  review_passed: boolean;
  llm_used: boolean;
  /**
   * Orchestration outcome — always present in JSON; null when orchestration
   * was not attempted (orch disabled, no API client, or sub-intent call).
   * Independence invariant: a non-OK orch_outcome never changes `outcome`.
   * Safe to ignore; `outcome` is always the authoritative routing field.
   */
  orch_outcome: string | null;

  // Conditional fields — non-null only for matching intent + outcome='ok'
  // Source: http_contract_fixtures.json → _meta.response_conditional_fields
  captain: CaptainScoreMeta | null;
  captain_ranking: RankedCaptainEntry[] | null;
  /** Candidate-pool provenance for successful captain rankings. */
  pool_source?: 'caller' | 'derived' | null;
  /** Candidate count before the derived-pool output cap. */
  pool_size?: number | null;
  /** Squad lookup provenance for successful captain rankings. */
  /** True when the model wrote final_text; false when final_text is a
   *  deterministic render of the tool output — i.e. the card in words. */
  synthesis_turn?: boolean | null;
  presentation?: RankingPresentation | null;
  squad_source?: 'connected' | 'not_connected' | 'unavailable' | null;
  squad_excluded?: SquadExcludedEntry[] | null;
  comparison: ComparisonMeta | null;
  transfer: TransferMeta | null;
  chip: ChipAdviceMeta | null;
  fixture_run: FixtureRunMeta | null;
  differential: DifferentialPicksMeta | null;
  /**
   * transfer_suggestion field — non-null when intent=transfer_suggestion AND
   * outcome=ok (Phase 2.6h). Optional because pre-2.6h fixtures/serialisers
   * omit it (same convention as zonal_opportunity / fixture_outlook).
   */
  transfer_suggestion?: TransferSuggestionMeta | null;
  /**
   * fixture_outlook field — non-null when intent=fixture_outlook AND
   * outcome=ok (Track D/FI4). Optional because pre-FI4 fixtures/serialisers
   * omit it (same convention as zonal_opportunity).
   */
  fixture_outlook?: FixtureOutlookMeta | null;
  sub_responses: AskResponse[] | null;
  /**
   * Defensive zones payload (T4b) — non-null when intent=zonal_opportunity
   * AND outcome=ok. Optional because pre-T4b fixtures/serialisers omit it.
   */
  zonal_opportunity?: DefensiveZonesMeta | null;
  /**
   * Single-player snapshot payload — non-null when intent=player_snapshot
   * AND outcome=ok. Optional for the same reason as zonal_opportunity
   * (pre-existing fixtures/serialisers omit it).
   */
  player_snapshot?: PlayerSnapshotMeta | null;
  /** Present when intent=team_shot_map. */
  shot_map?: TeamShotMapBody | null;
  /** Non-null when intent=team_card: the same body POST /card serves. */
  team_card?: TeamCardBody | null;
  /** A player answered a name that is also this club's: offer the club's card. */
  team_chip?: TeamChipMeta | null;
  /** Non-null when intent=player_zonal_outlook, outcome=ok and the backend could compose the card. */
  player_zonal?: PlayerZonalCardMeta | null;
  /**
   * Provider-neutral structured evidence (FI-7a). Optional so responses
   * produced without evidence retain the pre-FI-7a wire shape.
   */
  evidence?: EvidenceItem[] | null;

  /**
   * Provider degradation flag (Phase 2.6b).
   * true  — LLM call was attempted, failed (provider error), response fell
   *         back to deterministic text silently. Show a muted notice.
   * false — deterministic-only by design, successful LLM, or review failure.
   */
  degraded: boolean;

  /** Resource payload — non-null for @resource turns, null otherwise. (A1 post-graduation) */
  resource_rows: ResourceRows | null;

  /**
   * Table verdict: 0-3 structured one-line conclusions ABOUT a table card (never its rows),
   * worded by the UI (components/intents/TableConclusions). Absent/null/empty = none.
   */
  table_conclusions?: TableConclusion[] | null;

  /**
   * Generic card payload (Track B) — non-null when outcome='ok' and the
   * intent has no bespoke structured component. Renders via GenericCard,
   * the fallback that closes the "plain text block" gap. Optional because
   * pre-generic-card fixtures/serialisers omit it (same convention as
   * zonal_opportunity/web_search). Can also appear on entries inside
   * `sub_responses` (multi_intent nests full AskResponse objects).
   */
  generic_card?: GenericCardMeta | null;

  /**
   * Web search payload — non-null when the premium search_web tool ran
   * end-to-end (outcome='ok'). Unverified AI synthesis over live web
   * sources — never implies "grounded" data. Parity with the WC chat's
   * web_search field. Optional because pre-web-search fixtures/serialisers
   * omit it (same convention as zonal_opportunity).
   */
  web_search?: WebSearchPayload | null;

  /**
   * Guided Comparison suggestions — non-null only on a compare_players
   * needs_clarification turn (bare or partial `/comparar`). Each item is a
   * tappable chip {label, send_text} sourced deterministically from the
   * most transferred-in players this gameweek. The UI turns these into a
   * two-step chip wizard whose final send is a normal `comparar A vs B`
   * question. Optional because pre-guided-comparison fixtures/serialisers omit
   * it (same convention as generic_card/web_search).
   */
  suggestions?: Suggestion[] | null;

  // debug_only — null unless request included debug=true.
  // Do not gate production logic on this field.
  debug?: DebugBundle | null;
}

/**
 * `Suggestion.kind` for a chip whose `send_text` is a complete, ready-to-send
 * command rather than a name fragment — produced when a player name inside a
 * slash prompt (`/comparar Palmer vs Saka`) is ambiguous. The chip carries the
 * user's own command rewritten with the ambiguous slot resolved.
 *
 * Such a chip MUST be sent verbatim as plain text, WITHOUT `selected_player_id`:
 * the id identifies one player, but the command is a two-player comparison, and
 * the stable-id handoff discards the question text entirely (harness.ask_v2
 * treats the id as authoritative) — which would silently run a single-player
 * lookup instead of the comparison the user asked for.
 *
 * Source: fpl_grounded_assistant/suggestions.py → KIND_PROMPT_REWRITE.
 */
export const SUGGESTION_KIND_PROMPT_REWRITE = 'prompt_rewrite';

/**
 * `Suggestion.kind` for a HISTORICAL player chip (i60): an ambiguous name in a
 * past-season question (`get_player_season_points`). `send_text` is the full
 * canonical question — "puntos de Mohamed Salah (LIV) en la temporada
 * 2025-2026" — and the chip carries NO `player_id`: the candidate's id belongs
 * to that season's store, and the stable-id handoff resolves against the
 * CURRENT bootstrap, so sending it could pick the wrong player. Sent verbatim,
 * like `SUGGESTION_KIND_PROMPT_REWRITE`.
 *
 * Source: fpl_grounded_assistant/suggestions.py → KIND_HISTORICAL_PLAYER_REWRITE.
 */
export const SUGGESTION_KIND_HISTORICAL_PLAYER_REWRITE = 'historical_player_rewrite';

/**
 * `Suggestion.kind` for a "which league?" chip (get_league_eo): `label` is the league's name,
 * `send_text` a complete question naming it and `league_id` the id to remember. Tapping it stores
 * the id as the user's main league (lib/main-league.ts) and sends `send_text`, with that league on
 * the request. Carries no `player_id`.
 *
 * Source: fpl_grounded_assistant/suggestions.py -> KIND_LEAGUE_PICK.
 */
export const SUGGESTION_KIND_LEAGUE_PICK = 'league_pick';

/**
 * `Suggestion.kind` for a plan_to_sign chip (a move-count choice or another option of the plan). Like a
 * prompt rewrite, `send_text` is a complete question sent verbatim, but it is not a player pick, so the
 * chips get their own short title (`wizard.pickPlan`).
 *
 * Source: fpl_grounded_assistant/suggestions.py -> KIND_PLAN_OPTION.
 */
export const SUGGESTION_KIND_PLAN_OPTION = 'plan_option';

/**
 * `Suggestion.kind` for the chip under an EO card that switches to the other EO view (league <-> near
 * rank): `send_text` is a complete question sent verbatim, like a prompt rewrite; the chip row is titled
 * `wizard.pickEo`, not "which of these players".
 *
 * Source: fpl_grounded_assistant/suggestions.py -> KIND_EO_SWITCH.
 */
export const SUGGESTION_KIND_EO_SWITCH = 'eo_switch';

/** A single tappable suggestion chip (Guided Comparison). */
export interface Suggestion {
  /** Chip label — short player web_name. */
  label: string;
  /** Text sent through the normal send path when the chip is tapped. */
  send_text: string;
  /** Stable FPL element id; present only on player-disambiguation options. */
  player_id?: number;
  /** The league's id; present only on `SUGGESTION_KIND_LEAGUE_PICK` chips. */
  league_id?: number;
  /**
   * Tap-behavior discriminator. Absent on ordinary name chips (the historical
   * shape). `SUGGESTION_KIND_PROMPT_REWRITE` marks a self-contained command —
   * see that constant for why the two cannot be handled the same way.
   */
  kind?: string;
}

/** Session turn response — same as AskResponse plus session_id. */
export interface SessionAskResponse extends AskResponse {
  session_id: string;
}

// ---------------------------------------------------------------------------
// Structured metadata types (conditional fields)
// Source: fpl_grounded_assistant/final_response.py
// All values are deterministic backend output — nothing computed in the UI.
// ---------------------------------------------------------------------------

/** captain field — non-null when intent=captain_score AND outcome=ok */
export interface CaptainScoreMeta {
  web_name: string;
  team_short: string;
  captain_score: number;
  tier: CaptainTier;
  role_bonus: number;
  set_piece_notes: string[];
}

/** One entry in captain_ranking — non-null when intent=rank_candidates AND outcome=ok */
export interface RankedCaptainEntry {
  rank: number;
  web_name: string;
  team_short: string;
  captain_score: number;
  tier: CaptainTier;
  role_bonus: number;
  set_piece_notes: string[];
  owned?: boolean;
  player_id?: number | null;
  /** GKP/DEF/MID/FWD. The pool is open to every position, so a row without
   *  this is a keeper the reader cannot tell from a forward. */
  position?: FplPosition | '' | null;
  selected_by_percent?: number | null;
  /** Penalty-taking order (1 = first choice). Shown beside the score as its
   *  own axis; it is not a term in the score. */
  penalties_order?: number | null;
  minutes_context?: MinutesContext | null;
}

/** Where a player's minutes risk came from, in figures a reader can check. */
export interface MinutesContext {
  minutes_played: number | null;
  minutes_available: number | null;
  starts: number;
  participation_percent: number | null;
  degraded: boolean;
  degradation_reason: string | null;
}

/** One lightly-owned suggestion, or why there isn't one. */
export interface HipsterPick {
  player_id: number | null;
  selected_by_percent?: number | null;
  reason: 'no_candidate_clears_floor' | null;
}

/** Which entries each shown list names. A view over the full ranking; the
 *  payload itself is never shortened, because the squad accounting depends
 *  on it staying complete. */
export interface RankingPresentation {
  owned_top: number[];
  owned_hipster: HipsterPick;
  global_top: number[];
  global_hipster: HipsterPick;
}

export interface SquadExcludedEntry {
  player_id: number;
  web_name: string;
  status: string;
  reason: 'unavailable' | 'unresolved';
}

/** Per-player context within a comparison turn */
export interface ComparisonPlayerContext {
  web_name: string;
  position: FplPosition;
  captain_score: number;
  position_score: number;
  is_home: boolean | null;
  effective_fdr: number;
  role_bonus: number;
  set_piece_notes: string[];
}

/** Which side of a StatRow has the better (numerically higher, or otherwise
 *  preferred) value. Backend-computed — never re-derived on the frontend. */
export type BetterSide = 'a' | 'b';

/** "performance" rows can be highlighted; "context" rows (price, ownership)
 *  never are — this is authoritative from the backend, not a frontend list. */
export type RowKind = 'performance' | 'context';

/** A single cell in the stat comparison table. `value` is the raw, unrounded
 *  number (present for completeness/future use); `display` is the backend's
 *  pre-formatted string (including "—" for missing) — always render `display`
 *  directly, never reformat `value` on the frontend. */
export interface StatCell {
  value: number | null;
  display: string;
}

/** One row in the additive raw-stat comparison table appended below the
 *  compare_players verdict (v1, first-pass — see FINAL_RESPONSE_CONTRACT.md). */
export interface StatRow {
  key: string;
  label: string;
  kind: RowKind;
  value_a: StatCell;
  value_b: StatCell;
  better: BetterSide | null;
}

export interface StatComparisonMeta {
  rows: StatRow[];
}

/** comparison field — non-null when intent=compare_players AND outcome=ok */
export interface ComparisonMeta {
  winner: string | null;
  margin: number;
  label: 'narrow' | 'moderate' | 'clear';
  reasons: string[];
  player_a: ComparisonPlayerContext | null;
  player_b: ComparisonPlayerContext | null;
  stat_comparison: StatComparisonMeta | null;
}

export type TransferRecommendation =
  | 'transfer_in'
  | 'marginal_transfer_in'
  | 'hold';

/** transfer field — non-null when intent=transfer_advice AND outcome=ok */
export interface TransferMeta {
  player_out: string;
  player_in: string;
  recommendation: TransferRecommendation;
  /** Captain score delta: player_in − player_out. */
  score_delta: number;
  /** Price delta in tenths of £: now_cost_in − now_cost_out. Informational only. */
  price_delta: number;
  reasons: string[];
  budget_constraint: boolean;
  hit_warning: boolean;
}

/**
 * One pick in a transfer_suggestion result (Phase 2.6h).
 * Source: fpl_grounded_assistant/final_response.py → TransferSuggestionEntry.
 */
export interface TransferSuggestionEntry {
  rank: number;
  web_name: string;
  team_short: string;
  position: string;
  /** now_cost in tenths of £ (e.g. 75 → £7.5m). */
  now_cost: number;
  /** now_cost pre-divided to £m (e.g. 7.5). */
  now_cost_m: number;
  form: number;
  avg_fdr: number;
  difficulty_label: string;
  composite_score: number;
  ownership: number;
}

/** transfer_suggestion field — non-null when intent=transfer_suggestion AND outcome=ok */
export interface TransferSuggestionMeta {
  /** Canonical FPL position code or "ALL". */
  position: string;
  position_label: string;
  /** null when no club filter was applied (Phase 2.6i). */
  team_short: string | null;
  team_name: string | null;
  max_price: number | null;
  horizon: number;
  top_n: number;
  picks: TransferSuggestionEntry[];
}

export type ChipRecommendation =
  | 'conditions_favorable'
  | 'conditions_marginal'
  | 'conditions_unfavorable'
  | 'missing_context';

/** chip field — non-null when intent=chip_advice AND outcome=ok */
export interface ChipAdviceMeta {
  chip: 'triple_captain' | 'wildcard' | 'bench_boost' | 'free_hit';
  recommendation: ChipRecommendation;
  gw: number | null;
  signal_value: number | null;
  signal_label: string | null;
  top_player?: string | null;
  evaluated_player?: string | null;
  chip_unavailable: boolean;
  /** Minutes and penalty facts about the evaluated player, in plain Spanish.
   *  Their own axis beside the score, never a term inside it. Empty for every
   *  chip but triple_captain. */
  evaluated_factors?: string[] | null;
  top_factors?: string[] | null;
  /** That the triple captain multiplies the downside too. */
  risk_note?: string | null;
}

/** One fixture in a player's upcoming run */
export interface FixtureEntry {
  gameweek: number;
  opponent_short: string;
  is_home: boolean;
  difficulty: 1 | 2 | 3 | 4 | 5;
}

/** fixture_run field — non-null when intent=player_fixture_run AND outcome=ok */
export interface FixtureRunMeta {
  web_name: string;
  team_short: string;
  position: FplPosition;
  horizon: number;
  current_gameweek: number | null;
  fixtures: FixtureEntry[];
}

/** One player in a differential picks result */
export interface DifferentialEntry {
  rank: number;
  web_name: string;
  team_short: string;
  position: FplPosition;
  captain_score: number;
  position_score?: number | null;
  ownership: number;
  now_cost: number;
  is_home: boolean | null;
}

/** differential field — non-null when intent=differential_picks AND outcome=ok */
export interface DifferentialPicksMeta {
  ownership_threshold: number;
  top_n: number;
  picks: DifferentialEntry[];
}

// ---------------------------------------------------------------------------
// Fixture outlook types (Track D / FI4 — two-axis ticker + run detection)
// ---------------------------------------------------------------------------

export type FixtureAxis = 'attack' | 'defence';
export type OutlookClass = 'good' | 'bad' | 'neutral' | 'blank';

/** One fixture within a gameweek (two in a DGW). */
export interface FixtureOutlookCell {
  opponent_short: string;
  is_home: boolean;
  /** 1=easiest … 5=hardest, on the meta's axis. */
  band: number;
}

/** One gameweek column for a team in the ticker. */
export interface FixtureOutlookGW {
  gameweek: number;
  /** null = blank GW. */
  band: number | null;
  klass: OutlookClass;
  is_dgw: boolean;
  is_bgw: boolean;
  fixtures: FixtureOutlookCell[];
}

/** A detected good/bad run (≥3 consecutive GWs). */
export interface FixtureOutlookRun {
  type: 'good' | 'bad';
  start_gw: number;
  end_gw: number;
  length: number;
  intensity: 'strong' | 'mild';
}

/** One team's row in the ticker. */
export interface TeamOutlook {
  team_short: string;
  team_name: string;
  axis: FixtureAxis;
  avg_band: number | null;
  verdict: string;
  series: FixtureOutlookGW[];
  runs: FixtureOutlookRun[];
}

/**
 * How a shipped /fixtures bundle was produced. Written by
 * export_real_season_fixture_outlook.py; the board stamps itself from it.
 *
 * `axes_separated` and `axis_separation_by_horizon` are MEASURED from the
 * rendered buckets, not asserted from whichever code path ran — the whole
 * reason this block exists is that a bundle with both axes collapsed onto one
 * signal is otherwise indistinguishable from a healthy one.
 */
export interface FixtureOutlookGeneration {
  /** ISO-8601 UTC, e.g. '2026-09-08T22:14:03Z'. */
  generated_at: string;
  /** Season key, e.g. '2026-2027'. */
  season: string;
  /** Display form, e.g. '2026-27'. */
  season_label: string;
  /** 'recipe' | 'season_start' | 'rolling' */
  source: string;
  /** Gameweeks with final results behind the bands. 0 at season start. */
  gameweeks_played: number;
  /** False means the axis switcher is re-rendering identical data. */
  axes_separated: boolean;
  /** Keyed by the exported bucket's horizon: teams whose avg_band differs. */
  axis_separation_by_horizon: Record<string, number>;
  teams: number;
  /** Horizon of the single exported bucket — the whole scheduled season. */
  source_horizon: number;
  /**
   * [first, last] gameweek the series actually spans, read back off the emitted
   * data rather than copied from the requested horizon. The engine drops blank
   * gameweeks and stops early on a partial schedule, so "asked for" and
   * "shipped" are different numbers, and only this one protects the screen.
   */
  covers_gameweeks: number[];
  /** How many gameweek columns each team's series carries. */
  gameweek_columns: number;
}

/** fixture_outlook field — non-null when intent=fixture_outlook AND outcome=ok */
export interface FixtureOutlookMeta {
  axis: FixtureAxis;
  horizon: number;
  current_gameweek: number | null;
  teams: TeamOutlook[];
  /** A one-gameweek (fixture-cell) answer: the team zonal question per rival worth a tap; absent/[] = none. */
  zonal_links?: ZonalLink[];
}

/** «Quién del BHA explota al HUL ›»: `label` names the destination, `send_text` is sent verbatim on tap. */
export interface ZonalLink {
  label: string;
  send_text: string;
}

// ---------------------------------------------------------------------------
// Web search types (premium, opt-in — parity with WcWebSearchPayload)
// ---------------------------------------------------------------------------

/** One cited source in a web_search turn. */
export interface WebSearchResult {
  title: string;
  snippet: string;
  url: string;
  source: string;
  published: string | null;
}

/** web_search field — non-null when the search_web tool ran end-to-end. */
export interface WebSearchPayload {
  topic: string | null;
  summary: string;
  results: WebSearchResult[];
  timestamp: string;
}

// ---------------------------------------------------------------------------
// Defensive zones types (T4b — zonal_opportunity card)
// Source: fpl_grounded_assistant/final_response.py → DefensiveZonesMeta
// ---------------------------------------------------------------------------

/**
 * Lateral band of the penalty box in the attacker/opportunity frame — "the
 * flank you attack down" (flank-mirror fix 2026-07-09: verdict, zones and
 * pitch all speak this one frame; no defender flip anywhere). The pitch view
 * renders left→'Izquierda' etc. as the attacker faces the goal (goal at the
 * top, attacker's left = viewer's left).
 */
export type ZoneLateral = 'left' | 'central' | 'right';

/**
 * Opportunity coding for a zone — encodes YOUR attacking advantage:
 * 'opp' = clearly above league average (turquoise), 'warm' = slightly above
 * (amber/gold), 'cool' = at/below (grey). Never coral/red for a strong zone.
 */
export type OpportunityLevel = 'opp' | 'warm' | 'cool';

/** One in-box lateral cell of the pitch view (always exactly 3, in order). */
export interface DefensiveZoneCell {
  lateral: ZoneLateral;
  /** (xGA/game ÷ league avg − 1) × 100 — deviation from an average team. */
  pct_over_avg: number;
  opportunity_level: OpportunityLevel;
}

/** One row of the "Quién lo explota" zone-fit table. */
export interface ZonalExploiter {
  rank: number;
  web_name: string;
  team_short: string;
  /** '' when the backend's best-effort FPL name join missed. */
  position: string;
  /** Engine zone key, e.g. 'in-box / left' (attacker frame). */
  zone: string;
  /** 0–10 zone-fit heuristic — relative within this answer only. Null on a thin row (too few shots to score). */
  fit_score: number | null;
  /** The role the licensed lineups show, only when it is not the player's FPL line. */
  played_position?: { role?: string; line?: string; starts: number; games: number } | null;
  /**
   * i87/i88 evidence behind the score. All optional so responses from API
   * deployments predating them still type-check; the row just omits them.
   * `sample` is 'thin' when the player has fewer non-penalty shots than the
   * league-wide gate (only possible on a team-scoped answer). `origin` says
   * whether the xG that ranked them in `zone` came from open play or set
   * pieces — a centre-back on two corner headers must read as such, not as a
   * winger.
   */
  n_shots?: number | null;
  zone_share?: number | null;
  sample?: 'ok' | 'thin' | null;
  /** Shots the player struck inside `zone` (not their total). */
  zone_shots?: number | null;
  set_piece_share?: number | null;
  origin?: 'open_play' | 'set_piece' | 'mixed' | null;
  /**
   * i90: which fixture earns this row a place under fixture-derived scope
   * (attacker perspective, already inverted from the backend callback's
   * weak-team perspective). Null outside that scope.
   */
  gameweek?: number | null;
  is_home?: boolean | null;
  /**
   * i75: `team_short` is the player's CURRENT club (live bootstrap) when the
   * backend's exact name match reached him, else the club the tactical store
   * last saw him shoot for. `club_source` says which; `club_note` carries
   * "antes en BUR" when the two disagree (a transfer since the store was
   * built), null otherwise. Both optional so older API payloads type-check.
   */
  club_source?: 'bootstrap' | 'store' | null;
  club_note?: string | null;
}

/**
 * i85–i87: how the exploiter table was scoped, when it was. Absent/null on
 * the league-wide answer. `source` is 'inferred' when the backend recovered
 * the team from the user's own question rather than the model's tool call.
 */
export interface ZonalTeamFilter {
  /** i90: null when the scope was derived from the calendar, not named. */
  requested: string | null;
  matched: string | null;
  source: 'explicit' | 'inferred' | 'fixtures' | null;
  min_shots?: number | null;
  zone_share_threshold?: number | null;
  /** i89: the scope may be several teams; `matched` is the joined display. */
  requested_teams?: string[];
  matched_teams?: string[];
  unmatched_teams?: string[];
  /**
   * i90: present only when `source === 'fixtures'` — the scope came from
   * `opponent`'s own upcoming calendar, not a named team. `fixtures` lists
   * every scoped fixture (attacker-perspective `is_home`) for the card to
   * group by gameweek; `scheduled_opponents` mirrors `matched_teams` in
   * calendar order, spelling out where the scope came from.
   */
  fixture_window?: { from_gw: number; to_gw: number; horizon: number } | null;
  fixtures?: { gameweek: number; team: string; is_home: boolean }[];
  scheduled_opponents?: string[];
  /**
   * True per-team candidate counts before the per-team cap, so a team with
   * 0 rows shown can be told apart from "no fit" (0) vs. "hit the cap"
   * (n > rows actually shown).
   */
  candidates_per_team?: Record<string, number> | null;
}

/**
 * Which season the zonal answer's data is from, and whether that is the season
 * currently being played (i74). `season` is read from the tactical store's own
 * provenance pointer, and `live_season` is derived from the live FPL bootstrap,
 * so `status` can genuinely be 'stale_season'.
 *
 * `label` is the ready-to-render Spanish stamp — the card renders it verbatim
 * so the badge and the text answers cannot word the same fact differently.
 */
export interface ZonalDataProvenance {
  season: string | null;
  /** Display form, e.g. '2025-26'. */
  season_label: string | null;
  live_season: string | null;
  is_current: boolean;
  /** 'current' | 'aged' | 'stale_season' | 'thin' | 'unverified' | 'unknown' */
  status: string;
  label: string;
  ingested_at: string | null;
  n_matches: number | null;
  n_shots: number | null;
}

/** zonal_opportunity field — non-null when intent=zonal_opportunity AND outcome=ok */
/** How much the team on a zonal card concedes: every shot, per match. Rank 1 = concedes most. */
export interface ZonalLevel {
  xga_per_game: number;
  league_avg: number;
  rank: number;
  teams: number;
  matches: number;
  above_average: boolean;
  /** "8.º más alto" / "8th highest". */
  rank_text: string;
  /** The same facts in one line (the text answer's). */
  line: string;
  /** From FPL's scores over the same matches; null when any of them is not found. */
  goals_per_game: number | null;
}

export interface DefensiveZonesMeta {
  opponent: string;
  weakness_label: string;
  verdict: string;
  zones: DefensiveZoneCell[];
  exploiters: ZonalExploiter[];
  penalty_xga_per_game: number;
  ai_active: boolean;
  /**
   * i74 season stamp. Optional/nullable so responses from API deployments
   * predating i74 still type-check; the card just omits the stamp then.
   */
  data_provenance?: ZonalDataProvenance | null;
  /** i85–i87 team scope; absent/null when the table is league-wide. */
  team_filter?: ZonalTeamFilter | null;
  /**
   * i89: how strong the top weak zone is. 'marginal' (< +15%) means the
   * verdict already says "no clear weakness" and the table is a marginal
   * read, not a strong one. Absent on pre-i89 payloads.
   */
  weakness_strength?: 'clear' | 'marginal' | 'none' | null;
  /** What the fit column means, in the backend's words. */
  fit_legend?: string | null;
  /**
   * i91: `false` for a "zonas débiles de X" turn with no players/exploiting
   * asked about — the card renders the pitch view WITHOUT the "Quién lo
   * explota" table or its empty-state text, since nobody asked and none
   * were looked for. `true` (the default — absent means true, matching
   * every payload before i91) means `exploiters` is a real result: `[]`
   * there is a genuine "zero players fit" finding worth showing.
   */
  has_exploiters?: boolean;
  /**
   * The 3 edge-of-box cells (left, central, right), same shape as `zones`.
   * The headline can name a frontal zone, so the pitch draws them; absent/
   * empty on older payloads (the card then draws the box only).
   */
  frontal_zones?: DefensiveZoneCell[];
  /** Absent/null on older payloads. */
  level?: ZonalLevel | null;
}

// ---------------------------------------------------------------------------
// Player snapshot types (single-player detail card)
// Source: fpl_grounded_assistant/final_response.py → PlayerSnapshotMeta
// ---------------------------------------------------------------------------

/** player_snapshot field — non-null when intent=player_snapshot AND outcome=ok */
export interface PlayerSnapshotMeta {
  id: number;
  web_name: string;
  team_short: string;
  position: FplPosition;
  minutes_played_season: number;
  /** 'Available' | 'Doubtful' | 'Injured' | 'Suspended' | 'Not in squad' | 'Unavailable' | 'Unknown' */
  status: string;
  /** i151: `status` in Spanish for the badge text; the English `status` still drives tone. Absent on older payloads. */
  status_label?: string;
  news: string;
  /** i151c: `news` in Spanish when it matches a known FPL template, else the original. Absent on older payloads. */
  news_label?: string;
  news_added: string | null;
  chance_of_playing_this_round: number | null;
  form: number;
  total_points: number;
  points_per_game: number;
  expected_goals: number;
  expected_assists: number;
  expected_goal_involvements: number;
  expected_goals_conceded: number;
  ict_index: number;
  influence: number;
  creativity: number;
  threat: number;
  saves: number;
  yellow_cards: number;
  red_cards: number;
  /** Additive snapshot fields; optional for rolling compatibility with older API deployments. */
  expected_goals_per_90?: number;
  expected_assists_per_90?: number;
  expected_goal_involvements_per_90?: number;
  ict_index_per_90?: number;
  defensive_contribution?: number;
  defensive_contribution_per_90?: number;
  /** Tenths of £ (e.g. 155 → £15.5m). */
  now_cost: number;
  selected_by_percent: number;
  transfers_in_event: number;
  transfers_out_event: number;
  penalties_order: number | null;
  direct_freekicks_order: number | null;
  corners_and_indirect_freekicks_order: number | null;
  /** Next-N fixture strip (reuses the fixture_run tool's FixtureEntry shape). Empty when the player's team isn't covered by bootstrap["team_fixtures"]. */
  fixtures: FixtureEntry[];
  /**
   * Bloque 10: zonal profile vs the PENDING matches of the next 3 gameweeks.
   * null/absent = the "Zonas" section is omitted. Optional for rolling
   * compatibility with older API deployments.
   */
  zonal?: PlayerZonalOutlookMeta | null;
  /** His stored shots as dots for the «Zonas» section's shots view; absent = no switch. */
  shots?: ShotDot[];
  /**
   * The fixture strip's axis from the role he was listed to start in (backend, licensed
   * lineups). Absent/null = the strip goes by FPL position.
   */
  strip_axis?: FixtureAxis | null;
  /**
   * The verdict above the card: 0-3 conclusions the card itself doesn't show, in priority order.
   * Structured, worded by the UI. Absent/empty = no verdict block.
   */
  conclusions?: PlayerConclusion[];
  /**
   * «Explorar» pills at the foot of the card, one per verdict line that has a deeper card
   * (position, zonal), display order. Empty/absent = no section at all.
   */
  signals?: PlayerSignal[];
}

/**
 * A "go deeper" link of the player card. `position` = the «Explorar» pill; `zone` = the team zonal question that
 * closes the «Zonas» section. `label` names the destination and `send_text` (sent verbatim on tap) arrive localized.
 */
export interface PlayerSignal {
  kind: 'position' | 'zone';
  label: string;
  send_text: string;
}

/** The verdict's position line: the role word when his off-line starts agree on it, else the line word. */
export type PlayerPositionRole =
  | 'winger' | 'wing_back' | 'forward' | 'attacking_mid' | 'central_mid' | 'holding_mid' | 'centre_back' | 'full_back';

export type PlayerPosition = 'GKP' | 'DEF' | 'MID' | 'FWD';
export type SetPiece = 'penalties' | 'free_kicks' | 'corners';

/** "top N %" of his FPL position on a per-90 metric (players with 450+ minutes). */
export interface PlayerConclusionEvidence {
  metric: 'xgi_per_90' | 'dc_per_90' | 'cs_per_90';
  top_pct: number;
  position: PlayerPosition;
}

export type PlayerConclusion =
  | {
      key: 'availability';
      /** FPL status code: d doubtful, i injured, s suspended, u unavailable, n not in squad, a available (chance < 100). */
      params: { status: 'd' | 'i' | 's' | 'u' | 'n' | 'a'; chance: number | null };
      /** FPL's own news text and the date FPL added it, as they exist. */
      evidence: { news: string; news_added: string | null } | null;
    }
  | { key: 'points_attack' | 'points_defence' | 'points_clean_sheets'; params: { position: PlayerPosition }; evidence: PlayerConclusionEvidence | null }
  | {
      key: 'position';
      params: { role?: PlayerPositionRole; line?: PlayerPosition; starts: number; games: number };
      /** The gameweeks of his starts in the position card's window (its «J5–J10»). */
      evidence: { gw_from: number; gw_to: number } | null;
    }
  | { key: 'set_pieces'; params: { pieces: SetPiece[] }; evidence: null }
  | { key: 'starts'; params: { starts: number; games: number }; evidence: null }
  | { key: 'zonal'; params: { opponents: string[] }; evidence: null };

/** A zone where the player concentrates xG. `share` is a 0-1 FRACTION of his non-penalty xG; convert to % once, at display time. */
export interface PlayerZonalZone {
  zone: string;
  share: number;
}

/** A zone where the rival concedes above average AND the player concentrates xG (`player_share` is a 0-1 fraction). */
export interface PlayerZonalMatch {
  zone: string;
  delta_vs_avg: number;
  player_share: number;
}

/** One pending match. `no_data` = the rival is absent from the store (NOT neutral). */
export interface PlayerZonalFixture {
  gameweek: number;
  fixture_id: number | null;
  opponent: string;
  opponent_short: string;
  is_home: boolean;
  status: 'favorable' | 'neutral' | 'no_data';
  matches: PlayerZonalMatch[];
  /** How much the rival concedes, in one line; null/absent when unknown. */
  level_text?: string | null;
}

/**
 * Source: final_response.py -> PlayerZonalCardMeta. The card of a focused zonal question:
 * a short header plus the player card's own «Zonas» block.
 */
export interface PlayerZonalCardMeta {
  id: number;
  web_name: string;
  team_short: string;
  position: string;
  zonal: PlayerZonalOutlookMeta;
  /** Only the section's closing `zone` link, when it applies. */
  signals?: PlayerSignal[];
  /** His stored shots as dots; empty or absent = no «shots» view. */
  shots?: ShotDot[];
}

export type ShotOutcome = 'goal' | 'on_target' | 'off_target' | 'blocked';

/** One shot as a dot, in the shot store's frame, with what its hover shows. Source: shot_map.py. */
export interface ShotDot {
  x: number;
  y: number;
  xg: number;
  outcome: ShotOutcome;
  player: string;
  /** null when the store has no minute for it. */
  minute: number | null;
  opponent_short: string;
}

export interface ShotTotals {
  shots: number;
  goals: number;
  xg: number;
}

/** Source: shot_map.py -> team_shot_map. */
export interface TeamShotMapBody {
  team: { id: number; name: string; short_name: string };
  shots: ShotDot[];
  totals: ShotTotals & { penalties: number };
  /** Oldest first. */
  matches: (ShotTotals & { gameweek: number | null; opponent_short: string; is_home: boolean })[];
  data_provenance: ZonalDataProvenance | null;
}

/**
 * Source: final_response.py -> PlayerZonalOutlookMeta. Window = first
 * gameweek with a pending match of the player's current team, plus the two
 * after it; in-play and finished matches are excluded.
 */
export interface PlayerZonalOutlookMeta {
  zones: PlayerZonalZone[];
  gw_from: number;
  gw_to: number;
  fixtures: PlayerZonalFixture[];
  /** 'no_data' = availability verdict, not "no standout cross". */
  verdict_kind: 'favorable' | 'neutral' | 'no_data' | 'profile';
  verdict: string;
  data_provenance: ZonalDataProvenance | null;
}

// ---------------------------------------------------------------------------
// Resource rows types (A2 post-graduation — @resource rendering)
// ---------------------------------------------------------------------------

/** One row in a metric-ranked resource (top_form/top_xg/top_xa/top_xgi/top_points/top_minutes/popular). */
export interface ResourceRankingRow {
  web_name: string;
  team_short: string;
  position: FplPosition;
  value: number;
}

/** One row in @injuries. */
export interface InjuryRow {
  web_name: string;
  team_short: string;
  position: FplPosition;
  status_label: string;
  chance_of_playing: number | null;
  news: string;
  news_added: string | null;
}

/** Identifier for the 8 supported resources. */
export type ResourceKind =
  | 'top_form'
  | 'top_xg'
  | 'top_xa'
  | 'top_xgi'
  | 'top_points'
  | 'top_minutes'
  | 'popular'
  | 'injuries';

/** Full resource_rows payload, populated for @resource turns. */
export interface ResourceRows {
  resource: ResourceKind;
  title: string;
  columns: string[];
  rows: ResourceRankingRow[] | InjuryRow[];
  data_age?: Record<string, unknown> | null;
}

// ---------------------------------------------------------------------------
// Table conclusions (table_conclusions payload) — the verdict above a table card
// ---------------------------------------------------------------------------

/**
 * One conclusion about a table. `gap`: the leader(s) are clear of the next row on `metric`
 * (a canonical metric id). `concentration`: `count` of `total` rows share a position or team.
 * `opportunity`: a row few managers own (`evidence.value` is a percent). `reading`: how to read
 * the table (a season total rewards minutes).
 */
export type TableConclusion =
  | {
      key: 'gap';
      params: { leaders: string[]; metric: string };
      evidence: { next_rank: number; next_value: number; lead_values: number[] } | null;
    }
  | { key: 'concentration'; params: { kind: 'position' | 'team'; value: string; count: number; total: number }; evidence: null }
  | { key: 'opportunity'; params: { name: string; kind: 'ownership' }; evidence: { value: number } | null }
  | { key: 'reading'; params: { kind: 'total_metric' }; evidence: null };

// ---------------------------------------------------------------------------
// Generic card types (Track B — generic_card payload)
// Fallback structured card for intents without a bespoke component.
// ---------------------------------------------------------------------------

/** Semantic tone used by generic_card pills/hero — maps to Bendito Fantasy
 *  turquoise/gold/coral/gray via lib/theme GENERIC_TONE_CLASSES. */
export type Tone = 'good' | 'warn' | 'bad' | 'neutral';

/** Accent palette the backend can select for a generic_card. */
export type GenericCardAccent =
  | 'turquoise'
  | 'cyan'
  | 'coral'
  | 'gold'
  | 'purple'
  | 'gray';

/** Big Archivo Black hero stat — optional single headline number. */
export interface GenericCardHero {
  value: string;
  label: string;
  tone: Tone | null;
}

/** One tinted pill in the title row. */
export interface GenericCardPill {
  label: string;
  tone: Tone;
}

/** One CardTable column descriptor. */
export interface GenericCardColumn {
  header: string;
  align: 'left' | 'right';
  kind: 'text' | 'mono' | 'badge';
}

/**
 * generic_card field — non-null when outcome='ok' and the intent has no
 * bespoke structured component (see AskResponse.generic_card).
 *
 * rows: each entry's length MUST equal columns.length (backend-enforced;
 * the UI does not validate this at runtime — CardTable renders defensively
 * by index and drops cells past columns.length).
 */
export interface GenericCardMeta {
  /** One figure per match, oldest first. The key is absent on cards that have no series. */
  match_bars?: { label: string; points: { label: string; value_text: string; size: number }[] } | null;
  accent: GenericCardAccent;
  title: string;
  subtitle: string | null;
  hero: GenericCardHero | null;
  pills: GenericCardPill[];
  columns: GenericCardColumn[];
  rows: string[][];
  footer: string | null;
  /** R6 two-player comparison (get_player_involvement with compare_player); null/absent on every other card. */
  involvement_compare?: InvolvementCompareMeta | null;
  /** Position changes: the mini-pitch (old -> new starting role, or FPL listing -> played role); null elsewhere. */
  position_pitch?: PositionPitchMeta | null;
  /** Optional badge text -> tone: a badge cell whose text is a key is drawn in that tone (EO cards); absent elsewhere. */
  badge_tones?: Record<string, Tone> | null;
}

export type InvolvementSide = 'a' | 'b';
export type InvolvementTrend = 'up' | 'down' | 'flat';

/** One per-90 row. winner null = tie at the shown precision, unknown, or a metric without a winner (backward share). */
export interface InvolvementPer90Row {
  metric: 'touches' | 'key_passes' | 'passes' | 'pass_accuracy' | 'backward_share';
  label: string;
  a: number | null;
  b: number | null;
  winner: InvolvementSide | null;
  unit: '' | '%';
}

/** One per-match series on the shared gameweek axis. null = no value (not played that gameweek, or unknown), never 0. */
export interface InvolvementSeriesMetric {
  metric: 'touches' | 'key_passes' | 'passes';
  label: string;
  a: (number | null)[];
  b: (number | null)[];
  trend_a: InvolvementTrend | null;
  trend_b: InvolvementTrend | null;
  avg_a: number | null;
  avg_b: number | null;
  avg_winner: InvolvementSide | null;
}

/** Built by the backend (atomic_tool_cards.compose_involvement_compare_card); every string is already localized. */
export interface InvolvementCompareMeta {
  a: { name: string; team: string | null };
  b: { name: string; team: string | null };
  per90: InvolvementPer90Row[];
  series: { gameweeks: (number | null)[]; gw_labels: string[]; metrics: InvolvementSeriesMetric[] };
  labels: {
    title: string;
    view_per90: string;
    view_series: string;
    avg: string;
    trend_up: string;
    trend_down: string;
    trend_flat: string;
  };
  footer: string;
  note: string | null;
  provenance: string | null;
}

// ---------------------------------------------------------------------------
// Debug bundle — debug_only, never in production
// Source: http_contract_fixtures.json → _meta.response_debug_only_fields
// ---------------------------------------------------------------------------

/** Present only when request debug=true. Excluded from stable contract. */
export interface DebugBundle {
  response_text: string;
  llm_text: string;
  violations: string[];
  prompt_used: string;
  model: string;
  /** null=deterministic routing, 'intent_hint'=hint fired, 'llm_classifier'=LLM used */
  classification_source: 'intent_hint' | 'llm_classifier' | null;
}

// ---------------------------------------------------------------------------
// Quota types (P3 — visual quota indicator)
// Mirrors fpl_grounded_assistant.quota.QuotaCheck dataclass.
// ---------------------------------------------------------------------------

/**
 * Response shape for GET /quota (forwarded via GET /api/quota).
 * Used by QuotaIndicator to display daily/monthly remaining counts.
 */
export interface QuotaStatus {
  allowed: boolean;
  tier: string;
  daily_tokens_used: number;
  daily_message_count: number;
  monthly_tokens_used: number;
  monthly_message_count: number;
  daily_token_cap: number;
  monthly_token_cap: number;
  daily_message_cap: number;
  monthly_message_cap: number;
  /** Non-null when allowed=false — machine-readable reason code. */
  reason: string | null;
  /** Spanish upgrade prompt — non-null when allowed=false. */
  upgrade_prompt_es: string | null;
  /** English upgrade prompt — non-null when allowed=false. */
  upgrade_prompt_en: string | null;
}

/** A starting role as the provider names it, plus its FPL line. Never a grid cell (its columns flip between matches). */
export interface PitchRole {
  detailed_position?: string | null;
  side?: string | null;
  line?: string | null;
  /** Only on the FPL listing end of a gap: the position FPL lists the player in (DEF/MID/FWD). */
  fpl_position?: string | null;
}

/** Built by the backend (atomic_tool_cards._position_pitch); every string is already localized, numbers are raw. */
export interface PositionPitchMeta {
  kind: 'switch' | 'fpl_listing' | 'steady';
  /** null on the steady pitch: nothing to come from. */
  from: PitchRole | null;
  to: PitchRole;
  /** Steady pitch only: the other roles he started in when none holds more than half, with their counts. */
  others?: Array<PitchRole & { starts: number; label: string }>;
  labels: { from: string; to: string; table: string; before: string; after: string };
  rows: Array<{ metric: string; label: string; before?: number | null; after?: number | null; value?: number | null }>;
  note: string | null;
  /** One observed line: teammates whose absence from the XI coincided with the starts shown (never a cause). */
  associations?: string | null;
  claim_status: string;
}

// --- Query layer: the reading line (backend query_reading.render_reading) ---

/** A typed query spec. Opaque to the UI: a tap sends it back exactly as received. */
export type QuerySpecDict = Record<string, unknown>;

/** What one option changes; `POST /card` applies it to the card's spec. */
export interface QueryTap {
  part: string;
  value: unknown;
}

export interface QueryReadingAlternative {
  label: string;
  spec: QuerySpecDict;
  /** On a reading pill's options. A clarify chip has none: its `spec` is run as it is. */
  tap?: QueryTap;
}

/** An edit of a query card: its spec with a tap to apply, or a chip's whole spec. */
export interface QueryCardChange {
  spec: QuerySpecDict;
  tap?: QueryTap;
}

/** `POST /card` kind `query`: the edited card and the fields of the answer that go with it. */
export interface QueryCardBody {
  v: number;
  kind: 'query';
  card: QueryBlock;
  final_text: string;
  outcome: Outcome;
  supported: boolean;
  review_passed: boolean;
}

export interface QueryReadingPart {
  /** The backend may add kinds; the UI draws any part from its label. */
  kind: string;
  label: string;
  value: unknown;
  editable: boolean;
  alternatives: QueryReadingAlternative[];
  /** This part stopped a non-complete answer. */
  braked: boolean;
}

export interface QueryReading {
  parts: QueryReadingPart[];
  text: string;
  lang: 'es' | 'en';
}

export interface QueryContext {
  spec: QuerySpecDict;
  /** The "Not this" chip was tapped before this message. */
  not_this: boolean;
}

export type QueryState = 'complete' | 'needs_clarification' | 'unsupported_constraint' | 'data_unavailable';

/** One side of a comparison. Every `_text` field is formatted by the server. */
export interface QueryComparisonSide {
  label: string;
  gameweeks: number[];
  n: number;
  home: number;
  away: number;
  mean_fdr_text: string | null;
  value_text: string;
  total_text: string;
  per_match_text: string;
  per_match_values_text: string[];
  /** The column heading ("Con X") and what it covers ("J1–J6 · 6 partidos"). */
  title: string;
  detail: string;
  /** Home and away matches, and today's mean difficulty. */
  venue_text: string;
}

/** One statistic of a comparison; `sides` follows the order of `QueryComparison.sides`. */
export interface QueryComparisonMetric {
  key: string;
  label: string;
  /** Which figure the big number is. */
  headline: 'per_match' | 'total';
  /** What the big number is, e.g. "goles por partido". */
  hero_label: string;
  sides: {
    value_text: string;
    total_text: string;
    /** Null for a count that has no per-match figure. */
    per_match_text: string | null;
    /** The headline as a number, for the bar only (the middle of a range). */
    size: number;
    /** `short_text` is sent for a range, for the narrow column. */
    series: { label: string; value_text: string; size: number; short_text?: string }[];
  }[];
}

export interface QueryComparison {
  metrics: QueryComparisonMetric[];
  club: string;
  metric_header: string;
  /** [match_set, compare_to] */
  sides: QueryComparisonSide[];
  mixed: Array<{ gameweek: number; minutes: number }>;
  /** Gameweeks left out because the player had not joined yet; `notes` carries the line that says so. */
  before_join: number[];
  small_sample: boolean;
  ranges_overlap: boolean;
}

/** The `query` block of an /ask or /session answer; null on every other turn. */
export interface QueryBlock {
  v: number;
  lang: 'es' | 'en';
  /** A state the UI does not know renders as text only. */
  state: QueryState | (string & {});
  reason: string | null;
  spec: QuerySpecDict | null;
  /** Null when the call could not be read at all: then there is only `message`. */
  reading: QueryReading | null;
  /** The same column and cell shape as GenericCardMeta. Complete list answers only. */
  table: Pick<GenericCardMeta, 'columns' | 'rows'> | null;
  comparison: QueryComparison | null;
  chips: QueryReadingAlternative[];
  /** Ready lines in the answer's language. */
  notes: string[];
  /** The one sentence the card does not otherwise show (a question, what cannot be computed); null on complete. */
  message: string | null;
  /** Small print under the card; null when there is none. */
  footnote: string | null;
  sum_check: 'passed' | 'not_checked' | 'not_applicable' | null;
  /** Reading-part kinds a tap or correction changed. */
  changed_parts: string[];
}

// Source: fpl_grounded_assistant/team_card.py (POST /card kind team)
export interface TeamCardMetric {
  total: number | null;
  per_match: number | null;
  /** [low, high] when the source disagrees with itself. */
  range: [number, number] | null;
  per_match_range: [number, number] | null;
  matches: number | null;
  reason: string | null;
  missing_gameweeks: number[];
}

export type TeamCardWindow = Record<'goals_for' | 'goals_against' | 'xg_for' | 'xg_against', TeamCardMetric>;

export interface TeamCardStats {
  recent_gameweeks: number;
  season: TeamCardWindow;
  recent: TeamCardWindow;
}

export interface TeamCardBody {
  v: 1;
  kind: 'team';
  data_stamp: string;
  card: {
    team: { id: number; name: string; short_name: string };
    table: {
      position: number;
      teams: number;
      played: number;
      won: number;
      drawn: number;
      lost: number;
      gf: number;
      ga: number;
      gd: number;
      points: number;
      form: {
        gameweek: number | null;
        opponent_short: string;
        is_home: boolean;
        goals_for: number;
        goals_against: number;
        result: 'W' | 'D' | 'L';
      }[];
    } | null;
    stats: TeamCardStats | null;
    fixtures: { next: FixtureEntry[]; blank_gameweeks: number[]; double_gameweeks: number[] } | null;
    players:
      | { id: number; web_name: string; position: string; total_points: number; price: number | null }[]
      | null;
    last_finished_gameweek: number | null;
    data_provenance: ZonalDataProvenance | null;
  };
}

export interface TeamChipMeta {
  team_id: number;
  name: string;
}
