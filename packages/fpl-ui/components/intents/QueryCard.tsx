'use client';

/**
 * QueryCard — one `query` answer: the reading row first, then what the state carries.
 *
 * The reading line, the table cells, the comparison figures, the notes, the message and the chips are all the
 * server's words and numbers: nothing is computed, reformatted or added here beyond the field labels. The
 * table and the comparison are drawn only on a complete answer, so a refusal never shows an empty table.
 * A state this card does not know never reaches it (lib/intent-renderer.ts shows the text alone).
 */
import FootNote from '@/components/blocks/FootNote';
import HeroStat from '@/components/blocks/HeroStat';
import { useRef, useState } from 'react';
import MatchBars from '@/components/blocks/MatchBars';
import MetricTitle from '@/components/blocks/MetricTitle';
import PairedBars from '@/components/blocks/PairedBars';
import { barScale } from '@/components/blocks/tones';
import type { QueryBlock, QueryCardChange, QueryComparison, QueryComparisonMetric } from '@/lib/types';
import { ACCENT_HEX, CARD_ACCENT, CARD_BASE } from '@/lib/theme';
import { FingerprintWaves } from './CardOrnaments';
import { useQueryActions } from '@/lib/chat-ask';
import { useT } from '@/lib/i18n/LocaleProvider';
import CardTable from './CardTable';
import QueryReadingRow from './QueryReadingRow';

const SET_PARTS = ['match_set', 'compare_to'];

const CHIP = 'rounded-full border px-3 py-1.5 text-[12px] font-extrabold leading-tight transition-colors';

export default function QueryCard({ data }: { data: QueryBlock }) {
  const actions = useQueryActions();
  const t = useT();
  const complete = data.state === 'complete';
  const comparison = complete && data.comparison != null;
  const showNotThis = actions != null && data.spec != null && data.reading != null;
  // One edit at a time per card, so a late answer can never overwrite a newer one. Other cards stay free.
  const inFlight = useRef(false);
  const [busy, setBusy] = useState(false);
  const [failed, setFailed] = useState(false);
  const edit = async (change: QueryCardChange) => {
    if (actions == null || inFlight.current) return;
    inFlight.current = true;
    setBusy(true);
    setFailed(false);
    try {
      await actions.edit(data, change);
    } catch {
      setFailed(true);
    } finally {
      inFlight.current = false;
      setBusy(false);
    }
  };
  const spec = data.spec;

  return (
    <div
      data-testid="query-card"
      data-state={data.state}
      aria-busy={busy || undefined}
      className={`mt-3 text-sm ${CARD_BASE} ${comparison ? CARD_ACCENT.cyan.border : CARD_ACCENT.gray.border}`}
    >
      {comparison && <FingerprintWaves color={ACCENT_HEX.cyan} corner="br" />}
      <div className={`relative z-10 space-y-3 p-4${busy ? ' pointer-events-none opacity-60' : ''}`}>
        {comparison && (
          <span className="block text-xs font-extrabold uppercase tracking-wide text-bf-cyan">{t('cmp.label')}</span>
        )}
        {data.reading != null && (
          <QueryReadingRow
            // The column headings already say each set and its gameweeks.
            reading={
              comparison
                ? { ...data.reading, parts: data.reading.parts.filter((p) => !SET_PARTS.includes(p.kind)) }
                : data.reading
            }
            changed={data.changed_parts}
            onPick={
              actions && spec != null
                ? (_spec, _part, alternative) => {
                    if (alternative.tap) void edit({ spec, tap: alternative.tap });
                  }
                : undefined
            }
          />
        )}

        {data.message != null && data.message !== '' && (
          <p className="whitespace-pre-line leading-relaxed text-bf-text">{data.message}</p>
        )}

        {complete && data.table != null && <CardTable columns={data.table.columns} rows={data.table.rows} />}
        {complete && data.comparison != null && <Comparison data={data.comparison} />}

        {data.notes.length > 0 && (
          <ul data-testid="query-notes" className="space-y-1 border-t border-white/10 pt-2 text-[12px] text-bf-gray">
            {data.notes.map((note, i) => (
              <li key={i}>{note}</li>
            ))}
          </ul>
        )}

        {/* The unchecked-totals line stays in the app; a shared image leaves it out. */}
        <FootNote lines={[data.footnote]} hideInShare testId="query-footnote" />

        {failed && (
          <p role="alert" className="text-[12px] text-amber-300">
            {t('query.retry')}
          </p>
        )}

        {actions != null && (data.chips.length > 0 || showNotThis) && (
          <div className="flex flex-wrap gap-2">
            {data.chips.map((chip) => (
              <button
                key={chip.label}
                type="button"
                disabled={busy}
                onClick={() => void edit({ spec: chip.spec })}
                className={`${CHIP} border-bf-turquoise/40 bg-bf-turquoise/10 text-bf-turquoise hover:bg-bf-turquoise/20`}
              >
                {chip.label}
              </button>
            ))}
            {showNotThis && (
              <button
                type="button"
                onClick={actions.correct}
                className={`${CHIP} border-white/10 text-bf-gray hover:text-bf-text`}
              >
                {t('query.notThis')}
              </button>
            )}
          </div>
        )}
      </div>
    </div>
  );
}

