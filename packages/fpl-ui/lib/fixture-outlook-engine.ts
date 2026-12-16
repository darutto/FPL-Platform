/**
 * fixture-outlook-engine — the pure series → class / runs / average / verdict
 * rules of fixture_outlook.py (the Python engine that builds the bundle), in
 * one place the browser can run.
 *
 * Why it exists: the bundle is regenerated weekly, but FPL revises its FDR and
 * moves fixtures between regenerations. fixture-outlook-live.ts rebuilds the
 * series from FPL's live schedule and must derive everything from it with the
 * SAME rules, or a fresh band would sit next to an old average. Parity with the
 * Python functions is pinned in __tests__/fixture-outlook-engine.test.ts.
 *
 * Python → here: _classify → classOf, detect_runs → detectRuns,
 * round() → pyRound (half to even: round(2.5) = 2, round(3.5) = 4),
 * _avg_band → avgBand, build_verdict → buildVerdict.
 */
import type { FixtureAxis, FixtureOutlookGW, FixtureOutlookRun, OutlookClass } from './types';
import { translate, type DictKey } from './i18n/dictionary';

/** fixture_outlook.py: _MIN_RUN_LEN / _STRONG_RUN_LEN / _N_BANDS. */
export const MIN_RUN_LEN = 3;
export const STRONG_RUN_LEN = 5;
export const N_BANDS = 5;

/** Python's round(x, digits): ties go to the even neighbour (Math.round sends them up). */
export function pyRound(x: number, digits = 0): number {
  const scale = 10 ** digits;
  const scaled = x * scale;
  const floor = Math.floor(scaled);
  const diff = scaled - floor;
  let rounded: number;
  if (diff === 0.5) rounded = floor % 2 === 0 ? floor : floor + 1;
  else rounded = Math.round(scaled);
  return rounded / scale;
}

/** good (≤2) / bad (≥4) / neutral (3) / blank (null). */
export function classOf(band: number | null): OutlookClass {
  if (band === null) return 'blank';
  if (band <= 2) return 'good';
  if (band >= 4) return 'bad';
  return 'neutral';
}

/** A gameweek's band: the rounded mean of its fixtures' bands (a double gameweek collapses to one). */
export function gameweekBand(bands: number[]): number {
  const mean = bands.reduce((a, b) => a + b, 0) / bands.length;
  return Math.max(1, Math.min(pyRound(mean), N_BANDS));
}

/** Mean band over non-blank gameweeks, to two decimals; null when all blank. */
export function avgBand(series: FixtureOutlookGW[]): number | null {
  const bands = series.flatMap((g) => (g.band === null ? [] : [g.band]));
  if (bands.length === 0) return null;
  return pyRound(bands.reduce((a, b) => a + b, 0) / bands.length, 2);
}

/** Good/bad runs of at least MIN_RUN_LEN consecutive gameweeks; neutral and blank break them. */
export function detectRuns(series: FixtureOutlookGW[]): FixtureOutlookRun[] {
  const runs: FixtureOutlookRun[] = [];
  let startIdx: number | null = null;
  let runClass: OutlookClass | null = null;

  const flush = (endIdx: number) => {
    if (startIdx === null || runClass === null) return;
    const length = endIdx - startIdx + 1;
    if (length >= MIN_RUN_LEN) {
      runs.push({
        type: runClass as 'good' | 'bad',
        start_gw: series[startIdx].gameweek,
        end_gw: series[endIdx].gameweek,
        length,
        intensity: length >= STRONG_RUN_LEN ? 'strong' : 'mild',
      });
    }
  };

  series.forEach((gw, i) => {
    const k = gw.klass;
    if (k === 'good' || k === 'bad') {
      if (k === runClass) return;
      flush(i - 1);
      startIdx = i;
      runClass = k;
    } else {
      flush(i - 1);
      startIdx = null;
      runClass = null;
    }
  });
  flush(series.length - 1);
  return runs;
}

/**
 * The one-line verdict, in Spanish like the bundle's (fixtureVerdict() in
 * fixture-outlook-format.ts shows it in the reader's language). Built from the
 * same fx.verdict.* templates that function recognises, so the two cannot drift.
 */
export function buildVerdict(
  runs: FixtureOutlookRun[],
  axis: FixtureAxis,
  series: FixtureOutlookGW[],
): string {
  if (series.length === 0) return translate('es', 'fx.verdict.none');
  if (runs.length === 0) return translate('es', 'fx.verdict.noRuns');
  const primary = runs.reduce((a, b) => (b.start_gw < a.start_gw ? b : a));
  const span = `J${primary.start_gw}–J${primary.end_gw}`;
  const side = primary.type === 'good' ? 'Good' : 'Bad';
  const strong = primary.intensity === 'strong' ? 'Strong' : '';
  const key = `fx.verdict.${axis === 'attack' ? 'attack' : 'defence'}${side}${strong}` as DictKey;
  return translate('es', key, { n: primary.length, span });
}
