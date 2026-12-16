/**
 * fixture-outlook-live — put FPL's CURRENT schedule and FDR on top of the
 * shipped bundle, for both axes, and recompute everything derived from it.
 *
 * Why: the bundle is a static JSON regenerated weekly. FPL revises its FDR and
 * moves fixtures in between (on 2026-12-15 the Monday bundle matched FPL's FDR
 * on 356 of 460 future team-fixtures). Merging a bundle PR can never be fast
 * enough, so the browser reads FPL's fixtures (via /api/fpl-fixtures-fdr) and
 * rebuilds what changes.
 *
 * What is live and what is not:
 *  - SCHEDULE (which opponent, which gameweek, double / blank gameweeks) is live
 *    on BOTH axes, so switching axis never shows different opponents.
 *  - ATTACK band of an unstarted fixture = FPL's own FDR for that side.
 *  - DEFENCE band of an unstarted fixture stays the bundle's (it needs the
 *    form model, which only the weekly export can run), looked up by
 *    team + opponent + venue and placed on the live schedule.
 *  - A fixture that has STARTED keeps the bundle's band on both axes: what was
 *    shown for played matches does not change retroactively. A gameweek that
 *    is partly played is drawn as one cell: its played fixtures at their bundle
 *    bands and its unplayed ones at live bands, combined like any double
 *    gameweek (rounded mean).
 *  - class, runs, average and verdict are recomputed from the merged series
 *    with the shared engine (fixture-outlook-engine.ts). Runs, average and
 *    verdict look at the unplayed part of the season only (from the first
 *    gameweek in which any fixture has not started); the bundle's own verdict
 *    also counted already-played gameweeks.
 *
 * Anything that does not line up returns null and the caller keeps the bundle:
 * team ids that are not the bundle's (see the identity check below), or a
 * missing or out-of-range FDR where a band is needed.
 *
 * Identity check. Every team plays every other home and away, so ANY relabelling
 * of the ids still yields pairs the bundle knows; "is this pair in the bundle"
 * can never fail. What can fail is WHEN they are played. For the pairs both
 * sides know, the share that sits in the same gameweek as in the bundle:
 *   - two swapped ids: 80.5 % overall (measured on the real 20-team schedule,
 *     identical for every one of the 190 swaps), but the two swapped teams sit
 *     at 0 % each;
 *   - a random relabelling of all 20: 2.6 % on average, 8 % at the very most;
 *   - real rescheduling: a few matches, so 90 %+ overall, and no team has most
 *     of its fixtures moved.
 * So the overall bar is MIN_SAME_GAMEWEEK = 90 % and no team may fall below
 * MIN_TEAM_SAME_GAMEWEEK = 50 %.
 *
 * Fixtures with no gameweek (`event` null, postponed) are skipped before any
 * check. A scheduled pair the bundle does not have (the export has no null-event
 * handling: int(NaN) raises, so a match without a gameweek at export time either
 * failed that run or was dropped upstream) is drawn with FPL's FDR on BOTH axes
 * for that cell only, the same fallback the export uses when the overlay has no
 * band.
 */
import type {
  FixtureAxis,
  FixtureOutlookCell,
  FixtureOutlookGW,
  FixtureOutlookMeta,
  TeamOutlook,
} from './types';
import { avgBand, buildVerdict, classOf, detectRuns, gameweekBand } from './fixture-outlook-engine';

/** One FPL fixture, trimmed by the route. `event` null = postponed / not yet scheduled. */
export interface LiveFixture {
  event: number | null;
  team_h: number;
  team_a: number;
  team_h_difficulty: number | null;
  team_a_difficulty: number | null;
  started: boolean;
}

export interface LiveSchedule {
  /** ISO time the route read FPL (not when the browser got the answer). */
  fetched_at: string;
  fixtures: LiveFixture[];
}

export type OutlookByAxis = Record<FixtureAxis, FixtureOutlookMeta>;
export type OutlookSource = 'live' | 'bundle';

type BundleTeam = TeamOutlook & { team_id?: number };

const AXES: FixtureAxis[] = ['attack', 'defence'];

export const MIN_SAME_GAMEWEEK = 0.9;
export const MIN_TEAM_SAME_GAMEWEEK = 0.5;
const pairKey = (team: string, opponent: string, isHome: boolean) =>
  `${team}|${opponent}|${isHome ? 'H' : 'A'}`;
const validFdr = (v: unknown): v is number =>
  typeof v === 'number' && Number.isInteger(v) && v >= 1 && v <= 5;

/** Parse the route's JSON; null when it is not the shape we asked for. */
export function parseLiveSchedule(raw: unknown): LiveSchedule | null {
  if (!raw || typeof raw !== 'object') return null;
  const { fetched_at, fixtures } = raw as { fetched_at?: unknown; fixtures?: unknown };
  if (typeof fetched_at !== 'string' || Number.isNaN(Date.parse(fetched_at))) return null;
  if (!Array.isArray(fixtures) || fixtures.length === 0) return null;
  return { fetched_at, fixtures: fixtures as LiveFixture[] };
}

/**
 * The bundle with FPL's live schedule applied, or null when the two do not
 * line up (the caller then shows the bundle as it is).
 */
