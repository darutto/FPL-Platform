/**
 * Intent renderer selection (V2 Phase 2c — stateless).
 *
 * Pure function — no React, no side effects. Returns which structured
 * component should render under final_text, or null for text-only.
 *
 * Rendering invariants (from FINAL_RESPONSE_CONTRACT.md):
 *   - Always render final_text first; structured components are additive.
 *   - Only render when outcome === 'ok' AND the matching conditional field
 *     is non-null. The non-null check is required: the field CAN be null
 *     on ok turns if the intent was resolved by a sub-path.
 *   - Do not gate any rendering logic on debug-only fields.
 *
 * RENDERED (Phase 2c):
 *   captain_score      → 'captain'            (captain field non-null)
 *   compare_players    → 'comparison'         (comparison field non-null)
 *   rank_candidates    → 'ranking'            (captain_ranking non-null, length > 0)
 *   transfer_advice    → 'transfer'           (transfer field non-null)
 *   chip_advice        → 'chip'               (chip field non-null)
 *   player_fixture_run → 'fixture_run'        (fixture_run non-null, fixtures.length > 0)
 *   differential_picks → 'differential'       (differential non-null, picks.length > 0)
 *   zonal_opportunity  → 'defensive_zones'    (zonal_opportunity non-null, zones.length > 0) (T4b)
 *   player_snapshot    → 'player_snapshot'    (player_snapshot field non-null)
 *   player_zonal_outlook → 'player_zonal'     (player_zonal non-null, zonal.zones.length > 0)
 *   team_card          → 'team_card'          (team_card non-null)
 *   team_shot_map      → 'team_shot_map'      (shot_map non-null)
 *   @top_form/xg/etc.  → 'resource_ranking'  (resource_rows non-null, resource != 'injuries')
 *   @injuries          → 'resource_injuries'  (resource_rows non-null, resource === 'injuries')
 *   injury_list         → 'generic_injuries'  (generic_card non-null, rows.length > 0) (Track B)
 *   * (any intent, no bespoke match) → 'generic' (generic_card non-null) (Track B)
 *   search_web (premium) → 'web_search'      (web_search non-null; lowest precedence)
 *
 *   query (any outcome) → 'query'            (query block with a state the UI knows)
 *
 * TEXT-ONLY (Phase 2c, structured rendering deferred):
 *   multi_intent, current_gameweek, player_summary, player_resolve
 *
 * PRECEDENCE (Track B): generic_card sits BELOW every bespoke intent check
 * above (a bespoke field, when present, always wins) and ABOVE the
 * web_search fallback (lowest precedence of all).
 */
import type { AskResponse } from './types';

export type IntentView =
  | 'captain'
  | 'comparison'
  | 'ranking'
  | 'transfer'
  | 'chip'
  | 'fixture_run'
  | 'fixture_outlook'
  | 'differential'
  | 'transfer_suggestion'
  | 'multi_intent'
  | 'query'
  | 'defensive_zones'
  | 'player_snapshot'
  | 'player_zonal'
  | 'team_card'
  | 'team_shot_map'
  | 'resource_ranking'
  | 'resource_injuries'
  | 'generic_injuries'
  | 'generic'
  | 'web_search';

/**
 * Given a backend response, returns which structured intent component to
 * render below final_text, or null if the turn should be text-only.
 *
 * Called once per assistant message bubble.
 */
const QUERY_STATES = new Set(['complete', 'needs_clarification', 'unsupported_constraint', 'data_unavailable']);

export function selectIntentView(response: AskResponse): IntentView | null {
  // A query answer is decided by its own state alone: the refusals are not 'ok' and still show their card.
  // A state this UI does not know shows the text and nothing else, never an empty table.
  if (response.query != null) {
    return QUERY_STATES.has(response.query.state) ? 'query' : null;
  }

  if (response.outcome !== 'ok') return null;

  // Resource rows — most specific signal: if present, render the resource view
  // regardless of intent. (A2 post-graduation)
  if (response.resource_rows != null) {
    return response.resource_rows.resource === 'injuries'
      ? 'resource_injuries'
      : 'resource_ranking';
  }

  if (response.intent === 'captain_score' && response.captain != null) {
    return 'captain';
  }
  if (response.intent === 'compare_players' && response.comparison != null) {
    return 'comparison';
  }
  if (
    response.intent === 'rank_candidates' &&
    response.captain_ranking != null &&
    response.captain_ranking.length > 0
  ) {
    return 'ranking';
  }
  if (response.intent === 'transfer_advice' && response.transfer != null) {
    return 'transfer';
  }
  if (response.intent === 'chip_advice' && response.chip != null) {
    return 'chip';
  }
  if (
    response.intent === 'player_fixture_run' &&
    response.fixture_run != null &&
    response.fixture_run.fixtures.length > 0
  ) {
    return 'fixture_run';
  }
  if (
    response.intent === 'differential_picks' &&
    response.differential != null &&
    response.differential.picks.length > 0
  ) {
    return 'differential';
  }
  if (
    response.intent === 'fixture_outlook' &&
    response.fixture_outlook != null &&
    response.fixture_outlook.teams.length > 0
  ) {
    return 'fixture_outlook';
  }
  if (
    response.intent === 'transfer_suggestion' &&
    response.transfer_suggestion != null &&
    response.transfer_suggestion.picks.length > 0
  ) {
    return 'transfer_suggestion';
  }
  if (
    response.intent === 'multi_intent' &&
    response.sub_responses != null &&
    response.sub_responses.length > 0
  ) {
    return 'multi_intent';
  }
  if (
    response.intent === 'zonal_opportunity' &&
    response.zonal_opportunity != null &&
    response.zonal_opportunity.zones.length > 0
  ) {
    return 'defensive_zones';
  }
  if (response.intent === 'team_card' && response.team_card != null) {
    return 'team_card';
  }
  if (response.intent === 'team_shot_map' && response.shot_map != null) {
    return 'team_shot_map';
  }
  if (response.intent === 'player_snapshot' && response.player_snapshot != null) {
    return 'player_snapshot';
  }
  if (
    response.intent === 'player_zonal_outlook' &&
    response.player_zonal != null &&
    response.player_zonal.zonal.zones.length > 0
  ) {
    return 'player_zonal';
  }

  // injury_list — routes through InjuriesTable's row treatment (status
  // badge, chance %, relative date) instead of the bare generic table.
  if (
    response.intent === 'injury_list' &&
    response.generic_card != null &&
    response.generic_card.rows.length > 0
  ) {
    return 'generic_injuries';
  }

  // generic_card fallback — any intent without a bespoke component above.
  // Must stay below every bespoke check and above web_search (lowest).
  if (response.generic_card != null) {
    return 'generic';
  }

  // Lowest precedence: web search is a premium fallback, not a routed intent.
  if (response.web_search != null) {
    return 'web_search';
  }

  return null;
}
