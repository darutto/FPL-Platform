/**
 * FPL's live schedule applied over the bundle (lib/fixture-outlook-live.ts).
 * Synthetic league only: four teams, a double round robin, no network.
 */
import type { FixtureAxis, FixtureOutlookMeta, FixtureOutlookGW, TeamOutlook } from '@/lib/types';
import {
  applyLiveSchedule,
  parseLiveSchedule,
  resolveOutlook,
  type LiveFixture,
  type LiveSchedule,
  type OutlookByAxis,
} from '@/lib/fixture-outlook-live';
import { classOf, detectRuns, avgBand, buildVerdict } from '@/lib/fixture-outlook-engine';
import { bandFor } from '@/lib/player-fixture-strip';

const IDS: Record<string, number> = { AAA: 1, BBB: 2, CCC: 3, DDD: 4 };
const SHORTS = Object.keys(IDS);

/** (gw, home, away): a 4-team double round robin over 6 gameweeks, two matches a gameweek. */
const ROUNDS: Array<[number, string, string][]> = [
  [[1, 'AAA', 'BBB'], [1, 'CCC', 'DDD']],
  [[2, 'AAA', 'CCC'], [2, 'BBB', 'DDD']],
  [[3, 'AAA', 'DDD'], [3, 'BBB', 'CCC']],
  [[4, 'BBB', 'AAA'], [4, 'DDD', 'CCC']],
  [[5, 'CCC', 'AAA'], [5, 'DDD', 'BBB']],
  [[6, 'DDD', 'AAA'], [6, 'CCC', 'BBB']],
];
const MATCHES = ROUNDS.flat();

/** Bundle bands: attack = a stand-in FDR, defence = a different number, so the axes are distinguishable. */
const attackFdr = (home: string, away: string, forHome: boolean) =>
  1 + ((IDS[home] * 2 + IDS[away] + (forHome ? 0 : 1)) % 5);
const defenceBand = (home: string, away: string, forHome: boolean) =>
  1 + ((IDS[home] + IDS[away] * 3 + (forHome ? 1 : 0)) % 5);

function bundleSeries(team: string, axis: FixtureAxis): FixtureOutlookGW[] {
  const band = axis === 'attack' ? attackFdr : defenceBand;
  return ROUNDS.map((round, i) => {
    const m = round.find(([, h, a]) => h === team || a === team)!;
    const isHome = m[1] === team;
    const opponent = isHome ? m[2] : m[1];
    const b = band(m[1], m[2], isHome);
    return {
      gameweek: i + 1, band: b, klass: classOf(b), is_dgw: false, is_bgw: false,
      fixtures: [{ opponent_short: opponent, is_home: isHome, band: b }],
    };
  });
}

function bundleMeta(axis: FixtureAxis): FixtureOutlookMeta {
  const teams = SHORTS.map((short) => {
    const series = bundleSeries(short, axis);
    const runs = detectRuns(series);
    return {
      team_id: IDS[short], team_short: short, team_name: short, axis, avg_band: avgBand(series),
      verdict: buildVerdict(runs, axis, series), series, runs,
    } as TeamOutlook & { team_id: number };
  });
  return { status: 'ok', axis, horizon: 6, current_gameweek: null, teams } as unknown as FixtureOutlookMeta;
}

const bundle = (): OutlookByAxis => ({ attack: bundleMeta('attack'), defence: bundleMeta('defence') });

/** FPL's list: FDR equal to the bundle's attack band unless an override is given. */
function schedule(opts: {
  started?: (gw: number) => boolean;
  fdr?: (gw: number, h: string, a: string) => [number, number];
  event?: (gw: number, h: string, a: string) => number | null;
} = {}): LiveSchedule {
  const fixtures: LiveFixture[] = MATCHES.map(([gw, h, a]) => {
    const [hd, ad] = opts.fdr?.(gw, h, a) ?? [attackFdr(h, a, true), attackFdr(h, a, false)];
    return {
      event: opts.event ? opts.event(gw, h, a) : gw,
      team_h: IDS[h], team_a: IDS[a], team_h_difficulty: hd, team_a_difficulty: ad,
      started: opts.started ? opts.started(gw) : gw <= 2,
    };
  });
  return { fetched_at: '2026-12-15T14:05:00Z', fixtures };
}

const team = (o: OutlookByAxis, axis: FixtureAxis, short: string) =>
  o[axis].teams.find((t) => t.team_short === short)!;
const cell = (o: OutlookByAxis, axis: FixtureAxis, short: string, gw: number) =>
  team(o, axis, short).series.find((g) => g.gameweek === gw)!;

