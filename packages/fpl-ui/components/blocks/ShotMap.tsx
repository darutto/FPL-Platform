/**
 * ShotMap — one dot per shot on the half pitch: area follows xG, colour says goal / on target / other.
 *
 * Shared card block: props are data, no question logic. A block draws the strings it is given; sizes arrive as
 * numbers and only set geometry. It never reads a figure out of a string, picks wording or looks at which
 * question was asked. Dots only: it never writes a shot's figures out.
 *
 * `frame="attack"`: the shooter faces the goal at the top and the shooter's left is the viewer's left, the
 * frame of every zone view. Coordinates are the shot store's: x grows toward the goal, y toward the
 * shooter's LEFT (so a high y is drawn on the left).
 */
import { ACCENT_HEX } from '@/lib/theme';
import { PitchLines } from '@/components/intents/PitchGeometry';

export type ShotOutcome = 'goal' | 'on_target' | 'other';

export interface Shot {
  x: number;
  y: number;
  xg: number;
  outcome: ShotOutcome;
  minute?: number;
  /** The dot's tooltip, as given. */
  label?: string;
}

interface Props {
  shots: Shot[];
  frame: 'attack';
  /** Names the drawing for screen readers. */
  label: string;
  legend: { goal: string; onTarget: string; other: string; size: string };
  /** Indices of the shots to keep bright; the rest fade. */
  highlight?: number[];
}

const VIEW_W = 360;
const VIEW_H = 346;

/**
 * Where PitchGeometry draws each store coordinate, as [store, svg] knots in rising store order. The knots are the
 * zone engine's own cuts (x .84 box edge, .70 edge-of-box; y .36 / .64 thirds), so a dot lands in the cell the
 * engine counts it in; .885 is the penalty spot, on the drawn spot.
 */
const X_TO_SVG_Y: [number, number][] = [[0.5, VIEW_H], [0.7, 306], [0.84, 176], [0.885, 112], [1, 26]];
const Y_TO_SVG_X: [number, number][] = [[0, VIEW_W], [0.204, 330], [0.36, 230], [0.64, 130], [0.796, 30], [1, 0]];

function along(knots: [number, number][], value: number): number {
  const v = Math.min(Math.max(value, knots[0][0]), knots[knots.length - 1][0]);
  const i = Math.max(1, knots.findIndex(([at]) => at >= v));
  const [[a, from], [b, to]] = [knots[i - 1], knots[i]];
  return from + ((v - a) / (b - a)) * (to - from);
}

/** Store coordinates to SVG units. Shots from further than the drawing sit on its bottom edge. */
export function shotPoint(x: number, y: number): { cx: number; cy: number } {
  return { cx: along(Y_TO_SVG_X, y), cy: along(X_TO_SVG_Y, x) };
}

/** Radius for an area proportional to xG, with a floor so the smallest chance is still seen. */
export function shotRadius(xg: number): number {
  return Math.max(3, 13 * Math.sqrt(Math.min(Math.max(xg, 0), 1)));
}

const STYLE: Record<ShotOutcome, { fill: string; fillOpacity: number; stroke: string }> = {
  goal: { fill: ACCENT_HEX.gold, fillOpacity: 0.95, stroke: ACCENT_HEX.gold },
  on_target: { fill: ACCENT_HEX.turquoise, fillOpacity: 0.5, stroke: ACCENT_HEX.turquoise },
  other: { fill: ACCENT_HEX.gray, fillOpacity: 0.12, stroke: ACCENT_HEX.gray },
};
/** Drawing order: goals on top. */
const ORDER: ShotOutcome[] = ['other', 'on_target', 'goal'];

export default function ShotMap({ shots, label, legend, highlight }: Props) {
  const drawn = shots
    .map((shot, index) => ({ shot, index }))
    .sort((a, b) => ORDER.indexOf(a.shot.outcome) - ORDER.indexOf(b.shot.outcome));
  const names: Record<ShotOutcome, string> = { goal: legend.goal, on_target: legend.onTarget, other: legend.other };
  return (
    <figure className="space-y-1.5" data-testid="shot-map">
      <svg viewBox={`0 0 ${VIEW_W} ${VIEW_H}`} className="block h-auto w-full" role="img" aria-label={label}>
        {/* the edge-of-box band, as on the player zones pitch */}
        <rect x="30" y="176" width="300" height="130" fill="none" stroke="rgba(255,255,255,.10)" strokeWidth="1.5" strokeDasharray="4 5" />
        <PitchLines />
        {drawn.map(({ shot, index }) => (
          <circle
            key={index}
            data-testid="shot-dot"
            data-outcome={shot.outcome}
            {...shotPoint(shot.x, shot.y)}
            r={shotRadius(shot.xg)}
            {...STYLE[shot.outcome]}
            strokeWidth={1.2}
            opacity={highlight == null || highlight.includes(index) ? 1 : 0.2}
          >
            {shot.label != null && <title>{shot.label}</title>}
          </circle>
        ))}
      </svg>
      <figcaption className="flex flex-wrap items-center gap-x-3 gap-y-1 text-[12px] text-bf-gray">
        {[...ORDER].reverse().map((outcome) => (
          <span key={outcome} className="inline-flex items-center gap-1">
            <svg aria-hidden="true" viewBox="0 0 10 10" className="h-2.5 w-2.5">
              <circle cx="5" cy="5" r="4" {...STYLE[outcome]} strokeWidth={1.2} />
            </svg>
            {names[outcome]}
          </span>
        ))}
        <span>{legend.size}</span>
      </figcaption>
    </figure>
  );
}
