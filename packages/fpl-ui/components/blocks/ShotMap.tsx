'use client';

/**
 * ShotMap — one dot per shot on the half pitch: area follows xG, colour says the shot's type.
 *
 * Shared card block: props are data, no question logic. A block draws the strings it is given; sizes arrive as
 * numbers and only set geometry. It never reads a figure out of a string, picks wording or looks at which
 * question was asked. A shot's words (`tip`) show only while its dot is hovered, focused or tapped.
 *
 * Types: goal (green), on target (gold), off target and blocked (neutral; blocked is a dashed ring). The legend
 * doubles as the switches that hide or show each type; the card owns that choice (`hidden` / `onToggle`).
 * Hiding a type only stops drawing its dots: no figure on the card depends on it. Without `onToggle` (the share
 * image) the legend is plain and lists only the types drawn.
 *
 * `ShotPitch` and `ShotTypeLegend` are the two halves, for a card that places them itself (PlayerZonesView puts
 * the pitch in the zones pitch's frame and the legend in its side column).
 *
 * `frame="attack"`: the shooter faces the goal at the top and the shooter's left is the viewer's left, the
 * frame of every zone view. Coordinates are the shot store's: x grows toward the goal, y toward the
 * shooter's LEFT (so a high y is drawn on the left).
 */
import { useState, type MouseEvent, type PointerEvent } from 'react';
import { ACCENT_HEX } from '@/lib/theme';
import type { ShotOutcome } from '@/lib/types';
import { PitchLines } from '@/components/intents/PitchGeometry';

export type { ShotOutcome };

export interface Shot {
  x: number;
  y: number;
  xg: number;
  outcome: ShotOutcome;
  /** What the dot's hover / tap shows, line by line, as given (the first line is set in bold). */
  tip?: string[];
}

export interface ShotLegend {
  goal: string;
  onTarget: string;
  offTarget: string;
  blocked: string;
  size: string;
  /** Names the group of type switches. */
  types: string;
}

interface Props {
  shots: Shot[];
  frame: 'attack';
  /** Names the drawing for screen readers. */
  label: string;
  legend: ShotLegend;
  /** Indices of the shots to keep bright; the rest fade. */
  highlight?: number[];
  /** Types not drawn. */
  hidden?: readonly ShotOutcome[];
  /** Present = the legend entries are switches. */
  onToggle?: (outcome: ShotOutcome) => void;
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

type DotStyle = { fill: string; fillOpacity: number; stroke: string; strokeDasharray?: string };

export const SHOT_STYLE: Record<ShotOutcome, DotStyle> = {
  goal: { fill: ACCENT_HEX.turquoise, fillOpacity: 0.9, stroke: ACCENT_HEX.turquoise },
  on_target: { fill: ACCENT_HEX.gold, fillOpacity: 0.7, stroke: ACCENT_HEX.gold },
  off_target: { fill: ACCENT_HEX.gray, fillOpacity: 0.15, stroke: ACCENT_HEX.gray },
  blocked: { fill: ACCENT_HEX.gray, fillOpacity: 0.05, stroke: ACCENT_HEX.gray, strokeDasharray: '2 2' },
};
/** Legend order; drawing order is its reverse, so goals sit on top. */
const TYPES: ShotOutcome[] = ['goal', 'on_target', 'off_target', 'blocked'];
const DRAW_ORDER = [...TYPES].reverse();

function Swatch({ outcome }: { outcome: ShotOutcome }) {
  return (
    <svg aria-hidden="true" viewBox="0 0 10 10" className="h-2.5 w-2.5">
      <circle cx="5" cy="5" r="4" {...SHOT_STYLE[outcome]} strokeWidth={1.2} />
    </svg>
  );
}

/** The SVG frame both the shot dots and, beside them, the player's zones share (PlayerZonesView). */
export const SHOT_VIEW_W = VIEW_W;
export const SHOT_VIEW_H = VIEW_H;

interface PitchProps {
  shots: Shot[];
  label: string;
  highlight?: number[];
  hidden?: readonly ShotOutcome[];
}

/** The pitch with its dots and the hovered / tapped shot's words; fills its container's width. */
export function ShotPitch({ shots, label, highlight, hidden = [] }: PitchProps) {
  const [active, setActive] = useState<number | null>(null);
  const drawn = shots
    .map((shot, index) => ({ shot, index }))
    .filter(({ shot }) => !hidden.includes(shot.outcome))
    .sort((a, b) => DRAW_ORDER.indexOf(a.shot.outcome) - DRAW_ORDER.indexOf(b.shot.outcome));
  const shown = drawn.find(({ index }) => index === active);
  const tip = shown?.shot.tip;

  const tipStyle = (() => {
    if (!shown) return undefined;
    const { cx, cy } = shotPoint(shown.shot.x, shown.shot.y);
    const r = shotRadius(shown.shot.xg) + 4;
    const below = cy < 70;
    return {
      left: `${Math.min(Math.max((cx / VIEW_W) * 100, 18), 82)}%`,
      top: `${(cy / VIEW_H) * 100}%`,
      transform: below ? `translate(-50%, ${r}px)` : `translate(-50%, calc(-100% - ${r}px))`,
    };
  })();

  return (
    <div className="relative" data-testid="shot-pitch">
      <svg
        viewBox={`0 0 ${VIEW_W} ${VIEW_H}`}
        className="block h-auto w-full"
        role="img"
        aria-label={label}
        onClick={() => setActive(null)}
      >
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
            {...SHOT_STYLE[shot.outcome]}
            strokeWidth={index === active ? 2.2 : 1.2}
            opacity={highlight == null || highlight.includes(index) ? 1 : 0.2}
            className={shot.tip ? 'cursor-pointer outline-none' : undefined}
            {...(shot.tip && {
              tabIndex: 0,
              onPointerEnter: (e: PointerEvent) => { if (e.pointerType === 'mouse') setActive(index); },
              onPointerLeave: (e: PointerEvent) => { if (e.pointerType === 'mouse') setActive(null); },
              onFocus: () => setActive(index),
              onBlur: () => setActive((current) => (current === index ? null : current)),
              onClick: (e: MouseEvent) => {
                e.stopPropagation();
                setActive((current) => (current === index ? null : index));
              },
            })}
          />
        ))}
      </svg>
      {tip && tipStyle && (
        <div
          data-testid="shot-tip"
          role="status"
          style={tipStyle}
          className="pointer-events-none absolute z-20 whitespace-nowrap rounded-md border border-white/15 bg-black/85 px-2 py-1 text-[11px] leading-snug text-bf-text shadow-lg"
        >
          {tip.map((line, i) => (
            <span key={i} className={`block ${i === 0 ? 'font-extrabold text-white' : ''}`}>{line}</span>
          ))}
        </div>
      )}
    </div>
  );
}

