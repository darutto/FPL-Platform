/**
 * lib/fixture-outlook-engine.ts against fixture_outlook.py. The expected values
 * below were produced by running the Python functions (detect_runs,
 * build_verdict, _avg_band, round) on the same synthetic series.
 */
import type { FixtureOutlookGW } from '@/lib/types';
import {
  avgBand,
  buildVerdict,
  classOf,
  detectRuns,
  gameweekBand,
  pyRound,
} from '@/lib/fixture-outlook-engine';
import { fixtureVerdict } from '@/lib/fixture-outlook-format';

const series = (bands: Array<number | null>): FixtureOutlookGW[] =>
  bands.map((band, i) => ({
    gameweek: i + 1,
    band,
    klass: classOf(band),
    is_dgw: false,
    is_bgw: band === null,
    fixtures: [],
  }));

describe('pyRound: Python half-to-even, not Math.round', () => {
  test('the two .5 cases the double-gameweek mean hits', () => {
    expect(pyRound(2.5)).toBe(2); // Python round(2.5) == 2; Math.round gives 3
    expect(pyRound(3.5)).toBe(4); // Python round(3.5) == 4
    expect(pyRound(1.5)).toBe(2);
    expect(pyRound(4.5)).toBe(4);
  });
  test('two decimals, including an exact tie (17/8 = 2.125 -> 2.12 like Python)', () => {
    expect(pyRound(17 / 8, 2)).toBe(2.12);
    expect(pyRound(2.6875, 2)).toBe(2.69);
  });
});

describe('gameweekBand', () => {
  test('a double gameweek is the rounded mean, ties to even, clamped to 1-5', () => {
    expect(gameweekBand([2, 3])).toBe(2);
    expect(gameweekBand([3, 4])).toBe(4);
    expect(gameweekBand([5, 5])).toBe(5);
    expect(gameweekBand([3])).toBe(3);
  });
});

describe('detectRuns / avgBand parity with the Python engine', () => {
  const s = series([2, 2, 1, 3, 4, 5, 4, 4, null, 2, 2, 2, 2, 2]);
  test('runs', () => {
    expect(detectRuns(s)).toEqual([
      { type: 'good', start_gw: 1, end_gw: 3, length: 3, intensity: 'mild' },
      { type: 'bad', start_gw: 5, end_gw: 8, length: 4, intensity: 'mild' },
      { type: 'good', start_gw: 10, end_gw: 14, length: 5, intensity: 'strong' },
    ]);
  });
  test('average skips blanks and rounds to two decimals', () => {
    expect(avgBand(s)).toBe(2.69);
    expect(avgBand(series([2, 3, 3, 3, 2, 2, 2, 2]))).toBe(2.38); // 19/8 = 2.375, an exact tie: Python gives 2.38
    expect(avgBand(series([null, null]))).toBeNull();
  });
});

describe('buildVerdict uses the fx.verdict.* templates', () => {
  const s = series([2, 2, 1, 3, 4, 5, 4, 4, null, 2, 2, 2, 2, 2]);
  const runs = detectRuns(s);
  test('earliest run wins, per axis (Spanish, as the bundle writes it)', () => {
    expect(buildVerdict(runs, 'attack', s)).toBe('Buen tramo ofensivo: 3 jornadas de calendario asequible (J1–J3).');
    expect(buildVerdict(runs, 'defence', s)).toBe('Buen tramo para portería a cero: calendario favorable (J1–J3).');
  });
  test('the English reader gets the same sentence through fixtureVerdict', () => {
    expect(fixtureVerdict(buildVerdict(runs, 'attack', s), 'en')).toBe(
      'Good attacking stretch: 3 gameweeks of favourable fixtures (GW1–GW3).',
    );
  });
  test('no runs / no series', () => {
    expect(buildVerdict([], 'attack', series([3]))).toBe('Calendario sin rachas claras en el horizonte.');
    expect(buildVerdict([], 'attack', [])).toBe('Sin fixtures en el horizonte.');
  });
  test('strong and bad variants', () => {
    const bad = series([4, 4, 4, 4, 4]);
    expect(buildVerdict(detectRuns(bad), 'attack', bad)).toBe('Tramo ofensivo muy exigente: 5 jornadas duras (J1–J5).');
  });
});
