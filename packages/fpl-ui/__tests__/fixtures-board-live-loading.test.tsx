/**
 * @jest-environment jsdom
 *
 * While the first live read is pending the board never paints bundle bands and then recolours them;
 * and "Presentar" is never a dead button: the overlay opens at once (fullscreen has to be asked for
 * inside the click) with its rows hidden by the same rule, and the live bands appear when the answer lands.
 */
jest.mock('@/lib/presentation-access', () => ({ usePresentationAccess: () => true }));
// Pinned: this suite must not depend on whichever bundle the weekly PR shipped last (bundle-pinning-guard).
jest.mock('@/lib/data/fixture-outlook-2026-27.json', () => jest.requireActual('./fixtures/fixture-outlook-2026-27.pinned.json'));

import { act, fireEvent, render, screen, waitFor } from '@testing-library/react';
import '@testing-library/jest-dom';

import { FixturesBoard } from '@/components/intents/FixturesBoard';
import { buildRealSeasonOutlook, REAL_SEASON_GENERATION } from '@/lib/fixture-outlook-real';
import { resetLiveScheduleCache } from '@/lib/use-live-schedule';

jest.setTimeout(60_000);

type Bt = { team_id: number; team_short: string; series: Array<{ gameweek: number; fixtures: Array<{ opponent_short: string; is_home: boolean }> }> };

/** FPL's list in the shape the route returns, built from the committed bundle's own pairings, every unplayed FDR set to 5. */
function liveBody() {
  const played = REAL_SEASON_GENERATION!.gameweeks_played;
  const teams = buildRealSeasonOutlook('attack').teams as unknown as Bt[];
  const id = new Map(teams.map((t) => [t.team_short, t.team_id]));
  const fixtures = teams.flatMap((t) =>
    t.series.flatMap((g) =>
      g.fixtures.filter((f) => f.is_home).map((f) => ({
        event: g.gameweek, team_h: t.team_id, team_a: id.get(f.opponent_short)!,
        team_h_difficulty: 5, team_a_difficulty: 5, started: g.gameweek <= played,
      })),
    ),
  );
  return { fetched_at: '2026-12-15T14:05:00Z', fixtures };
}

const ranges = () => Array.from(document.querySelectorAll('[title]'))
  .map((el) => el.getAttribute('title') ?? '').filter((t) => /(FDR|dificultad) \d/.test(t));

test('click while loading: the overlay opens, shows no bundle band, and the live bands appear when the answer arrives', async () => {
  resetLiveScheduleCache();
  let answer!: (v: unknown) => void;
  const live = new Promise((resolve) => { answer = resolve; });
  const status = { next_gw: REAL_SEASON_GENERATION!.gameweeks_played + 1, finished_gw: REAL_SEASON_GENERATION!.gameweeks_played };
  global.fetch = jest.fn((url: RequestInfo | URL) => {
    const u = String(url);
    if (u.includes('fpl-fixtures-fdr')) return live.then(() => ({ ok: true, json: async () => liveBody() }));
    if (u.includes('fpl-fixture-status')) return Promise.resolve({ ok: true, json: async () => status });
    return Promise.resolve({ ok: false, json: async () => ({}) });
  }) as unknown as typeof fetch;

  render(<FixturesBoard onAsk={jest.fn()} />);

  // Pending: rows hidden, and the click still works.
  const board = screen.getByTestId('fixture-board-rows');
  expect(board).toHaveAttribute('data-loading', 'true');
  expect(board).toHaveStyle({ visibility: 'hidden' });
  act(() => { fireEvent.click(screen.getByRole('button', { name: 'Presentar' })); });
  const overlay = screen.getByLabelText(/modo presentación/i);
  expect(overlay).toHaveAttribute('aria-hidden', 'false');
  const presentationRows = screen.getByTestId('fixture-presentation-rows');
  expect(presentationRows).toHaveAttribute('data-loading', 'true');
  expect(presentationRows).toHaveStyle({ visibility: 'hidden' });

  // The answer lands: everything is shown, and unplayed attack cells carry FPL's number (5), not the bundle's.
  await act(async () => { answer(null); await Promise.resolve(); });
  await waitFor(() => expect(screen.getByTestId('fixture-board-rows')).not.toHaveAttribute('data-loading'));
  expect(screen.getByTestId('fixture-board-rows')).toHaveAttribute('data-source', 'live');
  expect(screen.getByTestId('fixture-presentation-rows')).not.toHaveAttribute('data-loading');
  const titles = ranges();
  // The window starts at the next gameweek, so every drawn cell is unplayed: every one carries FPL's 5.
  expect(titles.length).toBeGreaterThan(0);
  expect(titles.filter((t) => !/(FDR|dificultad) 5\b/.test(t))).toEqual([]);
});
