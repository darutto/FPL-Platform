/**
 * FPL's live schedule applied over the bundle (lib/fixture-outlook-live.ts).
 * Synthetic league only (20 teams, a real double round robin so the identity
 * check sees realistic numbers), no network, no store values.
 */
import type { FixtureAxis, FixtureOutlookGW, FixtureOutlookMeta, TeamOutlook } from '@/lib/types';
import {
  applyLiveSchedule,
  parseLiveSchedule,
  resolveOutlook,
  type LiveFixture,
  type LiveSchedule,
  type OutlookByAxis,
} from '@/lib/fixture-outlook-live';
import { avgBand, buildVerdict, classOf, detectRuns } from '@/lib/fixture-outlook-engine';
import { bandFor } from '@/lib/player-fixture-strip';

const N = 20;
const SHORTS = Array.from({ length: N }, (_, i) => `T${String(i + 1).padStart(2, '0')}`);
const ID = (short: string) => SHORTS.indexOf(short) + 1;

type Match = { gw: number; h: string; a: string };

/** Circle-method double round robin: 38 gameweeks, 10 matches each. */
function buildMatches(): Match[] {
  const out: Match[] = [];
  const rest = SHORTS.slice(1);
  for (let r = 0; r < N - 1; r++) {
    const rot = rest.map((_, i) => rest[(i + r) % (N - 1)]);
    const line = [SHORTS[0], ...rot];
    for (let i = 0; i < N / 2; i++) {
      const [x, y] = [line[i], line[N - 1 - i]];
      const [h, a] = (i + r) % 2 === 1 ? [y, x] : [x, y];
      out.push({ gw: r + 1, h, a });
      out.push({ gw: r + 1 + (N - 1), h: a, a: h });
    }
  }
  return out;
}
const MATCHES = buildMatches();

const attackFdr = (h: string, a: string, forHome: boolean) => 1 + ((ID(h) * 2 + ID(a) + (forHome ? 0 : 1)) % 5);
const defenceBand = (h: string, a: string, forHome: boolean) => 1 + ((ID(h) + ID(a) * 3 + (forHome ? 1 : 0)) % 5);

function bundleMeta(axis: FixtureAxis, matches: Match[]): FixtureOutlookMeta {
  const band = axis === 'attack' ? attackFdr : defenceBand;
  const teams = SHORTS.map((short) => {
    const series: FixtureOutlookGW[] = Array.from({ length: 38 }, (_, i) => {
      const gw = i + 1;
      const mine = matches.filter((m) => m.gw === gw && (m.h === short || m.a === short));
      if (mine.length === 0) return { gameweek: gw, band: null, klass: 'blank', is_dgw: false, is_bgw: true, fixtures: [] };
      const fixtures = mine.map((m) => {
        const isHome = m.h === short;
        return { opponent_short: isHome ? m.a : m.h, is_home: isHome, band: band(m.h, m.a, isHome) };
      });
      const b = Math.round(fixtures.reduce((s, f) => s + f.band, 0) / fixtures.length);
      return { gameweek: gw, band: b, klass: classOf(b), is_dgw: mine.length > 1, is_bgw: false, fixtures };
    });
    const runs = detectRuns(series);
    return {
      team_id: ID(short), team_short: short, team_name: short, axis, avg_band: avgBand(series),
      verdict: buildVerdict(runs, series), series, runs,
    } as TeamOutlook & { team_id: number };
  });
  return { status: 'ok', axis, horizon: 38, current_gameweek: null, teams } as unknown as FixtureOutlookMeta;
}
const bundle = (matches: Match[] = MATCHES): OutlookByAxis => ({
  attack: bundleMeta('attack', matches),
  defence: bundleMeta('defence', matches),
});

const STARTED_UP_TO = 10;
type Opts = {
  matches?: Match[];
  fdr?: (m: Match) => [number, number];
  event?: (m: Match) => number | null;
  started?: (m: Match) => boolean;
  ids?: (id: number) => number;
};
function schedule(o: Opts = {}): LiveSchedule {
  const ids = o.ids ?? ((i) => i);
  const fixtures: LiveFixture[] = (o.matches ?? MATCHES).map((m) => {
    const [hd, ad] = o.fdr?.(m) ?? [attackFdr(m.h, m.a, true), attackFdr(m.h, m.a, false)];
    return {
      event: o.event ? o.event(m) : m.gw,
      team_h: ids(ID(m.h)), team_a: ids(ID(m.a)),
      team_h_difficulty: hd, team_a_difficulty: ad,
      started: o.started ? o.started(m) : m.gw <= STARTED_UP_TO,
    };
  });
  return { fetched_at: '2026-12-15T14:05:00Z', fixtures };
}