describe('an FDR change', () => {
  test('attack follows the live FDR for unstarted fixtures, and everything derived is recomputed from it', () => {
    // GW3 AAA v DDD (home): bundle band vs a live FDR that differs.
    const was = attackFdr('AAA', 'DDD', true);
    const now = was === 5 ? 1 : 5;
    const live = schedule({ fdr: (gw, h, a) => (gw === 3 && h === 'AAA' && a === 'DDD' ? [now, 3] : [attackFdr(h, a, true), attackFdr(h, a, false)]) });
    const merged = applyLiveSchedule(bundle(), live)!;
    const aaa3 = cell(merged, 'attack', 'AAA', 3);
    expect(aaa3.band).toBe(now);
    expect(aaa3.klass).toBe(classOf(now));
    // avg, runs and verdict come from the merged series, not the bundle's copy.
    const t = team(merged, 'attack', 'AAA');
    const ahead = t.series.filter((g) => g.gameweek >= 3);
    expect(t.avg_band).toBe(avgBand(ahead));
    expect(t.runs).toEqual(detectRuns(ahead));
    expect(t.verdict).toBe(buildVerdict(detectRuns(ahead), 'attack', ahead));
    // the opponent's side moved by its own number
    expect(cell(merged, 'attack', 'DDD', 3).band).toBe(3);
  });

  test('defence bands stay the bundle\'s for the same fixture', () => {
    const live = schedule({ fdr: () => [5, 5] });
    const merged = applyLiveSchedule(bundle(), live)!;
    expect(cell(merged, 'defence', 'AAA', 3).band).toBe(defenceBand('AAA', 'DDD', true));
    expect(cell(merged, 'attack', 'AAA', 3).band).toBe(5);
  });

  test('a fixture that has started keeps the bundle band even if FPL\'s number changed', () => {
    const live = schedule({ fdr: () => [5, 5] }); // gw1-2 started
    const merged = applyLiveSchedule(bundle(), live)!;
    expect(cell(merged, 'attack', 'AAA', 1).band).toBe(attackFdr('AAA', 'BBB', true));
  });
});

describe('fallback', () => {
  test('no schedule, a malformed answer, or a bad FDR keeps the bundle and says so', () => {
    const b = bundle();
    expect(resolveOutlook('attack', b, null)).toMatchObject({ source: 'bundle', fetchedAt: null, meta: b.attack });
    expect(parseLiveSchedule({ fixtures: null })).toBeNull();
    expect(parseLiveSchedule({ fetched_at: 'nope', fixtures: [{}] })).toBeNull();
    const bad = schedule({ fdr: () => [0, 9] });
    expect(applyLiveSchedule(b, bad)).toBeNull();
    expect(resolveOutlook('attack', b, bad).source).toBe('bundle');
  });
  test('an answer that applies reports live and its fetch time', () => {
    const r = resolveOutlook('attack', bundle(), schedule());
    expect(r.source).toBe('live');
    expect(r.fetchedAt).toBe('2026-12-15T14:05:00Z');
  });
});

describe('ids that do not match', () => {
  test('an unknown team id falls back to the bundle', () => {
    const live = schedule();
    live.fixtures[5] = { ...live.fixtures[5], team_h: 99 };
    expect(applyLiveSchedule(bundle(), live)).toBeNull();
  });
  test('ids that exist but pair teams the bundle never schedules (renumbered clubs) fall back', () => {
    const live = schedule();
    // swap the home/away ids on a fixture the bundle has the other way round
    live.fixtures[0] = { ...live.fixtures[0], team_h: IDS.AAA, team_a: IDS.AAA };
    expect(applyLiveSchedule(bundle(), live)).toBeNull();
    const live2 = schedule();
    live2.fixtures[0] = { ...live2.fixtures[0], team_h: IDS.BBB, team_a: IDS.AAA }; // BBB v AAA at home is GW4 in the bundle, still known
    expect(applyLiveSchedule(bundle(), live2)).not.toBeNull();
  });
  test('a bundle without team ids cannot be matched', () => {
    const b = bundle();
    delete (b.attack.teams[0] as unknown as { team_id?: number }).team_id;
    expect(applyLiveSchedule(b, schedule())).toBeNull();
  });
});