interface LegendProps {
  shots: Shot[];
  legend: ShotLegend;
  hidden?: readonly ShotOutcome[];
  onToggle?: (outcome: ShotOutcome) => void;
}

/** The type entries (switches when `onToggle` is given) and the size key, as inline items. */
export function ShotTypeLegend({ shots, legend, hidden = [], onToggle }: LegendProps) {
  const names: Record<ShotOutcome, string> = {
    goal: legend.goal, on_target: legend.onTarget, off_target: legend.offTarget, blocked: legend.blocked,
  };
  const present = TYPES.filter((type) => shots.some((shot) => shot.outcome === type));
  const listed = onToggle ? present : present.filter((type) => !hidden.includes(type));
  return (
    <>
      {onToggle ? (
        <span role="group" aria-label={legend.types} className="contents">
          {listed.map((type) => {
            const on = !hidden.includes(type);
            return (
              <button
                key={type}
                type="button"
                aria-pressed={on}
                data-testid="shot-type"
                onClick={() => onToggle(type)}
                className={`inline-flex items-center gap-1 rounded-full border px-2 py-0.5 transition-colors ${
                  on ? 'border-white/15 text-bf-text' : 'border-white/10 text-bf-text opacity-40'
                }`}
              >
                <Swatch outcome={type} />
                {names[type]}
              </button>
            );
          })}
        </span>
      ) : (
        listed.map((type) => (
          <span key={type} className="inline-flex items-center gap-1 px-1">
            <Swatch outcome={type} />
            {names[type]}
          </span>
        ))
      )}
      <span className="ml-1">{legend.size}</span>
    </>
  );
}

/** The whole block: pitch over its legend (the team shot-map card). */
export default function ShotMap({ shots, label, legend, highlight, hidden = [], onToggle }: Props) {
  return (
    <figure className="space-y-1.5" data-testid="shot-map">
      <ShotPitch shots={shots} label={label} highlight={highlight} hidden={hidden} />
      <figcaption className="flex flex-wrap items-center gap-x-1.5 gap-y-1 text-[12px] text-bf-gray">
        <ShotTypeLegend shots={shots} legend={legend} hidden={hidden} onToggle={onToggle} />
      </figcaption>
    </figure>
  );
}
