/**
 * queryContextForNextTurn — what the NEXT typed message carries so the server can read it as a correction.
 *
 * The chat posts plain turns to the stateless /ask, so the last query's spec travels with the client. Only
 * the immediately preceding assistant message counts: any other answer in between clears it. A tapped pill or
 * chip is not a message (lib/query-card.ts): it only changes the spec that card holds.
 *
 * Door v2 takes the bare spec of the card ON SCREEN (`card.spec` of the visible part). A visible part with no
 * card sends nothing: what the door read (`parts[].spec`) is never sent back.
 */
import type { ComposedSpec } from './composed-card';
import { isQueryV2, visiblePart } from './query-v2';
import type { AskResponse, QueryContext } from './types';

interface MessageLike {
  role: 'user' | 'assistant';
  response?: Pick<AskResponse, 'query'>;
}

export function queryContextForNextTurn(
  messages: readonly MessageLike[],
  notThis: boolean,
): QueryContext | ComposedSpec | undefined {
  const last = messages[messages.length - 1];
  if (!last || last.role !== 'assistant') return undefined;
  const query = last.response?.query;
  if (isQueryV2(query)) return query.parts[visiblePart(query)]?.card?.spec;
  const spec = query?.spec;
  return spec != null ? { spec, not_this: notThis } : undefined;
}
