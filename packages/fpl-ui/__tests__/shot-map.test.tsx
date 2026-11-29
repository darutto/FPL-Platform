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
import PlayerCard from '../components/intents/PlayerCard';
import { playerSnapshotOkResponse } from './fixtures/sample-responses';
import ShotMap, { SHOT_STYLE, shotPoint, shotRadius } from '../components/blocks/ShotMap';
import { ZONE_X, ZONE_WIDTH } from '../components/intents/PitchGeometry';
import { selectIntentView } from '../lib/intent-renderer';
import { SharedImageProvider } from '../lib/chat-ask';
import { ACCENT_HEX } from '../lib/theme';
import { TeamAxisProvider } from '../lib/card-view';
import type { AskResponse, TeamShotMapBody } from '../lib/types';
import teamMap from './fixtures/shot-map/team.json';
import favourable from './fixtures/player-zonal/favourable.json';

// jsdom has no PointerEvent: without one a pointer event loses its pointerType, which tells hover from touch.
if (typeof window.PointerEvent === 'undefined') {
  class PointerEventShim extends MouseEvent {
    pointerType: string;
    constructor(type: string, init: PointerEventInit = {}) {
      super(type, init);
      this.pointerType = init.pointerType ?? '';
    }
  }
  (window as unknown as { PointerEvent: unknown }).PointerEvent = PointerEventShim;
}

const LEGEND = { goal: 'G', onTarget: 'T', offTarget: 'F', blocked: 'B', size: 'S', types: 'Types' };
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
          { x: 0.9, y: 0.5, xg: 0.1, outcome: 'off_target' },
        ]}
      />,
    );
    const dots = screen.getAllByTestId('shot-dot');
    expect(dots.map((d) => d.getAttribute('data-outcome'))).toEqual(['off_target', 'goal']);
    expect(dots.map((d) => d.getAttribute('opacity'))).toEqual(['0.2', '1']);
  });
});

