/**
 * TeamShotMapCard — one club's shots in the stored data (shot_map.py). Rendered for intent 'team_shot_map'.
 *
 * The standard layout and question-specific layouts draw from the same block renderers.
 */
import { Fragment, type ReactNode } from 'react';
import ShotMap from '@/components/blocks/ShotMap';
import StatGrid from '@/components/blocks/StatGrid';
import MetricTitle from '@/components/blocks/MetricTitle';
import MatchBars from '@/components/blocks/MatchBars';
import FootNote from '@/components/blocks/FootNote';
import ProvenanceStamp from '@/components/blocks/ProvenanceStamp';
import { barScale } from '@/components/blocks/tones';
import type { MatchScope, ShotCardBlock, TeamShotMapBody } from '@/lib/types';
import { ACCENT_HEX, CARD_ACCENT, CARD_BASE } from '@/lib/theme';
import { useT } from '@/lib/i18n/LocaleProvider';
import { useShotLegend } from '@/lib/shot-legend';
import { FingerprintWaves } from './CardOrnaments';

const ACCENT = 'turquoise' as const;
const TEMPLATE: ShotCardBlock[] = ['totals', 'shot_map', 'match_bars'];

function ScopeLabel({ scope }: { scope: MatchScope }) {
  const t = useT();
  const parts: string[] = [];
  function range(from?: string, to?: string) {
    if (from && to) parts.push(from === to ? from : t('sm.scope.range', { from, to }));
    else if (from) parts.push(t('sm.scope.from', { value: from }));
    else if (to) parts.push(t('sm.scope.to', { value: to }));
  }
  if (scope.opponents?.length) parts.push(t('sm.scope.opponents', { clubs: scope.opponents.join(', ') }));
  range(scope.gw_from ? `GW${scope.gw_from}` : undefined, scope.gw_to ? `GW${scope.gw_to}` : undefined);
  range(scope.date_from, scope.date_to);
  if (scope.last_matches) parts.push(scope.last_matches === 1 ? t('sm.scope.lastMatch') : t('sm.scope.lastMatches', { n: scope.last_matches }));
  if (scope.last_gameweeks) parts.push(scope.last_gameweeks === 1 ? t('sm.scope.lastGameweek') : t('sm.scope.lastGameweeks', { n: scope.last_gameweeks }));
  if (scope.venue) parts.push(t(scope.venue === 'home' ? 'sm.scope.home' : 'sm.scope.away'));
  return <p className="text-xs text-bf-gray">{parts.join(' · ')}</p>;
}

export default function TeamShotMapCard({ data }: { data: TeamShotMapBody }) {
  const t = useT();
  const legend = useShotLegend();
  const { team, shots, totals, matches, data_provenance: provenance } = data;
  const xg = totals.xg.toFixed(2);
  // One scale for both strips, so a match's goals and xG compare by height.
  const scaleMax = barScale(matches.flatMap((m) => [m.goals, m.xg]));
  const strips = [
    { title: t('sm.goals'), tone: 'cyan' as const, size: (i: number) => matches[i].goals, text: (i: number) => String(matches[i].goals) },
    { title: t('sm.xg'), tone: 'gray' as const, size: (i: number) => matches[i].xg, text: (i: number) => matches[i].xg.toFixed(2) },
  ];

  const renderBlock: Record<ShotCardBlock, () => ReactNode> = {
    totals: () => (
        <StatGrid
          columns={3}
          stats={[
            { label: t('sm.goals'), value: String(totals.goals) },
            { label: t('sm.xg'), value: xg },
            { label: t('sm.shots'), value: String(totals.shots) },
          ]}
        />
    ),
    shot_map: () => (
        <ShotMap
          shots={shots}
          frame="attack"
          label={t('sm.aria', { shots: totals.shots, goals: totals.goals, xg })}
          legend={legend}
        />
    ),
    match_bars: () => matches.length > 0 && (
          <div className="space-y-2 border-t border-white/10 pt-2.5" data-testid="team-shot-map-matches">
            {strips.map((strip) => (
              <div key={strip.title} className="space-y-1">
                <MetricTitle label={strip.title} unit={t('sm.perMatch')} />
                <MatchBars
                  label={`${strip.title} · ${t('sm.perMatch')}`}
                  scaleMax={scaleMax}
                  tone={strip.tone}
                  points={matches.map((m, i) => ({
                    label: m.opponent_short,
                    text: strip.text(i),
                    size: strip.size(i),
                  }))}
                />
              </div>
            ))}
          </div>
    ),
  };

  return (
    <div className={`mt-3 text-sm ${CARD_BASE} ${CARD_ACCENT[ACCENT].border}`} data-testid="team-shot-map-card">
      <FingerprintWaves color={ACCENT_HEX[ACCENT]} corner="br" />
      <div className="relative z-10 space-y-3 p-4">
        <div className="min-w-0">
          <span className="block truncate text-lg font-extrabold text-white">{team.name}</span>
          <span className="text-xs text-bf-gray">{t('sm.title')}</span>
          {data.scope && <ScopeLabel scope={data.scope} />}
        </div>
        {(data.blocks ?? TEMPLATE).map((block) => <Fragment key={block}>{renderBlock[block]?.()}</Fragment>)}
        <FootNote lines={[t('sm.note', { penalties: totals.penalties })]} />

        {provenance && (
          <div className="[&>p]:mb-0">
            <ProvenanceStamp provenance={provenance} />
          </div>
        )}
      </div>
    </div>
  );
}