export function applyLiveSchedule(bundle: OutlookByAxis, schedule: LiveSchedule): OutlookByAxis | null {
  const attackTeams = bundle.attack.teams as BundleTeam[];
  const idToShort = new Map<number, string>();
  for (const team of attackTeams) {
    if (typeof team.team_id !== 'number') return null;
    idToShort.set(team.team_id, team.team_short);
  }
  if (idToShort.size !== attackTeams.length) return null;

  // Bundle bands per axis, by team + opponent + venue (one such fixture a season).
  const bundleBand = {} as Record<FixtureAxis, Map<string, number>>;
  for (const axis of AXES) {
    const map = new Map<string, number>();
    for (const team of bundle[axis].teams) {
      for (const gw of team.series) {
        for (const cell of gw.fixtures) map.set(pairKey(team.team_short, cell.opponent_short, cell.is_home), cell.band);
      }
    }
    bundleBand[axis] = map;
  }

  // Where the bundle plays each pairing (home|away -> gameweek), for the identity check.
  const bundleGameweek = new Map<string, number>();
  for (const team of bundle.attack.teams) {
    for (const gw of team.series) {
      for (const c of gw.fixtures) if (c.is_home) bundleGameweek.set(`${team.team_short}|${c.opponent_short}`, gw.gameweek);
    }
  }
  const known = new Map<string, number>();
  const same = new Map<string, number>();
  let knownTotal = 0;
  let sameTotal = 0;

  type Placed = { gameweek: number; opponent: string; isHome: boolean; started: boolean; fdr: number | null };
  const byTeam = new Map<string, Placed[]>();
  for (const short of idToShort.values()) byTeam.set(short, []);
  const activeGameweeks = new Set<number>();
  let firstOpen = Infinity;

  for (const f of schedule.fixtures) {
    const home = idToShort.get(f.team_h);
    const away = idToShort.get(f.team_a);
    // Ids must be the bundle's ids, and the pairing one the bundle knows.
    if (!home || !away || home === away) return null;
    if (f.event === null) continue; // postponed: no gameweek to draw it in, nothing to check
    if (!Number.isInteger(f.event) || f.event < 1) return null;
    const inBundle = bundleBand.attack.has(pairKey(home, away, true)) && bundleBand.attack.has(pairKey(away, home, false));
    // FDR is needed wherever the band comes from FPL: unstarted fixtures, and any pair the bundle lacks.
    if ((!f.started || !inBundle) && (!validFdr(f.team_h_difficulty) || !validFdr(f.team_a_difficulty))) return null;
    const inBundleGw = bundleGameweek.get(`${home}|${away}`);
    if (inBundleGw !== undefined) {
      for (const t of [home, away]) known.set(t, (known.get(t) ?? 0) + 1);
      knownTotal += 1;
      if (inBundleGw === f.event) {
        for (const t of [home, away]) same.set(t, (same.get(t) ?? 0) + 1);
        sameTotal += 1;
      }
    }
    activeGameweeks.add(f.event);
    if (!f.started) firstOpen = Math.min(firstOpen, f.event);
    byTeam.get(home)!.push({ gameweek: f.event, opponent: away, isHome: true, started: f.started, fdr: f.team_h_difficulty });
    byTeam.get(away)!.push({ gameweek: f.event, opponent: home, isHome: false, started: f.started, fdr: f.team_a_difficulty });
  }
  const gameweeks = [...activeGameweeks].sort((a, b) => a - b);
  if (gameweeks.length === 0) return null;

  // Identity: the same pairings must sit (mostly) in the same gameweeks, team by team.
  if (knownTotal === 0 || sameTotal / knownTotal < MIN_SAME_GAMEWEEK) return null;
  for (const short of idToShort.values()) {
    const k = known.get(short) ?? 0;
    if (k === 0 || (same.get(short) ?? 0) / k < MIN_TEAM_SAME_GAMEWEEK) return null;
  }

  const out = {} as OutlookByAxis;
  for (const axis of AXES) {
    const teams = (bundle[axis].teams as BundleTeam[]).map((team): TeamOutlook => {
      const placed = byTeam.get(team.team_short) ?? [];
      const series: FixtureOutlookGW[] = gameweeks.map((gameweek) => {
        const here = placed.filter((p) => p.gameweek === gameweek);
        if (here.length === 0) {
          return { gameweek, band: null, klass: 'blank', is_dgw: false, is_bgw: true, fixtures: [] };
        }
        const fixtures: FixtureOutlookCell[] = here.map((p) => {
          const fromBundle = bundleBand[axis].get(pairKey(team.team_short, p.opponent, p.isHome));
          // FPL's FDR for an unstarted attack cell, and for a pairing the bundle lacks on either axis.
          const band = fromBundle === undefined || (!p.started && axis === 'attack') ? (p.fdr as number) : fromBundle;
          return { opponent_short: p.opponent, is_home: p.isHome, band };
        });
        const band = gameweekBand(fixtures.map((c) => c.band));
        return { gameweek, band, klass: classOf(band), is_dgw: here.length >= 2, is_bgw: false, fixtures };
      });
      const ahead = series.filter((g) => g.gameweek >= firstOpen);
      const looked = ahead.length > 0 ? ahead : series;
      const runs = detectRuns(looked);
      return { ...team, series, runs, avg_band: avgBand(looked), verdict: buildVerdict(runs, axis, looked) };
    });
    out[axis] = { ...bundle[axis], teams };
  }
  return out;
}

export interface ResolvedOutlook {
  meta: FixtureOutlookMeta;
  /** 'live' only when FPL's schedule was applied; the notice must say which. */
  source: OutlookSource;
  fetchedAt: string | null;
}

/**
 * The one entry point both consumers (the board and the player strip) use, so
 * they cannot disagree: the merged outlook when FPL's schedule is present and
 * lines up, the bundle otherwise.
 */
export function resolveOutlook(
  axis: FixtureAxis,
  bundle: OutlookByAxis,
  schedule: LiveSchedule | null,
): ResolvedOutlook {
  const merged = schedule ? applyLiveSchedule(bundle, schedule) : null;
  if (merged && schedule) return { meta: merged[axis], source: 'live', fetchedAt: schedule.fetched_at };
  return { meta: bundle[axis], source: 'bundle', fetchedAt: null };
}