const team = (o: OutlookByAxis, axis: FixtureAxis, short: string) => o[axis].teams.find((t) => t.team_short === short)!;
const cell = (o: OutlookByAxis, axis: FixtureAxis, short: string, gw: number) =>
  team(o, axis, short).series.find((g) => g.gameweek === gw)!;
const find = (gw: number, pred: (m: Match) => boolean = () => true) => MATCHES.find((m) => m.gw === gw && pred(m))!;
const same = (m: Match, x: Match) => m.gw === x.gw && m.h === x.h && m.a === x.a;

describe('the synthetic league is a real double round robin', () => {
  test('38 gameweeks, 10 matches each, every team plays every other home and away', () => {
    expect(MATCHES).toHaveLength(380);
    for (let gw = 1; gw <= 38; gw++) expect(MATCHES.filter((m) => m.gw === gw)).toHaveLength(10);
    expect(new Set(MATCHES.map((m) => `${m.h}|${m.a}`)).size).toBe(380);
  });
});

describe('an FDR change', () => {
  const m = find(20);
  const was = attackFdr(m.h, m.a, true);
  const now = was === 5 ? 1 : 5;
  const live = schedule({ fdr: (x) => (same(x, m) ? [now, 3] : [attackFdr(x.h, x.a, true), attackFdr(x.h, x.a, false)]) });

  test('attack follows the live FDR for unstarted fixtures; class, runs, average and verdict are recomputed from it', () => {
    const merged = applyLiveSchedule(bundle(), live)!;
    expect(cell(merged, 'attack', m.h, 20).band).toBe(now);
    expect(cell(merged, 'attack', m.h, 20).klass).toBe(classOf(now));
    expect(cell(merged, 'attack', m.a, 20).band).toBe(3);
    const t = team(merged, 'attack', m.h);
    const ahead = t.series.filter((g) => g.gameweek >= STARTED_UP_TO + 1);
    expect(t.avg_band).toBe(avgBand(ahead));
    expect(t.runs).toEqual(detectRuns(ahead));
    expect(t.verdict).toBe(buildVerdict(detectRuns(ahead), ahead));
  });

  test('defence is FPL\'s FDR too: the same band as attack, not the bundle\'s defence band', () => {
    const merged = applyLiveSchedule(bundle(), live)!;
    expect(cell(merged, 'defence', m.h, 20).band).toBe(now);
    expect(cell(merged, 'defence', m.a, 20).band).toBe(3);
    // The stale bundle defence bands differ from FDR in many cells, and none of them is drawn.
    const stale = MATCHES.filter((x) => defenceBand(x.h, x.a, true) !== attackFdr(x.h, x.a, true));
    expect(stale.length).toBeGreaterThan(100);
    for (const x of stale.filter((y) => !same(y, m))) {
      expect(cell(merged, 'defence', x.h, x.gw).band).toBe(attackFdr(x.h, x.a, true));
    }
  });

  test('a fixture that has started shows FPL\'s FDR as well, on both axes', () => {
    const early = find(2);
    const merged = applyLiveSchedule(bundle(), schedule({ fdr: () => [5, 5] }))!;
    for (const axis of ['attack', 'defence'] as const) {
      expect(cell(merged, axis, early.h, 2).band).toBe(5);
      expect(cell(merged, axis, early.a, 2).band).toBe(5);
    }
  });

  test('every cell of both axes equals FPL\'s FDR for that side of the match, whole season', () => {
    const fdrOf = (x: Match, home: boolean) => attackFdr(x.h, x.a, home);
    const merged = applyLiveSchedule(bundle(), schedule())!;
    let checked = 0;
    for (const axis of ['attack', 'defence'] as const) {
      for (const x of MATCHES) {
        const hs = cell(merged, axis, x.h, x.gw).fixtures.find((f) => f.opponent_short === x.a && f.is_home)!;
        const as = cell(merged, axis, x.a, x.gw).fixtures.find((f) => f.opponent_short === x.h && !f.is_home)!;
        expect(hs.band).toBe(fdrOf(x, true));
        expect(as.band).toBe(fdrOf(x, false));
        checked += 2;
      }
    }
    expect(checked).toBe(380 * 2 * 2);
  });
});

