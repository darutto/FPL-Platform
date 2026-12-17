/**
 * Tests for the /fixtures provenance stamp. Every band is FPL's FDR; the stamp
 * states season, gameweeks played and build date, and warns only when the
 * bundle is behind the league or does not declare `bands_equal_fdr`.
 */
import {
  fixtureOutlookProvenance,
  formatGeneratedAt,
} from '@/lib/fixture-outlook-provenance';
import type { FixtureOutlookGeneration } from '@/lib/types';

function generation(overrides: Partial<FixtureOutlookGeneration> = {}): FixtureOutlookGeneration {
  return {
    generated_at: '2026-09-08T22:14:03Z',
    season: '2026-2027',
    season_label: '2026-27',
    source: 'fpl_fdr',
    gameweeks_played: 12,
    bands_equal_fdr: true,
    fdr_mismatches: 0,
    teams: 20,
    source_horizon: 38,
    covers_gameweeks: [1, 38],
    gameweek_columns: 38,
    ...overrides,
  };
}

describe('formatGeneratedAt', () => {
  test('renders the UTC date in Spanish', () => {
    expect(formatGeneratedAt('2026-09-08T22:14:03Z')).toBe('8 sep 2026');
    expect(formatGeneratedAt('2026-01-31T00:00:00Z')).toBe('31 ene 2026');
  });

  test('returns null rather than "Invalid Date" for missing or junk input', () => {
    expect(formatGeneratedAt(null)).toBeNull();
    expect(formatGeneratedAt('')).toBeNull();
    expect(formatGeneratedAt('not a date')).toBeNull();
  });
});

describe('fixtureOutlookProvenance', () => {
  test('healthy bundle: states the season and how much of it, no warning', () => {
    const p = fixtureOutlookProvenance(generation(), 12);
    expect(p.status).toBe('current');
    expect(p.warning).toBeNull();
    expect(p.label).toContain('2026-27');
    expect(p.label).toContain('12 jornadas jugadas');
    expect(p.label).toContain('8 sep 2026');
  });

  test('a bundle that does not declare bands equal to FDR is flagged, not presented as FPL difficulty', () => {
    const p = fixtureOutlookProvenance(generation({ bands_equal_fdr: false, fdr_mismatches: 4 }), 12);
    expect(p.status).toBe('not_fdr');
    expect(p.warning).toContain('FPL');
  });

  test('no text claims a form model, a weekly model or an adjustment by results', () => {
    for (const locale of ['es', 'en'] as const) {
      for (const g of [generation(), generation({ gameweeks_played: 3 }), generation({ gameweeks_played: 0 })]) {
        const p = fixtureOutlookProvenance(g, g.gameweeks_played + 4, locale);
        expect(`${p.label} ${p.warning ?? ''}`).not.toMatch(/forma|modelo|ajust|calculad|portería|form\b|model|adjust|calculated|clean sheet|attack|ataque/i);
      }
    }
  });

  test('staleness is measured against the LIVE league, not against the bundle', () => {
    const behind = fixtureOutlookProvenance(generation({ gameweeks_played: 6 }), 11);
    expect(behind.status).toBe('stale_gameweeks');
    expect(behind.warning).toContain('jornada 11');
    expect(behind.warning).toContain('6');

    // Same bundle, live lookup unavailable: we must not invent staleness.
    expect(fixtureOutlookProvenance(generation({ gameweeks_played: 6 }), null).status)
      .toBe('current');
  });

  test('a bundle with no generation block admits it rather than staying silent', () => {
    const p = fixtureOutlookProvenance(null, 5);
    expect(p.status).toBe('unknown');
    expect(p.warning).toBeTruthy();
  });
});