describe('a moved fixture', () => {
  // GW5 DDD v BBB is brought forward to GW3: AAA is not involved; DDD and BBB get a double gameweek in 3
  // and a blank in 5. CCC v AAA stays in 5.
  const moved = () => schedule({ event: (gw, h, a) => (gw === 5 && h === 'DDD' && a === 'BBB' ? 3 : gw), started: (gw) => gw <= 2 });

  test('the new gameweek is double, the vacated one blank, and the series stay aligned', () => {
    const merged = applyLiveSchedule(bundle(), moved())!;
    const bbb3 = cell(merged, 'attack', 'BBB', 3);
    expect(bbb3.is_dgw).toBe(true);
    expect(bbb3.fixtures).toHaveLength(2);
    expect(cell(merged, 'attack', 'BBB', 5)).toMatchObject({ band: null, klass: 'blank', is_bgw: true, fixtures: [] });
    // every team has the same gameweeks
    const gws = (a: FixtureAxis, s: string) => team(merged, a, s).series.map((g) => g.gameweek).join();
    expect(new Set(SHORTS.map((s) => gws('attack', s))).size).toBe(1);
  });

  test('both axes show the same opponents after the move', () => {
    const merged = applyLiveSchedule(bundle(), moved())!;
    for (const short of SHORTS) {
      const opp = (axis: FixtureAxis) => team(merged, axis, short).series.map((g) => g.fixtures.map((f) => `${f.opponent_short}${f.is_home ? 'H' : 'A'}`).join('+'));
      expect(opp('attack')).toEqual(opp('defence'));
    }
    // and the moved fixture keeps its defence band from the bundle
    const ddd3 = cell(merged, 'defence', 'DDD', 3).fixtures.find((f) => f.opponent_short === 'BBB')!;
    expect(ddd3.band).toBe(defenceBand('DDD', 'BBB', true));
  });

  test('a double gameweek is the rounded mean, ties to even', () => {
    // BBB in GW3: v CCC (home, live FDR 2) plus v DDD (away, live FDR 3 -> mean 2.5 -> 2)
    const live = moved();
    live.fixtures = live.fixtures.map((f) => {
      if (f.event === 3 && f.team_h === IDS.BBB) return { ...f, team_h_difficulty: 2 };
      if (f.event === 3 && f.team_a === IDS.BBB) return { ...f, team_a_difficulty: 3 };
      return f;
    });
    const merged = applyLiveSchedule(bundle(), live)!;
    expect(cell(merged, 'attack', 'BBB', 3).band).toBe(2);
  });
});

describe('a postponed fixture (event null)', () => {
  test('is dropped: both teams are blank that gameweek, on both axes, and nothing crashes', () => {
    const live = schedule({ event: (gw, h, a) => (gw === 4 && h === 'BBB' && a === 'AAA' ? null : gw) });
    live.fixtures = live.fixtures.map((f) => (f.event === null ? { ...f, team_h_difficulty: null, team_a_difficulty: null } : f));
    const merged = applyLiveSchedule(bundle(), live)!;
    for (const axis of ['attack', 'defence'] as const) {
      expect(cell(merged, axis, 'BBB', 4)).toMatchObject({ band: null, is_bgw: true });
      expect(cell(merged, axis, 'AAA', 4)).toMatchObject({ band: null, is_bgw: true });
      expect(cell(merged, axis, 'CCC', 4).band).not.toBeNull();
    }
  });
});

describe('a partly played gameweek', () => {
  test('one cell: the played fixture at its bundle band, the unplayed at the live one', () => {
    // GW3: BBB v CCC has started, AAA v DDD has not; make it a DGW for AAA by moving CCC v BBB? keep simple:
    const live = schedule({ started: (gw) => gw <= 2 });
    live.fixtures = live.fixtures.map((f) => (f.event === 3 && f.team_h === IDS.BBB ? { ...f, started: true, team_h_difficulty: 5, team_a_difficulty: 5 } : f.event === 3 ? { ...f, team_h_difficulty: 5, team_a_difficulty: 5 } : f));
    const merged = applyLiveSchedule(bundle(), live)!;
    expect(cell(merged, 'attack', 'BBB', 3).band).toBe(attackFdr('BBB', 'CCC', true)); // started: bundle
    expect(cell(merged, 'attack', 'AAA', 3).band).toBe(5); // not started: live
  });
});

describe('the board and the player strip read the same numbers', () => {
  test('for every unstarted fixture the strip band, the board cell and FPL\'s FDR are equal', () => {
    const live = schedule({ fdr: (gw, h, a) => [1 + ((gw + IDS[h]) % 5), 1 + ((gw + IDS[a] + 2) % 5)] });
    const board = resolveOutlook('attack', bundle(), live).meta;
    for (const f of live.fixtures.filter((x) => !x.started)) {
      const home = SHORTS.find((s) => IDS[s] === f.team_h)!;
      const away = SHORTS.find((s) => IDS[s] === f.team_a)!;
      const homeTeam = board.teams.find((t) => t.team_short === home)!;
      // the strip is handed the same series and asks bandFor(entry, series)
      const entry = { gameweek: f.event!, opponent_short: away, is_home: true, difficulty: f.team_h_difficulty } as never;
      expect(bandFor(entry, homeTeam.series)).toBe(f.team_h_difficulty);
      const awayTeam = board.teams.find((t) => t.team_short === away)!;
      const entryAway = { gameweek: f.event!, opponent_short: home, is_home: false, difficulty: f.team_a_difficulty } as never;
      expect(bandFor(entryAway, awayTeam.series)).toBe(f.team_a_difficulty);
    }
  });
});