describe('ShotMap types, words and switches', () => {
  const SHOTS = [
    { x: 0.9, y: 0.5, xg: 0.3, outcome: 'goal' as const, tip: ['Ann', "12' · vs AAA"] },
    { x: 0.88, y: 0.4, xg: 0.2, outcome: 'on_target' as const, tip: ['Bea', "30' · vs BBB"] },
    { x: 0.8, y: 0.6, xg: 0.05, outcome: 'off_target' as const, tip: ['Cal', "44' · vs CCC"] },
    { x: 0.75, y: 0.5, xg: 0.04, outcome: 'blocked' as const, tip: ['Dee', "70' · vs DDD"] },
  ];
  const dotOf = (outcome: string) =>
    screen.getAllByTestId('shot-dot').find((d) => d.getAttribute('data-outcome') === outcome)!;

  test('goals are green, on target gold, the rest neutral', () => {
    render(<ShotMap frame="attack" label="map" legend={LEGEND} shots={SHOTS} />);
    expect(dotOf('goal').getAttribute('fill')).toBe(ACCENT_HEX.turquoise);
    expect(dotOf('on_target').getAttribute('fill')).toBe(ACCENT_HEX.gold);
    expect(dotOf('off_target').getAttribute('fill')).toBe(ACCENT_HEX.gray);
    expect(dotOf('blocked').getAttribute('fill')).toBe(ACCENT_HEX.gray);
    // the two neutral types still read apart: blocked is a dashed ring
    expect(SHOT_STYLE.blocked.strokeDasharray).toBeDefined();
    expect(SHOT_STYLE.off_target.strokeDasharray).toBeUndefined();
  });

  test("a shot's words show only on hover, focus or tap", () => {
    render(<ShotMap frame="attack" label="map" legend={LEGEND} shots={SHOTS} />);
    expect(screen.queryByTestId('shot-tip')).toBeNull();
    expect(screen.queryByText('Ann')).toBeNull();
    const goal = dotOf('goal');

    fireEvent.pointerEnter(goal, { pointerType: 'mouse' });
    expect(screen.getByTestId('shot-tip')).toHaveTextContent("Ann12' · vs AAA");
    fireEvent.pointerLeave(goal, { pointerType: 'mouse' });
    expect(screen.queryByTestId('shot-tip')).toBeNull();

    // a tap opens it, a second tap or a tap on the pitch closes it
    fireEvent.click(goal);
    expect(screen.getByTestId('shot-tip')).toHaveTextContent('Ann');
    fireEvent.click(goal);
    expect(screen.queryByTestId('shot-tip')).toBeNull();
    fireEvent.click(goal);
    fireEvent.click(screen.getByRole('img'));
    expect(screen.queryByTestId('shot-tip')).toBeNull();

    fireEvent.focus(goal);
    expect(screen.getByTestId('shot-tip')).toHaveTextContent('Ann');
  });

  test('a touch does not open a tip on its own pointer-enter (the tap does)', () => {
    render(<ShotMap frame="attack" label="map" legend={LEGEND} shots={SHOTS} />);
    fireEvent.pointerEnter(dotOf('goal'), { pointerType: 'touch' });
    expect(screen.queryByTestId('shot-tip')).toBeNull();
  });

  test('the legend entries switch each type; hidden types are not drawn', () => {
    const toggled: string[] = [];
    const { rerender } = render(
      <ShotMap frame="attack" label="map" legend={LEGEND} shots={SHOTS} onToggle={(o) => toggled.push(o)} />,
    );
    const switches = within(screen.getByRole('group', { name: 'Types' })).getAllByRole('button');
    expect(switches.map((b) => b.textContent)).toEqual(['G', 'T', 'F', 'B']);
    expect(switches.every((b) => b.getAttribute('aria-pressed') === 'true')).toBe(true);
    fireEvent.click(screen.getByRole('button', { name: 'B' }));
    expect(toggled).toEqual(['blocked']);

    rerender(
      <ShotMap frame="attack" label="map" legend={LEGEND} shots={SHOTS} hidden={['blocked', 'goal']} onToggle={() => {}} />,
    );
    expect(screen.getAllByTestId('shot-dot').map((d) => d.getAttribute('data-outcome'))).toEqual(['off_target', 'on_target']);
    expect(screen.getByRole('button', { name: 'B' })).toHaveAttribute('aria-pressed', 'false');
  });

  test('a switched-off entry is only dimmed, never struck through', () => {
    render(<ShotMap frame="attack" label="map" legend={LEGEND} shots={SHOTS} hidden={['blocked']} onToggle={() => {}} />);
    const off = screen.getByRole('button', { name: 'B' });
    const on = screen.getByRole('button', { name: 'G' });
    expect(off.className).not.toMatch(/line-through/);
    expect(off.className).toMatch(/opacity-40/);
    expect(on.className).not.toMatch(/opacity-40/);
  });

  test('without a switch handler the legend is plain and lists only what is drawn', () => {
    render(<ShotMap frame="attack" label="map" legend={LEGEND} shots={SHOTS} hidden={['blocked']} />);
    expect(screen.queryAllByRole('button')).toHaveLength(0);
    expect(screen.queryByText('B')).toBeNull();
    expect(screen.getByText('F')).toBeInTheDocument();
  });

  test('only the types present get a switch', () => {
    render(<ShotMap frame="attack" label="map" legend={LEGEND} shots={SHOTS.slice(0, 2)} onToggle={() => {}} />);
    expect(screen.getAllByTestId('shot-type').map((b) => b.textContent)).toEqual(['G', 'T']);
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
      `Mapa de tiros: ${data.totals.shots} tiros, ${data.totals.goals} goles, ${data.totals.xg.toFixed(2)} xG`,
    );
    const strips = within(within(card).getByTestId('team-shot-map-matches')).getAllByRole('list');
    expect(strips).toHaveLength(2);
    for (const strip of strips) expect(within(strip).getAllByRole('listitem')).toHaveLength(data.matches.length);
    expect(within(card).getByText('Penales incluidos: 1. Sin autogoles.')).toBeInTheDocument();
    expect(within(card).getByTestId('zonal-provenance')).toBeInTheDocument();
  });

  test('the shots are never written out as a table, and no shot is spelled out until hovered', () => {
    const { container } = render(<IntentRenderer response={res} />);
    expect(container.querySelector('table')).toBeNull();
    expect(container.querySelector('title')).toBeNull();
    expect(screen.queryByTestId('shot-tip')).toBeNull();
    for (const shot of data.shots) expect(screen.queryByText(shot.player)).toBeNull();
  });

  test('a hovered dot shows player, minute, opponent, xG and type', () => {
    render(<IntentRenderer response={res} />);
    const first = data.shots[0];
    const dot = screen.getAllByTestId('shot-dot').find((d) => d.getAttribute('data-outcome') === first.outcome)!;
    fireEvent.pointerEnter(dot, { pointerType: 'mouse' });
    const tip = screen.getByTestId('shot-tip');
    expect(within(tip).getByText(first.player)).toBeInTheDocument();
    expect(tip).toHaveTextContent(`${first.minute}' · vs ${first.opponent_short} · ${first.xg.toFixed(2)} xG · Gol`);
  });

  test('switching a type off hides its dots and changes no number on the card', () => {
    render(<IntentRenderer response={res} />);
    const card = screen.getByTestId('team-shot-map-card');
    const words = /Gol|A puerta|Fuera|Bloqueado/g;
    const before = card.textContent!.replace(words, '');
    const goals = data.shots.filter((s) => s.outcome === 'goal').length;
    expect(goals).toBeGreaterThan(0);
    fireEvent.click(within(card).getByRole('button', { name: 'Gol' }));
    expect(within(card).getAllByTestId('shot-dot')).toHaveLength(data.shots.length - goals);
    expect(within(card).getByRole('button', { name: 'Gol' })).toHaveAttribute('aria-pressed', 'false');
    expect(card.textContent!.replace(words, '')).toBe(before);
    expect(within(card).getByRole('img')).toHaveAccessibleName(
      `Mapa de tiros: ${data.totals.shots} tiros, ${data.totals.goals} goles, ${data.totals.xg.toFixed(2)} xG`,
    );
    fireEvent.click(within(card).getByRole('button', { name: 'Gol' }));
    expect(within(card).getAllByTestId('shot-dot')).toHaveLength(data.shots.length);
  });

  test('the share copy draws the types the viewer kept, with no switches', () => {
    render(
      <TeamAxisProvider>
        <IntentRenderer response={res} />
        <div data-testid="copy">
          <SharedImageProvider value>
            <IntentRenderer response={res} />
          </SharedImageProvider>
        </div>
      </TeamAxisProvider>,
    );
    const live = screen.getAllByTestId('team-shot-map-card')[0];
    fireEvent.click(within(live).getByRole('button', { name: 'Bloqueado' }));
    const copy = within(screen.getByTestId('copy'));
    const blocked = data.shots.filter((s) => s.outcome === 'blocked').length;
    expect(blocked).toBeGreaterThan(0);
    expect(copy.queryAllByRole('button')).toHaveLength(0);
    expect(copy.getAllByTestId('shot-dot')).toHaveLength(data.shots.length - blocked);
  });

  test('the map has no filters of its own: its only controls are the type switches', () => {
    const { container } = render(<IntentRenderer response={res} />);
    expect(container.querySelectorAll('select, input')).toHaveLength(0);
    expect(screen.getAllByRole('button').every((b) => b.getAttribute('data-testid') === 'shot-type')).toBe(true);
  });
});

