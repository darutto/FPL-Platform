/**
 * MatchBars — one small bar per match: the value above, the bar, the match label below. Columns are equal. A
 * point may carry a shorter text for its narrow column; the full one is then its tooltip (a card that needs it
 * on a phone writes it out too). A missing size is a gap, never a zero.
 *
 * Shared card block: props are data, no question logic. A block draws the strings it is given; sizes arrive as
 * numbers and only set geometry. It never reads a figure out of a string, picks wording or looks at which
 * question was asked.
 */
import { BAR_TONE, barPercent, type BarTone } from './tones';

export interface MatchBarPoint {
  label: string;
  text: string;
  size: number | null;
  /** Drawn instead of `text` when the column is too narrow for it. */
  shortText?: string;
  /** A second, gray line under the label. */
  sublabel?: string;
  /** The match's coverage state; one with nothing to count yet is drawn faded. */
  status?: string;
}

interface Props {
  /** Names the list for screen readers. */
  label: string;
  points: MatchBarPoint[];
  /** The size of a full bar; pass the same one to charts that must compare. */
  scaleMax: number;
  tone: BarTone;
}

export default function MatchBars({ label, points, scaleMax, tone }: Props) {
  return (
    <ul aria-label={label} className="grid grid-cols-[repeat(auto-fill,minmax(2.25rem,1fr))] gap-1">
      {points.map((point, i) => (
        <li
          key={i}
          title={point.shortText != null ? `${point.label}: ${point.text}` : undefined}
          data-status={point.status}
          className={`flex flex-col items-center gap-1${
            point.status === 'missing' || point.status === 'pending' ? ' opacity-50' : ''
          }`}
        >
          <span className="whitespace-nowrap font-display text-[12px] leading-none tracking-tighter text-white">
            {point.shortText ?? point.text}
          </span>
          <span aria-hidden="true" className="flex h-6 w-full items-end justify-center border-b border-white/15">
            <span
              className={`block w-3 rounded-t-sm ${BAR_TONE[tone]}`}
              style={{ height: `${barPercent(point.size, scaleMax)}%` }}
            />
          </span>
          <span className="text-[12px] font-bold uppercase leading-none text-bf-gray">{point.label}</span>
          {point.sublabel != null && (
            <span className="text-[11px] leading-none text-bf-gray/70">{point.sublabel}</span>
          )}
        </li>
      ))}
    </ul>
  );
}