describe('fallback', () => {
  test('no schedule, a malformed answer or a bad FDR keeps the bundle and says so', () => {
    const b = bundle();
    const fallback = resolveOutlook('attack', b, null);
    expect(fallback).toMatchObject({ source: 'bundle', fetchedAt: null });
    // Same series and runs; only the verdict is re-worded (one difficulty, no axis).
    expect(fallback.meta.teams.map((t) => [t.series, t.runs])).toEqual(b.attack.teams.map((t) => [t.series, t.runs]));
    for (const t of fallback.meta.teams) expect(t.verdict).not.toMatch(/ofensiv|portería/);
    expect(parseLiveSchedule({ fixtures: null })).toBeNull();
    expect(parseLiveSchedule({ fetched_at: 'nope', fixtures: [{}] })).toBeNull();
    const bad = schedule({ fdr: () => [0, 9] });
    expect(applyLiveSchedule(b, bad)).toBeNull();
    expect(resolveOutlook('attack', b, bad).source).toBe('bundle');
  });
  test('an answer that applies reports live and its fetch time', () => {
    const r = resolveOutlook('attack', bundle(), schedule());
    expect(r).toMatchObject({ source: 'live', fetchedAt: '2026-12-15T14:05:00Z' });
  });
  test('a bundle without team ids cannot be matched', () => {
    const b = bundle();
    delete (b.attack.teams[0] as unknown as { team_id?: number }).team_id;
    expect(applyLiveSchedule(b, schedule())).toBeNull();
  });
});

describe('identity: ids that are not the bundle\'s are refused, real rescheduling is not', () => {
  test('two swapped ids are rejected (80.5 % overall passes a naive bar; the two teams at 0 % do not)', () => {
    const swap = (i: number) => (i === 3 ? 7 : i === 7 ? 3 : i);
    expect(applyLiveSchedule(bundle(), schedule({ ids: swap }))).toBeNull();
  });
  test('a full relabelling of the 20 ids is rejected', () => {
    const rotate = (i: number) => (i % N) + 1;
    expect(applyLiveSchedule(bundle(), schedule({ ids: rotate }))).toBeNull();
    const reverse = (i: number) => N + 1 - i;
    expect(applyLiveSchedule(bundle(), schedule({ ids: reverse }))).toBeNull();
  });
  test('an id the bundle does not know is rejected', () => {
    const live = schedule();
    live.fixtures[5] = { ...live.fixtures[5], team_h: 99 };
    expect(applyLiveSchedule(bundle(), live)).toBeNull();
  });
  test('a realistic batch of moved matches (15 of 380, 4 %) is accepted and drawn where FPL says', () => {
    const moved = MATCHES.filter((m) => m.gw >= 20 && m.gw <= 38).filter((_, i) => i % 12 === 0).slice(0, 15);
    expect(moved).toHaveLength(15);
    const live = schedule({ event: (x) => (moved.some((y) => same(x, y)) ? Math.min(38, x.gw + 1) : x.gw) });
    const merged = applyLiveSchedule(bundle(), live);
    expect(merged).not.toBeNull();
    const m = moved[0];
    expect(cell(merged!, 'attack', m.h, Math.min(38, m.gw + 1)).fixtures.some((f) => f.opponent_short === m.a)).toBe(true);
  });
});

describe('a moved fixture', () => {
  const m = find(25);
  const to = 22;
  const live = () => schedule({ event: (x) => (same(x, m) ? to : x.gw) });

  test('the new gameweek is double, the vacated one blank for those two teams, and every team keeps the same gameweeks', () => {
    const merged = applyLiveSchedule(bundle(), live())!;
    expect(cell(merged, 'attack', m.h, to).is_dgw).toBe(true);
    expect(cell(merged, 'attack', m.h, to).fixtures).toHaveLength(2);
    expect(cell(merged, 'attack', m.h, 25)).toMatchObject({ band: null, klass: 'blank', is_bgw: true, fixtures: [] });
    expect(new Set(SHORTS.map((s) => team(merged, 'attack', s).series.map((g) => g.gameweek).join())).size).toBe(1);
  });

  test('both axes show the same opponents after the move, and the moved fixture has the live FDR on both', () => {
    const merged = applyLiveSchedule(bundle(), live())!;
    for (const short of SHORTS) {
      const opp = (axis: FixtureAxis) =>
        team(merged, axis, short).series.map((g) => g.fixtures.map((f) => `${f.opponent_short}${f.is_home ? 'H' : 'A'}`).join('+'));
      expect(opp('attack')).toEqual(opp('defence'));
    }
    const c = cell(merged, 'defence', m.h, to).fixtures.find((f) => f.opponent_short === m.a)!;
    expect(c.band).toBe(attackFdr(m.h, m.a, true));
  });

  test('a double gameweek is the rounded mean, ties to even (2 and 3 -> 2)', () => {
    const l = live();
    const other = MATCHES.find((x) => x.gw === to && (x.h === m.h || x.a === m.h))!;
    l.fixtures = l.fixtures.map((f) => {
      if (f.event !== to) return f;
      if (f.team_h === ID(m.h) && f.team_a === ID(m.a)) return { ...f, team_h_difficulty: 2 };
      if (f.team_h === ID(other.h) && f.team_a === ID(other.a)) {
        return other.h === m.h ? { ...f, team_h_difficulty: 3 } : { ...f, team_a_difficulty: 3 };
      }
      return f;
    });
    expect(cell(applyLiveSchedule(bundle(), l)!, 'attack', m.h, to).band).toBe(2);
  });
});

