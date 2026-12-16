import { localReadTime, withLiveSource, fixtureOutlookProvenance } from '@/lib/fixture-outlook-provenance';

const gen = { season: '2026-2027', season_label: '2026-27', generated_at: '2026-12-14T07:13:23Z', gameweeks_played: 15, axes_separated: true } as never;
const base = fixtureOutlookProvenance(gen, 15, 'es');

describe('the live caption', () => {
  test('names both axes as the board does, one short line, with the reader\'s local time today', () => {
    const now = new Date(2026, 11, 15, 18, 0);
    const read = new Date(2026, 11, 15, 14, 5).toISOString(); // local 14:05 on the reader's day
    const es = withLiveSource(base, 'live', read, '2026-12-14T07:13:23Z', 'es', now).label;
    expect(es).toContain('Ataque: FDR de FPL, 14:05');
    expect(es).toContain('Portería a cero: modelo del');
    expect(es).not.toContain('Defensa');
    expect(es).not.toContain('UTC');
  });
  test('a read from another day shows the date too', () => {
    const now = new Date(2026, 11, 16, 9, 0);
    const read = new Date(2026, 11, 15, 14, 5).toISOString();
    expect(localReadTime(read, now, 'en')).toMatch(/15 Dec 14:05/);
  });
  test('the bundle fallback says so in one short line', () => {
    expect(withLiveSource(base, 'bundle', null, null, 'es').label).toContain('Calendario guardado, sin lectura de FPL.');
    expect(withLiveSource(base, 'bundle', null, null, 'en').label).toContain('Stored calendar, no live FPL read.');
  });
});
