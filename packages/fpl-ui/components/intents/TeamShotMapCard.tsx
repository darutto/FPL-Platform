/**
 * TeamShotMapCard — one club's shots in the stored data (shot_map.py). Rendered for intent 'team_shot_map'.
 *
 * Look: nothing here is its own style. Shell and header follow TeamCard; the figures, the strip and the footer
 * are the shared blocks. The shots appear only as dots; a dot's words show on hover / tap. The type switches
 * only hide dots: the figures above and the strips below never change.
 */
import ShotMap from '@/components/blocks/ShotMap';
import StatGrid from '@/components/blocks/StatGrid';
import MetricTitle from '@/components/blocks/MetricTitle';
import MatchBars from '@/components/blocks/MatchBars';
import FootNote from '@/components/blocks/FootNote';
import ProvenanceStamp from '@/components/blocks/ProvenanceStamp';
import { barScale } from '@/components/blocks/tones';
import type { TeamShotMapBody } from '@/lib/types';
import { ACCENT_HEX, CARD_ACCENT, CARD_BASE } from '@/lib/theme';
import { useT } from '@/lib/i18n/LocaleProvider';
import { useShotLegend, useShots } from '@/lib/shot-legend';
import { useHiddenShotTypes } from '@/lib/card-view';
import { useSharedImage } from '@/lib/chat-ask';
import { FingerprintWaves } from './CardOrnaments';

const ACCENT = 'turquoise' as const;

export default function TeamShotMapCard({ data }: { data: TeamShotMapBody }) {
  const t = useT();
  const legend = useShotLegend();
  const { team, shots, totals, matches, data_provenance: provenance } = data;
  const dots = useShots(shots);
  const [hidden, toggle] = useHiddenShotTypes();
  const sharedImage = useSharedImage();
  const xg = totals.xg.toFixed(2);
  // One scale for both strips, so a match's goals and xG compare by height.
  const scaleMax = barScale(matches.flatMap((m) => [m.goals, m.xg]));
  const strips = [
    { title: t('sm.goals'), tone: 'cyan' as const, size: (i: number) => matches[i].goals, text: (i: number) => String(matches[i].goals) },
    { title: t('sm.xg'), tone: 'gray' as const, size: (i: number) => matches[i].xg, text: (i: number) => matches[i].xg.toFixed(2) },
  ];

  return (
    <div className={`mt-3 text-sm ${CARD_BASE} ${CARD_ACCENT[ACCENT].border}`} data-testid="team-shot-map-card">
      <FingerprintWaves color={ACCENT_HEX[ACCENT]} corner="br" />
      <div className="relative z-10 space-y-3 p-4">
        <div className="min-w-0">
          <span className="block truncate text-lg font-extrabold text-white">{team.name}</span>
          <span className="text-xs text-bf-gray">{t('sm.title')}</span>
        </div>

        <StatGrid
          columns={3}
          stats={[
            { label: t('sm.goals'), value: String(totals.goals) },
            { label: t('sm.xg'), value: xg },
            { label: t('sm.shots'), value: String(totals.shots) },
          ]}
        />

        <ShotMap
          shots={dots}
          frame="attack"
          label={t('sm.aria', { shots: totals.shots, goals: totals.goals, xg })}
          legend={legend}
          hidden={hidden}
          onToggle={sharedImage ? undefined : toggle}
        />

        {matches.length > 0 && (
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
        )}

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
