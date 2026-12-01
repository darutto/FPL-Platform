'use client';

/**
 * ComposedCard — one composed answer (composable answers): the reading row with its pills, the blocks in the
 * server's order, then its chips. A pill sends the card's spec with a `tap`; a chip sends its own spec. The
 * card is replaced where it is; a failure leaves it as it was; with the composer off (404) it draws nothing.
 * Nothing here downloads or copies the card's data: shots stay inside the drawing (StrikerAPI terms).
 *
 * FlipSet pages through the parts of one answer; ComposedFlipSet is its plain list of cards.
 */
import { useId, useRef, useState, type ReactNode } from 'react';
import {
  fetchComposedCard,
  type ComposedCardData,
  type ComposedChip,
  type ComposedReadingPart,
  type ComposedRequest,
  type ComposedSpec,
  type ComposedTap,
} from '@/lib/composed-card';
import { useSharedImage } from '@/lib/chat-ask';
import { useLocale, useT } from '@/lib/i18n/LocaleProvider';
import { CARD_ACCENT, CARD_BASE } from '@/lib/theme';
import { ComposedBlockView } from './ComposedBlocks';

const SEGMENT = 'rounded-full px-2.5 py-1 text-[12px] font-extrabold leading-tight';
const PILL = 'border border-white/15 bg-black/30 text-bf-text hover:border-white/35';
const PILL_OPEN = 'border border-bf-coral bg-bf-coral text-bf-ink';
const CHIP =
  'rounded-full border border-bf-turquoise/40 bg-bf-turquoise/10 px-3 py-1.5 text-[12px] font-extrabold leading-tight text-bf-turquoise transition-colors hover:bg-bf-turquoise/20';
const LEVEL_EMPTY = 3;

/** The reading line. A part with alternatives is a pill; without `onTap` every part is plain. */
function ReadingRow({ parts, onTap }: { parts: ComposedReadingPart[]; onTap?: (tap: ComposedTap) => void }) {
  const [open, setOpen] = useState<number | null>(null);
  const choicesId = useId();
  const openPart = open != null ? parts[open] : undefined;
  const tappable = (part: ComposedReadingPart) => onTap != null && (part.alternatives?.length ?? 0) > 0;
  const sentence = !parts.some(tappable);
  return (
    <div data-testid="composed-reading" className="space-y-2">
      <ul className={sentence ? 'text-xs leading-relaxed text-bf-gray' : 'flex flex-wrap items-center gap-1.5'}>
        {parts.map((part, i) => (
          <li
            key={`${part.key}-${i}`}
            data-kind={part.key}
            className={sentence ? 'inline [&:not(:first-child)]:before:content-["_·_"]' : undefined}
          >
            {tappable(part) ? (
              <button
                type="button"
                aria-expanded={open === i}
                aria-controls={open === i ? choicesId : undefined}
                onClick={() => setOpen(open === i ? null : i)}
                className={`${SEGMENT} inline-flex items-center gap-1 transition-colors ${open === i ? PILL_OPEN : PILL}`}
              >
                <span>{part.text}</span>
                <span aria-hidden="true" className="opacity-70">▾</span>
              </button>
            ) : (
              <span className={sentence ? undefined : `${SEGMENT} inline-block text-bf-text`}>{part.text}</span>
            )}
          </li>
        ))}
      </ul>
      {openPart != null && onTap != null && (
        <div id={choicesId} role="group" aria-label={openPart.text} className="flex flex-wrap gap-1.5">
          {openPart.alternatives?.map((alternative) => (
            <button
              key={alternative.label}
              type="button"
              onClick={() => {
                setOpen(null);
                onTap(alternative.tap);
              }}
              className={`${SEGMENT} border border-white/10 bg-white/[0.06] text-bf-gray transition-colors hover:text-bf-text`}
            >
              {alternative.label}
            </button>
          ))}
        </div>
      )}
    </div>
  );
}

function isLabelled(chip: ComposedChip): chip is { label: string; spec: ComposedSpec } {
  return typeof chip.label === 'string' && typeof chip.spec === 'object' && chip.spec !== null;
}

interface Props {
  initial: ComposedCardData;
  /** The card on screen changed (a pill or a chip): whoever keeps the answer keeps this one. */
  onCardChange?: (card: ComposedCardData) => void;
}

