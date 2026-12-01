'use client';

/**
 * QueryAnswerV2 — a door v2 answer in the chat. Each part is its composed card, or its question with its chips;
 * several parts are a flip set. What changes on screen (a card edited by a pill or chip, the page shown) is handed
 * to the chat, which keeps it in the message: the next typed message edits the card the user is looking at.
 */
import { useRef, useState } from 'react';
import ComposedCard, { FlipSet } from './ComposedCard';
import { useQueryActions, useSharedImage } from '@/lib/chat-ask';
import { fetchComposedCard, type ComposedCardData, type ComposedSpec } from '@/lib/composed-card';
import { useLocale, useT } from '@/lib/i18n/LocaleProvider';
import { visiblePart, type QueryBlockV2, type QueryPartV2 } from '@/lib/query-v2';
import { CARD_ACCENT, CARD_BASE } from '@/lib/theme';

const CHIP =
  'rounded-full border border-bf-turquoise/40 bg-bf-turquoise/10 px-3 py-1.5 text-[12px] font-extrabold leading-tight text-bf-turquoise transition-colors hover:bg-bf-turquoise/20';
const SHELL = `mt-3 text-sm ${CARD_BASE} ${CARD_ACCENT.gray.border}`;

/** A part with no card: what it asks or cannot do. A chip's card takes its place. */
function QuestionPanel({ part, onCard }: { part: QueryPartV2; onCard: (card: ComposedCardData) => void }) {
  const t = useT();
  const { locale } = useLocale();
  const sharedImage = useSharedImage();
  const inFlight = useRef(false);
  const [failed, setFailed] = useState(false);

  const open = async (spec: ComposedSpec) => {
    if (inFlight.current) return;
    inFlight.current = true;
    setFailed(false);
    try {
      const card = await fetchComposedCard({ spec }, locale);
      if (card != null) onCard(card);
    } catch {
      setFailed(true);
    } finally {
      inFlight.current = false;
    }
  };

  return (
    <div data-testid="composed-question" data-state={part.state} className={SHELL}>
      <div className="relative z-10 space-y-3 p-4">
        {part.message != null && <p className="leading-relaxed text-bf-text">{part.message}</p>}
        {failed && (
          <p role="alert" className="text-[12px] text-amber-300">
            {t('query.retry')}
          </p>
        )}
        {!sharedImage && part.chips.length > 0 && (
          <div className="flex flex-wrap gap-2">
            {part.chips.map((chip) => (
              <button key={chip.label} type="button" onClick={() => void open(chip.spec)} className={CHIP}>
                {chip.label}
              </button>
            ))}
          </div>
        )}
      </div>
    </div>
  );
}

export default function QueryAnswerV2({ data }: { data: QueryBlockV2 }) {
  const t = useT();
  const actions = useQueryActions();
  const sharedImage = useSharedImage();
  const [page, setPage] = useState(() => visiblePart(data));
  // Read when a card arrives, which may be after later renders: it must name the answer as it is then.
  const latest = useRef(data);
  latest.current = data;

  const setCard = (index: number, card: ComposedCardData) => actions?.updatePart?.(latest.current, index, card);
  const pages = data.parts.map((part, i) =>
    part.card != null ? (
      <ComposedCard key={i} initial={part.card} onCardChange={(card) => setCard(i, card)} />
    ) : (
      <QuestionPanel key={i} part={part} onCard={(card) => setCard(i, card)} />
    ),
  );
  const unused = [...data.unread, ...data.context_ignored].filter(Boolean);

  return (
    <div data-testid="query-answer-v2">
      {pages.length > 0 ? (
        <FlipSet
          pages={pages}
          page={page}
          onPage={(next) => {
            setPage(next);
            actions?.showPart?.(latest.current, next);
          }}
        />
      ) : (
        <div className={SHELL}>
          <p className="relative z-10 p-4 leading-relaxed text-bf-text">{data.message}</p>
        </div>
      )}
      {!sharedImage && unused.length > 0 && (
        <p data-testid="query-unused" className="mt-1.5 truncate px-4 pb-2 text-[12px] text-bf-gray" title={unused.join(' · ')}>
          {t('composed.unused')}: {unused.join(' · ')}
        </p>
      )}
    </div>
  );
}