// The two sets, told apart without judging either.
const SIDE_TONE = ['cyan', 'gray'] as const;

/**
 * The two sets of matches side by side, in the order asked: [match_set, compare_to]. Each column is
 * ComparisonCard's option column (no winner tint: the card names none). Inside, one block per statistic: its
 * name and unit, GenericCard's hero number, the other figure, and a small bar per match under its gameweek.
 */
function Comparison({ data }: { data: QueryComparison }) {
  const t = useT();
  return (
    <div role="group" aria-label={data.metric_header} className="space-y-2.5">
      <PairedBars
        testId="query-bars"
        barTestId="query-bar"
        // Only per-match figures are paired: a count over sets of different sizes would compare nothing.
        rows={data.metrics
          .filter((metric) => metric.headline === 'per_match')
          .map((metric) => ({
            key: metric.key,
            label: metric.label,
            unit: t('query.perMatch'),
            items: metric.sides.map((side, i) => ({
              label: data.sides[i].title,
              text: side.value_text,
              size: side.size,
              tone: SIDE_TONE[i],
            })),
          }))}
      />
      <div className="grid grid-cols-2 gap-2.5">
        {data.sides.map((side, i) => (
          <section
            key={i}
            data-testid="query-side"
            aria-label={side.title}
            className="flex min-w-0 flex-col gap-3 rounded-lg border border-white/10 bg-white/[0.04] p-2.5"
          >
            <div>
              <h3 className="font-extrabold leading-snug text-white">{side.title}</h3>
              <p className="text-[12px] text-bf-gray">{side.detail}</p>
            </div>
            {data.metrics.map((metric) => (
              <MetricBlock key={metric.key} metric={metric} side={i} />
            ))}
            <p className="mt-auto text-[12px] text-bf-gray/70">{side.venue_text}</p>
          </section>
        ))}
      </div>
    </div>
  );
}

function MetricBlock({ metric, side }: { metric: QueryComparisonMetric; side: number }) {
  const t = useT();
  const figures = metric.sides[side];
  const perMatch = metric.headline === 'per_match';
  // The headline is one of the two figures; only the other one goes under it.
  const [otherLabel, other] = perMatch
    ? [t('query.total'), figures.total_text]
    : [t('query.perMatch'), figures.per_match_text];
  // One scale for both columns, so a bar means the same on each side.
  const top = barScale(metric.sides.flatMap((s) => s.series.map((match) => match.size)));
  const ranges = figures.series.filter((match) => match.short_text != null);
  return (
    <div data-testid="query-metric" data-metric={metric.key} className="space-y-1.5 border-t border-white/10 pt-2">
      <MetricTitle label={metric.label} unit={perMatch ? t('query.perMatch') : t('query.total')} />
      <HeroStat
        size="medium"
        value={figures.value_text}
        toneClass="text-white"
        secondary={other != null ? { label: otherLabel, value: other } : null}
      />
      <MatchBars
        label={metric.label}
        scaleMax={top}
        tone={SIDE_TONE[side]}
        points={figures.series.map((match) => ({
          label: match.label,
          text: match.value_text,
          size: match.size,
          shortText: match.short_text,
        }))}
      />
      {/* A tooltip does not exist on a phone, so each range is also written out. */}
      {ranges.length > 0 && (
        <p data-testid="query-ranges" className="text-[12px] leading-snug text-bf-gray/70">
          ≈ {t('query.midpoint')}: {ranges.map((match) => `${match.label} ${match.value_text}`).join(' · ')}
        </p>
      )}
    </div>
  );
}
