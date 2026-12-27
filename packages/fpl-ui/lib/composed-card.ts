/**
 * The composed card (backend composer.py): its wire types and its one call, POST /card kind compose. No chat
 * message, no model, no quota. Every number arrives as `{value, display}`: `display` is what is written,
 * `value` only sets geometry. The UI formats no number.
 */
import { FplApiError } from './api';
import type { Locale } from './i18n/locale';

/** A v2 query spec, handed back to the server untouched. */
export type ComposedSpec = Record<string, unknown>;

export interface Formatted {
  value: number;
  display: string;
}

export interface ComposedTap {
  /** One of the backend's `query_taps_v2.PILL_PATHS`; the server refuses any other. */
  path: string;
  /** null clears the path. */
  value: unknown;
}

export interface ComposedReadingPart {
  key: string;
  text: string;
  /** Absent on a body from before the server sent pills. */
  alternatives?: { label: string; tap: ComposedTap }[];
}

export interface ComposedBlock {
  id: string;
  props: Record<string, unknown>;
  fallback_text: string;
}

/** A bare spec is the earlier shape, still accepted. */
export type ComposedChip = { label: string; spec: ComposedSpec } | ComposedSpec;

export interface ComposedCardData {
  template: string;
  fallback_level: number;
  reason: string | null;
  spec: ComposedSpec;
  reading: { parts: ComposedReadingPart[]; text: string };
  blocks: ComposedBlock[];
  coverage: Record<string, unknown>;
  chips: ComposedChip[];
  extras_unused: string[];
}

export interface ComposedRequest {
  spec: ComposedSpec;
  tap?: ComposedTap;
}

/** The new card, or `null` when the composer is off (404): nothing is drawn. */
export async function fetchComposedCard(request: ComposedRequest, locale: Locale): Promise<ComposedCardData | null> {
  const res = await fetch('/api/fpl-card', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ v: 1, kind: 'compose', ...request, locale }),
  });
  if (res.status === 404) return null;
  if (!res.ok) throw new FplApiError(res.status, `Request failed (${res.status})`);
  return ((await res.json()) as { card: ComposedCardData }).card;
}