describe('a postponed fixture (event null)', () => {
  test('is skipped even when the bundle has no such pairing: both teams blank, both axes, and live stays on', () => {
    const m = find(30);
    const without = MATCHES.filter((x) => !same(x, m)); // the bundle was generated while this match had no gameweek
    const live = schedule({ event: (x) => (same(x, m) ? null : x.gw) });
    live.fixtures = live.fixtures.map((f) => (f.event === null ? { ...f, team_h_difficulty: null, team_a_difficulty: null } : f));
    const merged = applyLiveSchedule(bundle(without), live)!;
    expect(merged).not.toBeNull();
    for (const axis of ['attack', 'defence'] as const) {
      expect(cell(merged, axis, m.h, 30)).toMatchObject({ band: null, is_bgw: true });
      expect(cell(merged, axis, m.a, 30)).toMatchObject({ band: null, is_bgw: true });
    }
  });
});

describe('a pairing the bundle does not have', () => {
  test('a match that had no gameweek at export and is scheduled now is drawn with FPL\'s FDR on both axes, that cell only', () => {
    const m = find(32);
    const without = MATCHES.filter((x) => !same(x, m));
    const merged = applyLiveSchedule(bundle(without), schedule({ fdr: (x) => (same(x, m) ? [2, 4] : [attackFdr(x.h, x.a, true), attackFdr(x.h, x.a, false)]) }))!;
    expect(merged).not.toBeNull();
    for (const axis of ['attack', 'defence'] as const) {
      expect(cell(merged, axis, m.h, 32).band).toBe(2);
      expect(cell(merged, axis, m.a, 32).band).toBe(4);
    }
    // every other cell on the defence axis is FPL's FDR as well
    const other = find(33);
    expect(cell(merged, 'defence', other.h, 33).band).toBe(attackFdr(other.h, other.a, true));
  });
  test('a rescheduled pairing the bundle lacks (moved to a gameweek where those teams had no match) is drawn live', () => {
    const m = find(35);
    const without = MATCHES.filter((x) => !same(x, m));
    const merged = applyLiveSchedule(bundle(without), schedule({ event: (x) => (same(x, m) ? 34 : x.gw) }))!;
    expect(merged).not.toBeNull();
    expect(cell(merged, 'attack', m.h, 34).fixtures.some((f) => f.opponent_short === m.a)).toBe(true);
  });
  test('without FPL\'s FDR for such a pairing there is no band to draw, so the bundle is kept', () => {
    const m = find(32);
    const without = MATCHES.filter((x) => !same(x, m));
    expect(applyLiveSchedule(bundle(without), schedule({ fdr: (x) => (same(x, m) ? [0, 0] : [3, 3]) }))).toBeNull();
  });
});

describe('a partly played gameweek', () => {
  test('one cell per team: the started and the unstarted fixture both at the live FDR', () => {
    const gw = STARTED_UP_TO + 1;
    const [first, second] = MATCHES.filter((x) => x.gw === gw);
    const live = schedule({ started: (x) => x.gw <= STARTED_UP_TO || same(x, first), fdr: () => [5, 5] });
    const merged = applyLiveSchedule(bundle(), live)!;
    expect(cell(merged, 'attack', first.h, gw).band).toBe(5);
    expect(cell(merged, 'defence', first.h, gw).band).toBe(5);
    expect(cell(merged, 'attack', second.h, gw).band).toBe(5);
  });
});

describe('the board and the player strip read the same numbers', () => {
  test('for every unstarted fixture the strip band, the board cell and FPL\'s FDR are equal', () => {
    const fdr = (m: Match): [number, number] => [1 + ((m.gw + ID(m.h)) % 5), 1 + ((m.gw + ID(m.a) + 2) % 5)];
    const live = schedule({ fdr });
    const board = resolveOutlook('attack', bundle(), live).meta;
    for (const m of MATCHES.filter((x) => x.gw > STARTED_UP_TO)) {
      const [hd, ad] = fdr(m);
      const home = board.teams.find((t) => t.team_short === m.h)!;
      const away = board.teams.find((t) => t.team_short === m.a)!;
      expect(bandFor({ gameweek: m.gw, opponent_short: m.a, is_home: true, difficulty: hd } as never, home.series)).toBe(hd);
      expect(bandFor({ gameweek: m.gw, opponent_short: m.h, is_home: false, difficulty: ad } as never, away.series)).toBe(ad);
    }
  });
});
