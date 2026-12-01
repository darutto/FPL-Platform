/**
 * /dev/composed — a local check of composed cards from preset specs, until the chat's door returns them.
 * 404 unless FPL_COMPOSER is on in this server's environment (read per request, never in the browser).
 * The cards come from POST /card, so the viewer must be signed in and the backend needs the same flag.
 */
import { notFound } from 'next/navigation';
import ComposedDev from './ComposedDev';

export const dynamic = 'force-dynamic';

export default function ComposedDevPage() {
  // The same spellings the backend accepts (query_spec_v2.composer_enabled).
  const flag = (process.env.FPL_COMPOSER ?? '').trim().toLowerCase();
  if (!['1', 'true', 'on', 'yes'].includes(flag)) notFound();
  return <ComposedDev />;
}
