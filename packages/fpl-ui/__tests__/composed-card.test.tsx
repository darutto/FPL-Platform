/**
 * @jest-environment jsdom
 *
 * ComposedCard, drawn from compose()'s own output on a synthetic league (fixtures written and checked by
 * fpl-grounded-assistant/tests/test_composer_ui_fixtures.py). Pills and labelled chips are added by hand in
 * the shape the server will send them.
 */
import { fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import '@testing-library/jest-dom';

import ComposedCard, { ComposedFlipSet } from '../components/intents/ComposedCard';
import type { ComposedCardData } from '../lib/composed-card';
import fixtures from './fixtures/composed/cards.json';

const cards = fixtures as unknown as Record<string, ComposedCardData>;
const copy = (name: string): ComposedCardData => JSON.parse(JSON.stringify(cards[name]));

let fetchMock: jest.Mock;
beforeEach(() => {
  fetchMock = jest.fn();
  (global as unknown as { fetch: unknown }).fetch = fetchMock;
});
const answers = (card: ComposedCardData) =>
  fetchMock.mockResolvedValue({ ok: true, status: 200, json: async () => ({ card }) });
const sent = () => JSON.parse(fetchMock.mock.calls[0][1].body);

describe('every template and fallback level', () => {
  test.each(Object.keys(cards))('%s is drawn and never empty', (name) => {
    render(<ComposedCard initial={copy(name)} />);
    const card = screen.getByTestId('composed-card');
    expect(card.textContent?.trim()).not.toBe('');
    expect(screen.queryByTestId('composed-fallback')).not.toBeInTheDocument();
  });

  test('the fixtures cover levels 1 to 5', () => {
    expect(new Set(Object.values(cards).map((c) => c.fallback_level))).toEqual(new Set([1, 2, 3, 4, 5]));
  });

  test.each(['empty', 'unsupported', 'unresolved'])('%s says why and offers a chip', (name) => {
    render(<ComposedCard initial={copy(name)} />);
    const reason = copy(name).blocks.at(-1)!.fallback_text;
    expect(screen.getByText(reason)).toBeInTheDocument();
    expect(screen.getAllByTestId('composed-chip').length).toBeGreaterThan(0);
  });

  test('numbers are written as the server wrote them', () => {
    const data = copy('map');
    const stats = data.blocks.find((b) => b.id === 'StatGrid')!.props.stats as { value: { display: string } }[];
    stats[2].value.display = '9.90';
    render(<ComposedCard initial={data} />);
    expect(screen.getByText('9.90')).toBeInTheDocument();
  });
});

describe('blocks', () => {
  test('an unknown block shows its fallback_text', () => {
    const data = copy('map');
    data.blocks.push({ id: 'HeroStat', props: { anything: 'x' }, fallback_text: 'Synthetic hero line' });
    data.blocks.push({ id: 'BlockFromTheFuture', props: {}, fallback_text: 'Synthetic future line' });
    render(<ComposedCard initial={data} />);
    expect(screen.getByText('Synthetic hero line')).toBeInTheDocument();
    expect(screen.getByText('Synthetic future line')).toBeInTheDocument();
  });

  test('a known block with unreadable props shows its fallback_text', () => {
    const data = copy('map');
    data.blocks = [{ id: 'ShotMap', props: { shots: [{ x: 0.5 }], label: 'l' }, fallback_text: 'Synthetic map line' }];
    render(<ComposedCard initial={data} />);
    expect(screen.getByText('Synthetic map line')).toBeInTheDocument();
  });

  test('the legend hides dots without a request and without changing a figure', () => {
    render(<ComposedCard initial={copy('map')} />);
    const dots = () => screen.getAllByTestId('shot-dot').length;
    const figures = () => screen.getAllByRole('listitem').map((li) => li.textContent).join('|');
    const [dotsBefore, figuresBefore] = [dots(), figures()];
    fireEvent.click(screen.getAllByTestId('shot-type')[0]);
    expect(dots()).toBeLessThan(dotsBefore);
    expect(figures()).toBe(figuresBefore);
    expect(fetchMock).not.toHaveBeenCalled();
  });

  test('a missing or pending match is a gap, not a zero', () => {
    const data = copy('map');
    data.blocks = [
      {
        id: 'MatchBars',
        fallback_text: 'x',
        props: {
          label: 'Tiros',
          points: ['covered', 'confirmed_zero', 'missing', 'pending'].map((status, i) => ({
            label: 'BIR',
            gameweek: `J${i + 1}`,
            status,
            size: { value: i === 0 ? 4 : 0, display: i === 0 ? '4' : '0' },
            text: ['4', '0', '—', '—'][i],
          })),
        },
      },
    ];
    const { container } = render(<ComposedCard initial={data} />);
    const points = Array.from(container.querySelectorAll('li[data-status]'));
    expect(points.map((p) => p.getAttribute('data-status'))).toEqual(['covered', 'confirmed_zero', 'missing', 'pending']);
    expect(points.map((p) => p.className.includes('opacity-50'))).toEqual([false, false, true, true]);
  });

  test('a stamp with no status is muted, not a warning', () => {
    render(<ComposedCard initial={copy('map')} />);
    expect(screen.getByTestId('zonal-provenance').className).not.toContain('bf-gold');
  });

  test('nothing offers a download or a copy of the shots', () => {
    const { container } = render(<ComposedCard initial={copy('map')} />);
    expect(container.querySelector('a[download], a[href]')).toBeNull();
    expect(screen.queryByRole('button', { name: /copi|copy|descarg|download|export/i })).not.toBeInTheDocument();
  });
});

describe('pills and chips', () => {
  const tap = { path: 'selection.match_set.venue', value: 'home' };
  const withPill = (): ComposedCardData => {
    const data = copy('map');
    data.reading.parts = data.reading.parts.map((part, i) => ({
      ...part,
      alternatives: i === 0 ? [{ label: 'En casa', tap }] : [],
    }));
    return data;
  };

  test('a pill posts the card spec with its tap, and the card is replaced', async () => {
    answers(copy('empty'));
    render(<ComposedCard initial={withPill()} />);
    fireEvent.click(screen.getByRole('button', { name: cards.map.reading.parts[0].text }));
    fireEvent.click(screen.getByRole('button', { name: 'En casa' }));
    await waitFor(() => expect(screen.getByTestId('composed-card')).toHaveAttribute('data-level', '3'));
    expect(fetchMock.mock.calls[0][0]).toBe('/api/fpl-card');
    expect(sent()).toEqual({ v: 1, kind: 'compose', spec: cards.map.spec, tap, locale: 'es' });
  });

  test.each([
    ['labelled', 'Synthetic chip'],
    ['bare', 'Toda la temporada'],
  ])('a %s chip posts its own spec', async (shape, name) => {
    const data = copy('empty');
    const first = data.chips[0] as Record<string, unknown>;
    const chipSpec = (first.spec ?? first) as Record<string, unknown>;
    data.chips = [shape === 'labelled' ? { label: 'Synthetic chip', spec: chipSpec } : chipSpec];
    answers(copy('map'));
    render(<ComposedCard initial={data} />);
    fireEvent.click(screen.getByRole('button', { name }));
    await waitFor(() => expect(screen.getByTestId('composed-card')).toHaveAttribute('data-level', '1'));
    expect(sent()).toEqual({ v: 1, kind: 'compose', spec: chipSpec, locale: 'es' });
  });

  test('a failed edit keeps the card and says so', async () => {
    fetchMock.mockResolvedValue({ ok: false, status: 503, json: async () => ({}) });
    render(<ComposedCard initial={copy('empty')} />);
    fireEvent.click(screen.getByTestId('composed-chip'));
    expect(await screen.findByRole('alert')).toBeInTheDocument();
    expect(screen.getByTestId('composed-card')).toHaveAttribute('data-level', '3');
  });

  test('with the composer off (404) nothing is drawn', async () => {
    fetchMock.mockResolvedValue({ ok: false, status: 404, json: async () => ({}) });
    render(<ComposedCard initial={copy('empty')} />);
    fireEvent.click(screen.getByTestId('composed-chip'));
    await waitFor(() => expect(screen.queryByTestId('composed-card')).not.toBeInTheDocument());
  });
});

describe('flip set', () => {
  test('pages through the cards and keeps each one mounted', () => {
    render(<ComposedFlipSet cards={[copy('map'), copy('empty')]} />);
    expect(screen.getByTestId('composed-page')).toHaveTextContent('1 / 2');
    const [first, second] = screen.getAllByTestId('composed-card');
    expect(first.parentElement).not.toHaveAttribute('hidden');
    fireEvent.click(screen.getByRole('button', { name: 'Tarjeta siguiente' }));
    expect(first.parentElement).toHaveAttribute('hidden');
    expect(second.parentElement).not.toHaveAttribute('hidden');
    expect(within(second).getByTestId('composed-coverage')).toBeInTheDocument();
  });
});
