'use client';

import { useState } from 'react';
import { ComposedFlipSet } from '@/components/intents/ComposedCard';
import { fetchComposedCard, type ComposedCardData, type ComposedSpec } from '@/lib/composed-card';
import { useLocale } from '@/lib/i18n/LocaleProvider';

function spec(club: string | null, matchSet: object, extra: object = {}): ComposedSpec {
  const subject = club == null ? { kind: 'player' } : { kind: 'team', clubs: [club] };
  return { v: 2, selection: { subject, match_set: matchSet }, ...extra };
}

const LAST_5 = { last_matches: { n: 5, of: 'all' } };

// Each preset is one answer; the last one has two cards, to see the flip set.
const PRESETS: { name: string; specs: ComposedSpec[] }[] = [
  { name: 'Map · Bournemouth, last 5', specs: [spec('Bournemouth', LAST_5)] },
  { name: 'Map · Arsenal v Newcastle', specs: [spec('Arsenal', { opponent: ['Newcastle'] })] },
  {
    name: 'Series · goals v top half',
    specs: [spec('Arsenal', { group: { name: 'top_half' } }, { computation: { metric: 'team_goals' } })],
  },
  { name: 'Ranking · points', specs: [spec(null, LAST_5, { computation: { metric: 'total_points' } })] },
  { name: 'Not available yet', specs: [spec('Arsenal', { group: { name: 'top6', basis: 'last_season_final' } })] },
  { name: 'Unknown club', specs: [spec('Arsenal', { opponent: ['Nowhere Wanderers'] })] },
  { name: 'Two cards', specs: [spec('Arsenal', LAST_5), spec('Bournemouth', LAST_5)] },
];

export default function ComposedDev() {
  const { locale } = useLocale();
  const [answer, setAnswer] = useState<{ id: number; cards: ComposedCardData[] } | null>(null);
  const [note, setNote] = useState('');

  const open = async (specs: ComposedSpec[]) => {
    setNote('…');
    try {
      const cards = await Promise.all(specs.map((s) => fetchComposedCard({ spec: s }, locale)));
      const drawn = cards.filter((card): card is ComposedCardData => card != null);
      setAnswer({ id: Date.now(), cards: drawn });
      setNote(drawn.length === 0 ? '404: FPL_COMPOSER is off on the backend.' : '');
    } catch (error) {
      setAnswer(null);
      setNote(error instanceof Error ? error.message : 'Request failed');
    }
  };

  return (
    <div className="min-h-[100dvh] bg-bf-ink px-4 py-6 text-white">
      <div className="mx-auto max-w-[480px] space-y-3">
        <div className="flex flex-wrap gap-2">
          {PRESETS.map((preset) => (
            <button
              key={preset.name}
              type="button"
              onClick={() => void open(preset.specs)}
              className="rounded-full border border-white/15 px-3 py-1.5 text-xs font-bold text-bf-text"
            >
              {preset.name}
            </button>
          ))}
        </div>
        {note !== '' && <p className="text-xs text-bf-gray">{note}</p>}
        {answer != null && answer.cards.length > 0 && <ComposedFlipSet key={answer.id} cards={answer.cards} />}
      </div>
    </div>
  );
}
