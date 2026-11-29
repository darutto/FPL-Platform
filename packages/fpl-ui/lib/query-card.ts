/**
 * A query card edited by a tap: POST /card kind query. No chat message, no model, no quota. The card is
 * replaced where it is; a failure leaves it as it was.
 */
import { FplApiError } from './api';
import type { QueryCardBody, QueryCardChange } from './types';
import type { Locale } from './i18n/locale';

export async function fetchQueryCard(change: QueryCardChange, locale: Locale): Promise<QueryCardBody> {
  const res = await fetch('/api/fpl-card', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ v: 1, kind: 'query', ...change, locale }),
  });
  if (!res.ok) throw new FplApiError(res.status, `Request failed (${res.status})`);
  return res.json() as Promise<QueryCardBody>;
}
