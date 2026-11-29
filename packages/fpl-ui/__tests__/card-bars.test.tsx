/**
 * @jest-environment jsdom
 *
 * The bar blocks, and the player form card drawn from the body the backend serializes.
 */
import fs from 'node:fs';
import path from 'node:path';

import React from 'react';
import { render, screen, within } from '@testing-library/react';
import '@testing-library/jest-dom';

import GenericCard from '../components/intents/GenericCard';
import MatchBars from '../components/blocks/MatchBars';
import { barPercent, barScale } from '../components/blocks/tones';
import type { GenericCardMeta } from '../lib/types';

const FORM: Record<'es' | 'en', GenericCardMeta> = JSON.parse(
  fs.readFileSync(
    path.resolve(__dirname, '../../fpl-grounded-assistant/tests/fixtures/player_form_card.json'),
    'utf8',
  ),
);

const heights = (list: HTMLElement) =>
  within(list).getAllByRole('listitem').map((li) => parseFloat(li.querySelector<HTMLElement>('[style]')!.style.height));

test.each(['es', 'en'] as const)('player form (%s): one bar per match in the order sent, above the same table', (lang) => {
  const data = FORM[lang];
  render(<GenericCard data={data} />);
  const list = screen.getByRole('list', { name: data.match_bars!.label });
  const { points } = data.match_bars!;
  expect(within(list).getAllByRole('listitem').map((li) => li.textContent)).toEqual(
    points.map((p) => p.value_text + p.label),
  );
  const top = Math.max(...points.map((p) => p.size));
  heights(list).forEach((height, i) => expect(height).toBeCloseTo(Math.max(0, (100 * points[i].size) / top), 3));
  const table = screen.getByRole('table');
  expect(list.compareDocumentPosition(table) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
});

test('a generic card without a series draws no bars', () => {
  render(<GenericCard data={{ ...FORM.es, match_bars: undefined }} />);
  expect(screen.queryByRole('list')).toBeNull();
});

test('a missing, negative or unscaled size draws no bar, and the text is still said', () => {
  render(<MatchBars label="Series" tone="gray" scaleMax={4}
    points={[{ label: 'A', text: '—', size: null }, { label: 'B', text: '-1', size: -1 }, { label: 'C', text: '4', size: 4 }]} />);
  const list = screen.getByRole('list', { name: 'Series' });
  expect(heights(list)).toEqual([0, 0, 100]);
  expect(list).toHaveTextContent('-1');
  expect(barPercent(3, barScale([]))).toBe(0);
});
