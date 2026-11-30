/**
 * @jest-environment jsdom
 *
 * The ShotMap block, the team shot-map card and the player zonal card's shots view, rendered from the backend's
 * own serialized bodies (fixtures written and checked by fpl-grounded-assistant/tests/test_shot_map.py and
 * test_player_zonal_card.py; synthetic data).
 */
import { fireEvent, render, screen, within } from '@testing-library/react';
import '@testing-library/jest-dom';

import IntentRenderer from '../components/chat/IntentRenderer';
import ShotMap, { shotPoint, shotRadius } from '../components/blocks/ShotMap';
import { ZONE_X, ZONE_WIDTH } from '../components/intents/PitchGeometry';
import { selectIntentView } from '../lib/intent-renderer';
import { SharedImageProvider } from '../lib/chat-ask';
import { TeamAxisProvider } from '../lib/card-view';
import { ACCENT_HEX } from '../lib/theme';
import type { AskResponse, TeamShotMapBody } from '../lib/types';
import teamMap from './fixtures/shot-map/team.json';
import favourable from './fixtures/player-zonal/favourable.json';

const LEGEND = { goal: 'G', onTarget: 'T', other: 'O', size: 'S' };
const column = (cx: number) => ZONE_X.findIndex((x) => cx >= x && cx < x + ZONE_WIDTH);

describe('ShotMap geometry', () => {
  // The known flanks of the zone engine's tests: a LOW store y is the shooter's RIGHT, a HIGH one the LEFT.
  test('a right-sider is drawn on the right, a left-sider on the left', () => {
    expect(column(shotPoint(0.9, 0.25).cx)).toBe(2);
    expect(column(shotPoint(0.88, 0.75).cx)).toBe(0);
    expect(column(shotPoint(0.9, 0.5).cx)).toBe(1);
  });

  test('a dot sits on the same side of the box edge as the zone engine puts it', () => {
    expect(shotPoint(0.85, 0.5).cy).toBeLessThan(176);
    expect(shotPoint(0.83, 0.5).cy).toBeGreaterThan(176);
    expect(shotPoint(0.885, 0.5)).toEqual({ cx: 180, cy: 112 });
  });

  test('out-of-range shots stay inside the drawing', () => {
    expect(shotPoint(0.2, 1.4)).toEqual({ cx: 0, cy: 346 });
  });

  test('a bigger chance is a bigger dot, by area', () => {
    expect(shotRadius(0.64) ** 2).toBeCloseTo(4 * shotRadius(0.16) ** 2);
    expect(shotRadius(0)).toBeGreaterThan(0);
  });

  test('goals are drawn on top, and a highlight fades the others', () => {
    render(
      <ShotMap
        frame="attack"
        label="map"
        legend={LEGEND}
        highlight={[0]}
        shots={[
          { x: 0.9, y: 0.5, xg: 0.3, outcome: 'goal' },
          { x: 0.9, y: 0.5, xg: 0.1, outcome: 'other' },
        ]}
      />,
    );
    const dots = screen.getAllByTestId('shot-dot');
    expect(dots.map((d) => d.getAttribute('data-outcome'))).toEqual(['other', 'goal']);
    expect(dots.map((d) => d.getAttribute('opacity'))).toEqual(['0.2', '1']);
  });
});

