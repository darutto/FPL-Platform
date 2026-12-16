/**
 * FPL's fixture list with its current FDR, trimmed, for the /fixtures calendar
 * and the player strip (see lib/fixture-outlook-live.ts).
 *
 * Freshness, stated as a worst case: FPL is read with cache: 'no-store' (no
 * Next data cache, so no stale copy handed to the first visitor after expiry),
 * and this response is cached only by the CDN for 30 minutes with NO
 * stale-while-revalidate, so a copy is never older than 30 minutes. The browser
 * always revalidates (max-age=0) and an open tab asks again every 15 minutes.
 * Worst case from FPL changing a number to an open board: 30 + 15 = 45 minutes,
 * plus however long FPL takes to publish the change itself.
 *
 * Only fixtures/ is read: team ids and short codes come from the bundle, and
 * the client checks the ids line up before using any of it.
 */
import { NextResponse } from 'next/server';

export const dynamic = 'force-dynamic';

const FPL_FIXTURES = 'https://fantasy.premierleague.com/api/fixtures/';

interface FplFixture {
  event: number | null;
  team_h: number;
  team_a: number;
  team_h_difficulty: number | null;
  team_a_difficulty: number | null;
  started: boolean | null;
}

export async function GET() {
  try {
    const response = await fetch(FPL_FIXTURES, { cache: 'no-store' });
    if (!response.ok) return NextResponse.json({ fixtures: null }, { status: 502 });
    const fetchedAt = new Date().toISOString();
    const raw = (await response.json()) as FplFixture[];
    if (!Array.isArray(raw) || raw.length === 0) return NextResponse.json({ fixtures: null }, { status: 502 });
    const fixtures = raw.map((f) => ({
      event: f.event ?? null,
      team_h: f.team_h,
      team_a: f.team_a,
      team_h_difficulty: f.team_h_difficulty ?? null,
      team_a_difficulty: f.team_a_difficulty ?? null,
      started: Boolean(f.started),
    }));
    return NextResponse.json(
      { fetched_at: fetchedAt, fixtures },
      { headers: { 'Cache-Control': 'public, max-age=0, s-maxage=1800' } },
    );
  } catch {
    return NextResponse.json({ fixtures: null }, { status: 502 });
  }
}
