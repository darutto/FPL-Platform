/**
 * Typed API client for the FPL Grounded Assistant backend.
 *
 * All requests go through /api/proxy (server-side Next.js route) to avoid
 * CORS and keep the backend URL out of the browser bundle.
 *
 * HTTP status contract (from http_contract_fixtures.json):
 *   200  — processed; inspect outcome/supported for domain result
 *   422  — malformed request (missing question)
 *   429  — session cap (sessions only)
 *   503  — backend not initialised
 */
import type { AskRequest, AskResponse, EoPollResponse } from './types';
import type { SessionSeed } from './session-seed';
import { translate } from './i18n/dictionary';
import { DEFAULT_LOCALE, type Locale } from './i18n/locale';

/** Returned by POST /session (create session). */
export interface CreateSessionResult {
  session_id: string;
  created_at: number;
  expires_after_seconds: number;
}

/**
 * The text to show for an API failure, in the language showing. The two errors the client words
 * itself (session cap, expired session) come from the dictionary; anything else keeps the
 * message the failure carried.
 */
export function apiErrorText(err: FplApiError, locale: Locale): string {
  // Only the messages this file words itself are swapped; a generic "Request failed (429)" is left alone.
  if (err.message === translate(DEFAULT_LOCALE, 'error.sessionLimit')) return translate(locale, 'error.sessionLimit');
  if (err.message === translate(DEFAULT_LOCALE, 'error.sessionExpired')) return translate(locale, 'error.sessionExpired');
  return err.message;
}

export class FplApiError extends Error {
  constructor(
    public readonly status: number,
    message: string,
  ) {
    super(message);
    this.name = 'FplApiError';
  }
}

/**
 * Send a stateless question to POST /ask via the proxy.
 *
 * Always render response.final_text regardless of outcome.
 * Check response.supported and response.outcome for routing decisions.
 * Structured metadata fields (captain, comparison, etc.) are non-null
 * only when outcome='ok' and the matching intent fired.
 */
export async function ask(request: AskRequest): Promise<AskResponse> {
  const res = await fetch('/api/proxy', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(request),
  });

  if (res.status === 422) {
    throw new FplApiError(422, 'Question is required');
  }
  if (res.status === 503) {
    throw new FplApiError(503, 'Backend not ready — try again shortly');
  }
  if (!res.ok) {
    throw new FplApiError(res.status, `Request failed (${res.status})`);
  }

  return res.json() as Promise<AskResponse>;
}

/**
 * One poll of a "computing" EO answer (POST /eo/poll via the proxy): no model, no quota turn.
 * Throws FplApiError with the HTTP status (401 signed out, 429 too often).
 */
export async function eoPoll(body: {
  tool: 'get_league_eo' | 'get_near_rank_eo';
  team_id?: number;
  gw?: number;
  league_id?: number | null;
  league_name?: string | null;
  locale?: string;
}): Promise<EoPollResponse> {
  const res = await fetch('/api/eo-poll', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(body),
  });
  if (!res.ok) throw new FplApiError(res.status, `Request failed (${res.status})`);
  return res.json() as Promise<EoPollResponse>;
}

/**
 * Ask the backend to start the EO jobs for the connected team (and main league) ahead of the first question
 * (POST /eo/warm via the proxy). Fire-and-forget: callers ignore the result and every failure.
 */
export async function eoWarm(body: { team_id: number; league_id?: number | null }): Promise<void> {
  await fetch('/api/eo-warm', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ team_id: body.team_id, ...(body.league_id != null ? { league_id: body.league_id } : {}) }),
  });
}

/**
 * Create a new conversation session via the proxy.
 *
 * Returns a session_id to hold in React state. The session is in-memory on
 * the backend — it does not survive server restarts or page refreshes.
 * Throws FplApiError 429 when the backend session cap is reached.
 *
 * `seed` (optional) carries the prior turn's already-resolved state (see
 * buildSessionSeed) so a follow-up session doesn't start with no memory of
 * a turn that happened over the stateless /ask endpoint before it existed.
 * Omitted or empty — the request is sent bodiless, identical to before this
 * parameter existed.
 */
export async function createSession(seed?: SessionSeed): Promise<CreateSessionResult> {
  const hasSeed = seed != null && Object.keys(seed).length > 0;
  const res = await fetch('/api/session', {
    method: 'POST',
    ...(hasSeed
      ? { headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(seed) }
      : {}),
  });

  if (res.status === 429) {
    // Default (Spanish) wording; the chat shows the language it is in (see apiErrorText).
    throw new FplApiError(429, translate(DEFAULT_LOCALE, 'error.sessionLimit'));
  }
  if (res.status === 503) {
    throw new FplApiError(503, 'Backend not ready — try again shortly');
  }
  if (!res.ok) {
    throw new FplApiError(res.status, `Session creation failed (${res.status})`);
  }

  return res.json() as Promise<CreateSessionResult>;
}

/**
 * Ask a question within an existing session via the proxy.
 *
 * The backend resolves pronouns and references against previous turns.
 * Returns AskResponse shape (session_id present in the wire body but not
 * modelled here — it is not needed by the renderer).
 * Throws FplApiError 404 when the session has expired or was not found.
 */
export async function sessionAsk(
  sessionId: string,
  request: AskRequest,
): Promise<AskResponse> {
  const res = await fetch(`/api/session/${encodeURIComponent(sessionId)}/ask`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(request),
  });

  if (res.status === 404) {
    throw new FplApiError(404, translate(DEFAULT_LOCALE, 'error.sessionExpired'));
  }
  if (res.status === 422) {
    throw new FplApiError(422, 'Question is required');
  }
  if (res.status === 503) {
    throw new FplApiError(503, 'Backend not ready — try again shortly');
  }
  if (!res.ok) {
    throw new FplApiError(res.status, `Request failed (${res.status})`);
  }

  // SessionAskResponse is structurally a superset of AskResponse (adds session_id).
  // The renderer consumes only AskResponse fields — cast is safe.
  return res.json() as Promise<AskResponse>;
}

/**
 * Clear and remove a session via the proxy.
 *
 * Fire-and-forget safe: 404 (already expired/gone) is treated as success.
 * Called when the user resets or leaves session mode.
 */
export async function clearSession(sessionId: string): Promise<void> {
  const res = await fetch(`/api/session/${encodeURIComponent(sessionId)}`, {
    method: 'DELETE',
  });

  // 404 = session already expired or gone — treat as a successful clear
  if (!res.ok && res.status !== 404) {
    throw new FplApiError(res.status, `Session clear failed (${res.status})`);
  }
}