describe('team shot-map card', () => {
  const res = teamMap as unknown as AskResponse;
  const data = (teamMap as unknown as { shot_map: TeamShotMapBody }).shot_map;

  test('one dot per shot, the totals and both per-match strips', () => {
    expect(selectIntentView(res)).toBe('team_shot_map');
    render(<IntentRenderer response={res} />);
    const card = screen.getByTestId('team-shot-map-card');
    expect(within(card).getAllByTestId('shot-dot')).toHaveLength(data.shots.length);
    expect(within(card).getByText(data.team.name)).toBeInTheDocument();
    expect(within(card).getByRole('img')).toHaveAccessibleName(
      `Mapa de tiros: 4 tiros, 2 goles, ${data.totals.xg.toFixed(2)} xG`,
    );
    const strips = within(within(card).getByTestId('team-shot-map-matches')).getAllByRole('list');
    expect(strips).toHaveLength(2);
    for (const strip of strips) expect(within(strip).getAllByRole('listitem')).toHaveLength(data.matches.length);
    expect(within(card).getByText('Penales incluidos: 1. Sin autogoles.')).toBeInTheDocument();
    expect(within(card).getByTestId('zonal-provenance')).toBeInTheDocument();
  });

  test('the shots are never written out as a table', () => {
    const { container } = render(<IntentRenderer response={res} />);
    expect(container.querySelector('table')).toBeNull();
    expect(container.querySelector('title')).toBeNull();
  });

  test('the legend changes layers and shot details appear only on interaction', () => {
    render(<IntentRenderer response={res} />);
    const goal = screen.getByRole('button', { name: 'Gol' });
    const target = screen.getByRole('button', { name: 'A puerta' });
    const dots = () => screen.getAllByTestId('shot-dot');
    const goalDot = dots().find((dot) => dot.getAttribute('data-outcome') === 'goal')!;
    const savedDot = dots().find((dot) => dot.getAttribute('data-outcome') === 'on_target')!;
    expect(goalDot).toHaveAttribute('fill', ACCENT_HEX.turquoise);
    expect(savedDot).toHaveAttribute('fill', ACCENT_HEX.gold);
    expect(screen.queryByRole('tooltip')).toBeNull();
    fireEvent.mouseEnter(savedDot);
    expect(screen.getByRole('tooltip')).toHaveTextContent('A puerta · 0.12 xG');
    fireEvent.mouseLeave(savedDot);
    fireEvent.focus(goalDot);
    expect(screen.getByRole('tooltip')).toHaveTextContent('Gol · 0.30 xG');
    fireEvent.keyDown(goalDot, { key: 'Escape' });
    expect(screen.queryByRole('tooltip')).toBeNull();
    fireEvent.click(goal);
    fireEvent.click(target);
    expect(goal).toHaveAttribute('aria-pressed', 'false');
    expect(target).toHaveAttribute('aria-pressed', 'false');
    expect(dots().map((dot) => dot.getAttribute('data-outcome'))).toEqual(['other']);
    fireEvent.click(screen.getByRole('button', { name: 'Otro' }));
    expect(screen.queryAllByTestId('shot-dot')).toHaveLength(0);
    expect(screen.getByRole('status')).toHaveTextContent('No hay tiros visibles');
    fireEvent.click(goal);
    expect(dots()).toHaveLength(2);
  });

  test('a custom layout omits unused blocks and displays the applied scope', () => {
    render(<IntentRenderer response={{ ...res, shot_map: {
      ...data, blocks: ['shot_map'], scope: { opponents: ['Newcastle'], gw_from: 4, gw_to: 4 },
    } }} />);
    expect(screen.getByText('Contra Newcastle · GW4')).toBeInTheDocument();
    expect(screen.getByTestId('shot-map')).toBeInTheDocument();
    expect(screen.queryByTestId('team-shot-map-matches')).toBeNull();
    expect(screen.queryByText('Goles')).toBeNull();
  });
});

describe('player zonal card: the shots view', () => {
  const res = favourable as unknown as AskResponse;

  test('starts on the zones and switches to one dot per shot', () => {
    render(<IntentRenderer response={res} />);
    expect(screen.getByTestId('player-zonas')).toBeInTheDocument();
    expect(screen.queryByTestId('shot-map')).toBeNull();
    fireEvent.click(screen.getByRole('button', { name: 'Tiros' }));
    expect(screen.queryByTestId('player-zonas')).toBeNull();
    expect(screen.getAllByTestId('shot-dot')).toHaveLength(res.player_zonal!.shots!.length);
    expect(screen.getByTestId('zonal-provenance')).toBeInTheDocument();
  });

  test('the share copy draws the chosen view without the control', () => {
    const copy = (shared: boolean) => (
      <TeamAxisProvider>
        <IntentRenderer response={res} />
        {shared && (
          <div data-testid="copy">
            <SharedImageProvider value>
              <IntentRenderer response={res} />
            </SharedImageProvider>
          </div>
        )}
      </TeamAxisProvider>
    );
    const { rerender } = render(copy(false));
    fireEvent.click(screen.getByRole('button', { name: 'Tiros' }));
    const before = screen.getAllByTestId('shot-dot').length;
    fireEvent.click(screen.getByRole('button', { name: 'A puerta' }));
    const visible = screen.queryAllByTestId('shot-dot').length;
    expect(visible).toBeLessThan(before);
    rerender(copy(true));
    const shared = within(screen.getByTestId('copy'));
    expect(shared.getByTestId('player-zonal-shots')).toBeInTheDocument();
    expect(shared.queryByRole('button', { name: 'Tiros' })).toBeNull();
    expect(shared.queryByRole('button', { name: 'A puerta' })).toBeNull();
    expect(shared.queryAllByTestId('shot-dot')).toHaveLength(visible);
  });

  test('without shots there is no switch', () => {
    render(<IntentRenderer response={{ ...res, player_zonal: { ...res.player_zonal!, shots: [] } }} />);
    expect(screen.queryByRole('button', { name: 'Tiros' })).toBeNull();
  });
});
