/**
 * PairedBars — the difference at a glance: for each row, one horizontal bar per item on that row's own scale.
 * The caller decides which figures are fair to pair.
 *
 * Shared card block: props are data, no question logic. A block draws the strings it is given; sizes arrive as
 * numbers and only set geometry. It never reads a figure out of a string, picks wording or looks at which
 * question was asked.
 */
import MetricTitle from './MetricTitle';
import { BAR_TONE, barPercent, barScale, type BarTone } from './tones';

export interface PairedBarRow {
  key: string;
  label: string;
  unit?: string;
  items: { label: string; text: string; size: number | null; tone: BarTone }[];
}

interface Props {
  rows: PairedBarRow[];
  testId?: string;
  barTestId?: string;
}

export default function PairedBars({ rows, testId, barTestId }: Props) {
  if (rows.length === 0) return null;
  return (
    <div data-testid={testId} className="space-y-3 rounded-lg border border-white/10 bg-white/[0.04] p-2.5">
      {rows.map((row) => {
        const top = barScale(row.items.map((item) => item.size));
        return (
          <div key={row.key} data-metric={row.key} className="space-y-1.5">
            <MetricTitle label={row.label} unit={row.unit} />
            {row.items.map((item, i) => (
              <div key={i} className="grid grid-cols-[minmax(0,2fr)_minmax(0,3fr)_auto] items-center gap-2">
                <span className="truncate text-[13px] text-bf-gray">{item.label}</span>
                <span aria-hidden="true" className="h-2 overflow-hidden rounded bg-black/25">
                  <span
                    data-testid={barTestId}
                    className={`block h-full rounded ${BAR_TONE[item.tone]}`}
                    style={{ width: `${barPercent(item.size, top)}%` }}
                  />
                </span>
                <span className="text-right font-display text-[15px] leading-none tracking-tighter text-white">
                  {item.text}
                </span>
              </div>
            ))}
          </div>
        );
      })}
    </div>
  );
}
