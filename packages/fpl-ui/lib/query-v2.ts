/**
 * Door v2's `query` answer (backend query_tool_v2): one message read as one or more parts, each with a composed
 * card or a question. The backend sends `v: 2` only with FPL_QUERY_DOOR_V2 and FPL_COMPOSER on, so that field is
 * the whole switch: any other answer is drawn as before. It travels in `AskResponse.query`, whose declared type is
 * v1's; `isQueryV2` is how a v2 body is told apart.
 */
import type { ComposedCardData, ComposedSpec } from './composed-card';

export interface QueryPartV2 {
  state: string;
  reason: string | null;
  reason_kind: string | null;
  /** The sentence a part with no card says. */
  message: string | null;
  quotes: string[];
  /** What the door read. Never sent back: a follow-up edits the card on screen, whose spec is `card.spec`. */
  spec: ComposedSpec | null;
  chips: { label: string; spec: ComposedSpec }[];
  card: ComposedCardData | null;
}

export interface QueryBlockV2 {
  v: 2;
  lang: 'es' | 'en';
  state: string;
  reason: string | null;
  message: string | null;
  parts: QueryPartV2[];
  context_ignored: string[];
  not_expressible: { kind: string; quote: string | null; part: number | null }[];
  unread: string[];
  followup_of_card: boolean;
  /** UI only: the page of the flip set on screen. */
  visible_part?: number;
}

export function isQueryV2(query: unknown): query is QueryBlockV2 {
  const block = query as Partial<QueryBlockV2> | null | undefined;
  return block != null && block.v === 2 && Array.isArray(block.parts);
}

/** The page on screen, kept inside the parts there are. */
export function visiblePart(query: QueryBlockV2): number {
  return Math.min(Math.max(query.visible_part ?? 0, 0), Math.max(query.parts.length - 1, 0));
}
