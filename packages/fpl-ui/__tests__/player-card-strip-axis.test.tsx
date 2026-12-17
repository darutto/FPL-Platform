/**
 * @jest-environment jsdom
 *
 * The calendar has one difficulty (FPL's), so the card hands the fixture strip no axis choice,
 * whatever `strip_axis` or position the snapshot carries. Synthetic data.
 */
import { render } from '@testing-library/react';

import PlayerCard from '../components/intents/PlayerCard';
import { playerSnapshotOkResponse } from './fixtures/sample-responses';

const received: Array<Record<string, unknown>> = [];
jest.mock('../components/intents/PlayerFixtureStrip', () => ({
  PlayerFixtureStrip: (props: Record<string, unknown>) => {
    received.push(props);
    return null;
  },
}));

test('the strip gets fixtures and team only', () => {
  const base = playerSnapshotOkResponse.player_snapshot!;
  render(<PlayerCard data={{ ...base, position: 'DEF', strip_axis: 'defence' }} />);
  expect(Object.keys(received.at(-1)!).sort()).toEqual(['fixtures', 'teamShort']);
});
