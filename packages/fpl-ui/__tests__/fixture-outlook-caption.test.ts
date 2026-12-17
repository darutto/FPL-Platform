import { localReadTime, withLiveSource, fixtureOutlookProvenance } from '@/lib/fixture-outlook-provenance';

const gen = { season: '2026-2027', season_label: '2026-27', generated_at: '2026-12-14T07:13:23Z', gameweeks_played: 15, bands_equal_fdr: true } as never;
const base = fixtureOutlookProvenance(gen, 15, 'es');

describe('the live caption', () => {
  test('says FPL difficulty and the reader\'s local time, one short line, no axis and no model', () => {
    const now = new Date(2026, 11, 15, 18, 0);
    const read = new Date(2026, 11, 15, 14, 5).toISOString(); // local 14:05 on the reader's day
    const es = withLiveSource(base, 'live', read, 'es', now).label;
    expect(es).toContain('Dificultad de FPL, 14:05');
    expect(es).not.toMatch(/modelo|Ataque|Portería|forma|Defensa|UTC/i);
    const en = withLiveSource(fixtureOutlookProvenance(gen, 15, 'en'), 'live', read, 'en', now).label;
    expect(en).toContain('FPL difficulty, 14:05');
    expect(en).not.toMatch(/model|Attack|Clean sheet|form/i);
  });
  test('a read from another day shows the date too', () => {
    const now = new Date(2026, 11, 16, 9, 0);
    const read = new Date(2026, 11, 15, 14, 5).toISOString();
    expect(localReadTime(read, now, 'en')).toMatch(/15 Dec 14:05/);
  });
  test('the bundle fallback says so in one short line', () => {
    expect(withLiveSource(base, 'bundle', null, 'es').label).toContain('Calendario guardado, sin lectura de FPL.');
    expect(withLiveSource(base, 'bundle', null, 'en').label).toContain('Stored calendar, no live FPL read.');
  });
});

describe('a live board says nothing about the stored file it is not showing', () => {
  const now = new Date(2026, 11, 15, 18, 0);
  const read = new Date(2026, 11, 15, 14, 5).toISOString();
  const stale = fixtureOutlookProvenance(gen, 19, 'es');
  const notFdr = fixtureOutlookProvenance({ ...(gen as object), bands_equal_fdr: false } as never, 15, 'es');

  test.each([['stale bundle', stale], ['bundle that does not declare FDR', notFdr]])('live: %s warns about nothing', (_n, p) => {
    expect(p.warning).not.toBeNull();
    const live = withLiveSource(p, 'live', read, 'es', now);
    expect(live.warning).toBeNull();
    expect(live.status).toBe('current');
  });

  test('live: the label is the season and the live read, nothing about the stored file', () => {
    expect(withLiveSource(stale, 'live', read, 'es', now).label).toBe('Temporada 2026-27 · Dificultad de FPL, 14:05.');
    const en = withLiveSource(fixtureOutlookProvenance(gen, 19, 'en'), 'live', read, 'en', now);
    expect(en.label).toBe('Season 2026-27 · FPL difficulty, 14:05.');
  });

  test('bundle: warning and label are the stored file\'s, as before', () => {
    const fallback = withLiveSource(stale, 'bundle', null, 'es');
    expect(fallback.status).toBe('stale_gameweeks');
    expect(fallback.warning).toBe(stale.warning);
    expect(fallback.label).toBe(`${stale.label} Calendario guardado, sin lectura de FPL.`);
  });
});