describe('player zonal card: the shots view', () => {
  const res = favourable as unknown as AskResponse;

  test('starts on the zones and switches the pitch layer to one dot per shot', () => {
    render(<IntentRenderer response={res} />);
    expect(screen.getByTestId('player-zones-pitch')).toBeInTheDocument();
    expect(screen.queryAllByTestId('shot-dot')).toHaveLength(0);
    fireEvent.click(screen.getByRole('button', { name: 'Tiros' }));
    expect(screen.queryByTestId('player-zones-pitch')).toBeNull();
    expect(screen.getAllByTestId('shot-dot')).toHaveLength(res.player_zonal!.shots!.length);
    expect(screen.getByTestId('zonal-provenance')).toBeInTheDocument();
  });

  /** The pitch box, its drawing's frame, and everything around it, as the DOM fixes them (jsdom has no layout). */
  const frame = () => {
    const wrap = screen.getByTestId('player-zonas-pitch-wrap');
    const svg = wrap.querySelector('svg')!;
    const section = screen.getByTestId('player-zonas');
    return {
      wrapClass: wrap.className,
      wrapIndex: Array.from(wrap.parentElement!.children).indexOf(wrap),
      viewBox: svg.getAttribute('viewBox'),
      svgClass: svg.getAttribute('class'),
      // what sits above and below the pitch row: same blocks, same order
      blocks: Array.from(section.children).map((el) => el.getAttribute('data-testid') ?? el.tagName),
      sideCells: Array.from(screen.getByTestId('player-zonas-side').children).map((el) => el.getAttribute('data-testid')),
    };
  };

  test('both views draw in the same pitch box and the same frame; only the layer and the visible side change', () => {
    render(<IntentRenderer response={res} />);
    const zones = frame();
    expect(zones.viewBox).toBe('0 0 360 346');
    const zoneRows = screen.getAllByTestId('player-zonas-row').length;
    fireEvent.click(screen.getByRole('button', { name: 'Tiros' }));
    expect(frame()).toEqual(zones);
    // the rows under the pitch stay where they were
    expect(screen.getAllByTestId('player-zonas-row')).toHaveLength(zoneRows);
    // the side column keeps both contents in one cell; only which one shows changes
    expect(screen.getByTestId('player-zonas-side-zones')).toHaveClass('invisible');
    expect(screen.getByTestId('player-zonas-side-shots')).not.toHaveClass('invisible');
    fireEvent.click(screen.getByRole('button', { name: 'Zonas' }));
    expect(frame()).toEqual(zones);
    expect(screen.getByTestId('player-zonas-side-shots')).toHaveClass('invisible');
    expect(screen.getByTestId('player-zonas-side-zones')).not.toHaveClass('invisible');
  });

  test('the switches are the same elements in both views, so the reserved side does not resize', () => {
    render(<IntentRenderer response={res} />);
    const before = screen.getAllByTestId('shot-type').map((b) => b.outerHTML);
    fireEvent.click(screen.getByRole('button', { name: 'Tiros' }));
    expect(screen.getAllByTestId('shot-type').map((b) => b.outerHTML)).toEqual(before);
  });

  test('his dots carry the same hover words and type switches', () => {
    render(<IntentRenderer response={res} />);
    fireEvent.click(screen.getByRole('button', { name: 'Tiros' }));
    const shot = res.player_zonal!.shots![0];
    fireEvent.click(screen.getAllByTestId('shot-dot')[0]);
    expect(within(screen.getByTestId('shot-tip')).getByText(shot.player)).toBeInTheDocument();
    expect(screen.getAllByTestId('shot-type').length).toBeGreaterThan(0);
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
    rerender(copy(true));
    const shared = within(screen.getByTestId('copy'));
    expect(shared.getByTestId('player-zones-view')).toHaveAttribute('data-view', 'shots');
    expect(shared.getAllByTestId('shot-dot')).toHaveLength(res.player_zonal!.shots!.length);
    expect(shared.queryByRole('button', { name: 'Tiros' })).toBeNull();
  });

  test('the player card (snapshot) has the same switch in its Zonas section', () => {
    const snapshot = {
      ...playerSnapshotOkResponse.player_snapshot!,
      zonal: res.player_zonal!.zonal,
      shots: res.player_zonal!.shots,
    };
    render(<PlayerCard data={snapshot} />);
    const zones = frame();
    fireEvent.click(screen.getByRole('button', { name: 'Tiros' }));
    expect(screen.getAllByTestId('shot-dot')).toHaveLength(res.player_zonal!.shots!.length);
    expect(frame()).toEqual(zones);
  });

  test('the player card without shots keeps its Zonas section as it was', () => {
    const snapshot = { ...playerSnapshotOkResponse.player_snapshot!, zonal: res.player_zonal!.zonal };
    render(<PlayerCard data={snapshot} />);
    expect(screen.getByTestId('player-zonas')).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: 'Tiros' })).toBeNull();
    expect(screen.queryByTestId('player-zones-view')).toBeNull();
  });

  test('without shots there is no switch', () => {
    render(<IntentRenderer response={{ ...res, player_zonal: { ...res.player_zonal!, shots: [] } }} />);
    expect(screen.queryByRole('button', { name: 'Tiros' })).toBeNull();
  });
});
