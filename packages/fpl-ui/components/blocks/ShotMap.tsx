/**
 * ShotMap — one dot per shot on the half pitch: area follows xG, colour says goal / on target / other.
 *
 * Shared by club and player cards. The legend also toggles the visible layers.
 *
 * `frame="attack"`: the shooter faces the goal at the top and the shooter's left is the viewer's left, the
 * frame of every zone view. Coordinates are the shot store's: x grows toward the goal, y toward the
 * shooter's LEFT (so a high y is drawn on the left).
 */
'use client';

import { useState } from 'react';
import { useSharedImage } from '@/lib/chat-ask';
import { useShotLayers } from '@/lib/card-view';
import { ACCENT_HEX } from '@/lib/theme';
import type { ShotDot, ShotOutcome } from '@/lib/types';
import { PitchLines } from '@/components/intents/PitchGeometry';

export interface Shot extends ShotDot {
  label?: string;
}

interface Props {
  shots: Shot[];
  frame: 'attack';
  /** Names the drawing for screen readers. */
  label: string;
  legend: { goal: string; onTarget: string; other: string; size: string; filters?: string; empty?: string };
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
  goal: { fill: ACCENT_HEX.turquoise, fillOpacity: 0.95, stroke: ACCENT_HEX.turquoise },
  on_target: { fill: ACCENT_HEX.gold, fillOpacity: 0.6, stroke: ACCENT_HEX.gold },
  other: { fill: ACCENT_HEX.gray, fillOpacity: 0.12, stroke: ACCENT_HEX.gray },
};
/** Drawing order: goals on top. */
const ORDER: ShotOutcome[] = ['other', 'on_target', 'goal'];

export default function ShotMap({ shots, label, legend, highlight }: Props) {
  const sharedImage = useSharedImage();
  const [hidden, setHidden] = useShotLayers();
  const [hovered, setHovered] = useState<number | null>(null);
  const [focused, setFocused] = useState<number | null>(null);
  const names: Record<ShotOutcome, string> = { goal: legend.goal, on_target: legend.onTarget, other: legend.other };
  const drawn = shots
    .map((shot, index) => ({
      shot,
      index,
      text: shot.label ?? (shot.outcome === 'other' ? null : `${names[shot.outcome]} · ${shot.xg.toFixed(2)} xG`),
    }))
    .filter(({ shot }) => !hidden.includes(shot.outcome))
    .sort((a, b) => ORDER.indexOf(a.shot.outcome) - ORDER.indexOf(b.shot.outcome));
  const active = sharedImage ? undefined : drawn.find(({ index }) => index === (hovered ?? focused));
  const point = active && shotPoint(active.shot.x, active.shot.y);

  function toggle(outcome: ShotOutcome) {
    setHovered(null);
    setFocused(null);
    setHidden((current) => current.includes(outcome) ? current.filter((value) => value !== outcome) : [...current, outcome]);
  }

  return (
    <figure className="space-y-1.5" data-testid="shot-map">
      <div className="relative" onKeyDown={(event) => {
        if (event.key === 'Escape') {
          setHovered(null);
          setFocused(null);
        }
      }}>
        <svg viewBox={`0 0 ${VIEW_W} ${VIEW_H}`} className="block h-auto w-full" role="img" aria-label={label}>
          {/* the edge-of-box band, as on the player zones pitch */}
          <rect x="30" y="176" width="300" height="130" fill="none" stroke="rgba(255,255,255,.10)" strokeWidth="1.5" strokeDasharray="4 5" />
          <PitchLines />
          {drawn.map(({ shot, index, text }) => {
            const interactive = Boolean(text) && !sharedImage;
            return <circle
              key={index}
              data-testid="shot-dot"
              data-outcome={shot.outcome}
              {...shotPoint(shot.x, shot.y)}
              r={shotRadius(shot.xg)}
              {...STYLE[shot.outcome]}
              strokeWidth={1.2}
              opacity={highlight == null || highlight.includes(index) ? 1 : 0.2}
              tabIndex={interactive ? 0 : undefined}
              aria-label={interactive ? text ?? undefined : undefined}
              className={interactive ? 'cursor-help' : undefined}
              onMouseEnter={interactive ? () => setHovered(index) : undefined}
              onMouseLeave={interactive ? () => setHovered(null) : undefined}
              onFocus={interactive ? () => setFocused(index) : undefined}
              onBlur={interactive ? () => setFocused(null) : undefined}
            />;
          })}
        </svg>
        {active?.text && point && (
          <div role="tooltip" className="pointer-events-none absolute z-10 max-w-[90%] rounded bg-bf-surface px-2 py-1 text-xs text-white shadow-lg"
            style={{ left: `${Math.min(80, Math.max(20, point.cx / VIEW_W * 100))}%`, top: `${point.cy / VIEW_H * 100}%`,
              transform: `translate(-50%, ${point.cy < 60 ? '8px' : 'calc(-100% - 8px)'})` }}>
            {active.text}
          </div>
        )}
        {drawn.length === 0 && legend.empty && (
          <div className="pointer-events-none absolute inset-0 grid place-items-center text-xs text-bf-gray" role="status">
            <span className="rounded bg-bf-surface px-2 py-1">{legend.empty}</span>
          </div>
        )}
      </div>
      <figcaption className="flex flex-wrap items-center gap-2 text-[12px] text-bf-gray">
        <div className="flex flex-wrap gap-1.5" role={sharedImage ? undefined : 'group'} aria-label={legend.filters}>
          {[...ORDER].reverse().map((outcome) => {
            const item = <>
              <svg aria-hidden="true" viewBox="0 0 10 10" className="h-2.5 w-2.5">
                <circle cx="5" cy="5" r="4" {...STYLE[outcome]} strokeWidth={1.2} />
              </svg>
              {names[outcome]}
            </>;
            const visible = !hidden.includes(outcome);
            return sharedImage ? (
              visible && <span key={outcome} className="inline-flex items-center gap-1">{item}</span>
            ) : (
              <button key={outcome} type="button" aria-pressed={visible} onClick={() => toggle(outcome)}
                className={`inline-flex min-h-7 items-center gap-1 rounded-full border px-2 focus-visible:outline focus-visible:outline-bf-turquoise ${
                  visible ? 'border-white/20 text-white' : 'border-white/10 text-bf-gray line-through'
                }`}>
                {item}
              </button>
            );
          })}
        </div>
        <span>{legend.size}</span>
      </figcaption>
    </figure>
  );
}
