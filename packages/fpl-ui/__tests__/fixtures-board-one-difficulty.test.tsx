/**
 * @jest-environment jsdom
 *
 * The /fixtures board has ONE difficulty (FPL's), so no attack/defence switch, and its data
 * stamp says where the bands came from.
 */
// The owner-only "Presentar" switch reads the Clerk session; these tests render the board without one.
jest.mock('@/lib/presentation-access', () => ({
  usePresentationAccess: () => (globalThis as { __owner?: boolean }).__owner !== false,
}));

import { act, fireEvent, render, screen, waitFor } from '@testing-library/react';
import '@testing-library/jest-dom';

import { FixturesBoard } from '@/components/intents/FixturesBoard';
import { REAL_SEASON_GENERATION } from '@/lib/fixture-outlook-real';

// Rendering the full board is 20 teams x up to 10 cells in jsdom, so these are
// slower than the 5s default. Raising the budget changes nothing about what is
// checked.
jest.setTimeout(30_000);

/**
 * fireEvent, not userEvent, and deliberately.
 *
 * userEvent simulates a full pointer sequence (hover, down, up, focus) against
 * every element under the cursor. Over a 200-cell grid that took ~120s for this
 * file and starved unrelated suites of CPU until they timed out -- a test file
 * that breaks its neighbours is a broken test file. These assertions are about
 * a click flipping state and the board re-rendering different data, which
 * fireEvent exercises exactly.
 */
const click = (el: HTMLElement) => act(() => { fireEvent.click(el); });

function mockFixtureStatus(payload: {
  next_gw: number | null;
  finished_gw: number | null;
}) {
  global.fetch = jest.fn().mockResolvedValue({
    ok: true,
    json: async () => payload,
  }) as unknown as typeof fetch;
}

/** The gameweek the board should settle on once the live lookup lands. */
const expectedStart = (REAL_SEASON_GENERATION?.gameweeks_played ?? 0) + 1;

/**
 * Wait for the live-gameweek fetch to land before measuring anything.
 *
 * Without this the screen is read while the board is still
 * showing its offline fallback window, and the async setState then shifts it
 * underneath the test. Waiting on the window pill also asserts the board honours the live
 * `next_gw` rather than the bundle's first gameweek.
 */
async function settled() {
  await waitFor(() =>
    expect(screen.getByText(/^J\d+–J\d+$/).textContent).toMatch(
      new RegExp(`^J${expectedStart}–`),
    ),
  );
}

describe('the board has one difficulty', () => {
  beforeEach(() => {
    // Pin the live yardstick to the bundle so the staleness branch stays out
    // of the way; these tests are about the rows, not the stamp.
    mockFixtureStatus({
      next_gw: expectedStart,
      finished_gw: REAL_SEASON_GENERATION?.gameweeks_played ?? 0,
    });
    window.sessionStorage.clear();
  });

  afterEach(() => jest.restoreAllMocks());

  test('one board: no attack/defence switch, and no axis word on screen', async () => {
    render(<FixturesBoard onAsk={() => {}} />);
    await settled();
    expect(screen.getByTestId('fixture-board-rows').textContent).not.toBe('');
    for (const name of ['Ataque', 'Portería a cero']) {
      expect(screen.queryByRole('button', { name })).not.toBeInTheDocument();
    }
    expect(document.body.textContent).not.toMatch(/Ataque|Portería a cero|ofensivo/);
  });
});

describe('the provenance stamp', () => {
  afterEach(() => jest.restoreAllMocks());

  test('names the season and how much of it stands behind the difficulty', () => {
    mockFixtureStatus({ next_gw: null, finished_gw: null });
    render(<FixturesBoard onAsk={() => {}} />);

    const stamp = screen.getByTestId('fixture-provenance');
    const gen = REAL_SEASON_GENERATION;
    expect(gen).not.toBeNull();
    expect(stamp).toHaveTextContent(gen!.season_label);
    if (gen!.gameweeks_played > 0) {
      expect(stamp).toHaveTextContent(String(gen!.gameweeks_played));
    }
  });

  test('feeds the LIVE gameweek count into the stamp, not the bundle\'s own', async () => {
    // The comparison that makes the stamp more than a restatement of itself:
    // the number comes from the live FPL bootstrap, not from the file. This
    // test owns the WIRING; which caveat wins is the provenance module's own
    // unit test.
    mockFixtureStatus({ next_gw: 38, finished_gw: 37 });
    render(<FixturesBoard onAsk={() => {}} />);

    await waitFor(() => {
      expect(screen.getByTestId('fixture-provenance-warning')).toBeInTheDocument();
    });
    const stamp = screen.getByTestId('fixture-provenance');
    expect(stamp).not.toHaveAttribute('data-status', 'current');

    expect(stamp).toHaveAttribute('data-status', 'stale_gameweeks');
    // 37 appears nowhere in the bundle -- it can only have come from the
    // mocked live lookup.
    expect(screen.getByTestId('fixture-provenance-warning')).toHaveTextContent('37');
  });

  test('a failed live lookup degrades quietly instead of crying stale', async () => {
    global.fetch = jest.fn().mockRejectedValue(new Error('offline')) as unknown as typeof fetch;
    render(<FixturesBoard onAsk={() => {}} />);

    // Not knowing how far the league has got is not evidence of staleness.
    expect(screen.getByTestId('fixture-provenance')).not.toHaveAttribute(
      'data-status',
      'stale_gameweeks',
    );
  });
});

describe('the FDR caption follows the window', () => {
  afterEach(() => jest.restoreAllMocks());

  test('it tracks the visible gameweeks rather than a hardcoded J1', async () => {
    mockFixtureStatus({ next_gw: 1, finished_gw: 0 });
    render(<FixturesBoard onAsk={() => {}} />);

    const caption = () => screen.getByText(/FDR promedio/).textContent ?? '';
    const before = caption();

    click(screen.getByRole('button', { name: 'Jornada siguiente' }));

    expect(caption()).not.toBe(before);
    // The navigation pill was always right; the caption must now agree with it.
    const pill = screen.getByText(/^J\d+–J\d+$/).textContent ?? '';
    expect(caption()).toContain(pill);
  });
});