export default function ComposedCard({ initial, onCardChange }: Props) {
  const t = useT();
  const { locale } = useLocale();
  const sharedImage = useSharedImage();
  const [card, setCard] = useState<ComposedCardData | null>(initial);
  // One edit at a time per card, so a late answer can never overwrite a newer one.
  const inFlight = useRef(false);
  const [busy, setBusy] = useState(false);
  const [failed, setFailed] = useState(false);

  if (card == null) return null;

  const send = async (request: ComposedRequest) => {
    if (inFlight.current) return;
    inFlight.current = true;
    setBusy(true);
    setFailed(false);
    try {
      const next = await fetchComposedCard(request, locale);
      setCard(next);
      if (next != null) onCardChange?.(next);
    } catch {
      setFailed(true);
    } finally {
      inFlight.current = false;
      setBusy(false);
    }
  };

  const hasReading = card.blocks.some((block) => block.id === 'ReadingLine');
  const reading = (
    <ReadingRow
      parts={card.reading.parts}
      onTap={sharedImage ? undefined : (tap) => void send({ spec: card.spec, tap })}
    />
  );

  return (
    <div
      data-testid="composed-card"
      data-template={card.template}
      data-level={card.fallback_level}
      aria-busy={busy || undefined}
      className={`mt-3 text-sm ${CARD_BASE} ${CARD_ACCENT.gray.border}`}
    >
      <div className={`relative z-10 space-y-3 p-4${busy ? ' pointer-events-none opacity-60' : ''}`}>
        {/* A level-5 body may carry no ReadingLine block; its parts are still said. */}
        {!hasReading && card.reading.parts.length > 0 && reading}
        {card.blocks.map((block, i) =>
          block.id === 'ReadingLine' && card.reading.parts.length > 0 ? (
            <div key={`${block.id}-${i}`}>{reading}</div>
          ) : (
            <ComposedBlockView key={`${block.id}-${i}`} block={block} />
          ),
        )}

        {failed && (
          <p role="alert" className="text-[12px] text-amber-300">
            {t('query.retry')}
          </p>
        )}

        {!sharedImage && card.chips.length > 0 && (
          <div className="flex flex-wrap gap-2">
            {card.chips.map((chip, i) => (
              <button
                key={i}
                type="button"
                disabled={busy}
                data-testid="composed-chip"
                onClick={() => void send({ spec: isLabelled(chip) ? chip.spec : chip })}
                className={CHIP}
              >
                {isLabelled(chip)
                  ? chip.label
                  : t(card.fallback_level === LEVEL_EMPTY ? 'composed.chip.season' : 'composed.chip.without')}
              </button>
            ))}
          </div>
        )}
      </div>
    </div>
  );
}

/** The parts of one answer, one at a time. Each stays mounted, so its view choices survive a flip. */
export function FlipSet({ pages, page, onPage }: { pages: ReactNode[]; page: number; onPage: (page: number) => void }) {
  const t = useT();
  // The shared picture holds the page on screen and nothing to tap.
  const sharedImage = useSharedImage();
  if (pages.length === 1 || sharedImage) return <>{pages[page] ?? pages[0]}</>;
  const arrow = `${SEGMENT} ${PILL} disabled:opacity-30`;
  return (
    <div data-testid="composed-flip-set">
      {pages.map((content, i) => (
        <div key={i} hidden={i !== page}>
          {content}
        </div>
      ))}
      <div className="mt-2 flex items-center justify-center gap-3 text-[12px] text-bf-gray">
        <button
          type="button"
          aria-label={t('composed.previous')}
          disabled={page === 0}
          onClick={() => onPage(page - 1)}
          className={arrow}
        >
          ‹
        </button>
        <span data-testid="composed-page">
          {page + 1} / {pages.length}
        </span>
        <button
          type="button"
          aria-label={t('composed.next')}
          disabled={page === pages.length - 1}
          onClick={() => onPage(page + 1)}
          className={arrow}
        >
          ›
        </button>
      </div>
    </div>
  );
}

export function ComposedFlipSet({ cards }: { cards: ComposedCardData[] }) {
  const [page, setPage] = useState(0);
  const pages = cards.map((card, i) => <ComposedCard key={i} initial={card} />);
  return <FlipSet pages={pages} page={page} onPage={setPage} />;
}
