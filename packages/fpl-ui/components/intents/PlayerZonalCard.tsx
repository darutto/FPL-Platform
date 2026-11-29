/**
 * PlayerZonalCard — the card of a focused zonal question («oportunidades zonales de X»).
 *
 * Rendered when intent === 'player_zonal_outlook' and `player_zonal` is non-null: a short header
 * plus the SAME «Zonas» section PlayerCard draws (pitch, zone chips, per-match rows, verdict,
 * data stamp, profile-only mode with old data, and the closing zone link). When the answer carries
 * the player's shots, a pill switches the section for his shot map (the ShotMap block).
 */
'use client';

import type { PlayerZonalCardMeta } from '@/lib/types';
import { CARD_BASE, CARD_ACCENT, ACCENT_HEX } from '@/lib/theme';
import { FingerprintWaves } from './CardOrnaments';
import PlayerZonasSection from './PlayerZonasSection';
import ShotMap from '@/components/blocks/ShotMap';
import FootNote from '@/components/blocks/FootNote';
import ProvenanceStamp from '@/components/blocks/ProvenanceStamp';
import PillSwitcher from '@/components/chat/PillSwitcher';
import { useHiddenShotTypes, useZonalView, type ZonalView } from '@/lib/card-view';
import { useSharedImage } from '@/lib/chat-ask';
import { useShotLegend, useShots } from '@/lib/shot-legend';
import { useT } from '@/lib/i18n/LocaleProvider';

interface Props {
  data: PlayerZonalCardMeta;
}

export default function PlayerZonalCard({ data }: Props) {
  const { web_name, team_short, position, zonal, signals, shots = [] } = data;
  const t = useT();
  const legend = useShotLegend();
  const dots = useShots(shots);
  const [hidden, toggle] = useHiddenShotTypes();
  const [chosen, setView] = useZonalView();
  const sharedImage = useSharedImage();
  const view: ZonalView = shots.length > 0 ? chosen : 'zones';
  return (
    <div className={`mt-3 text-sm ${CARD_BASE} ${CARD_ACCENT.purple.border}`} data-testid="player-zonal-card">
      <FingerprintWaves color={ACCENT_HEX.purple} corner="br" />
      <div className="relative z-10 p-4 space-y-3">
        <div className="min-w-0">
          <span className="block truncate text-lg font-extrabold text-white">{web_name}</span>
          <span className="text-xs text-bf-gray">
            {team_short} · {position}
          </span>
        </div>
        {/* The share image draws what was chosen, with no control. */}
        {shots.length > 0 && !sharedImage && (
          <PillSwitcher<ZonalView>
            items={[
              { key: 'zones', label: t('pz.title') },
              { key: 'shots', label: t('sm.view') },
            ]}
            value={view}
            onChange={setView}
            label={t('sm.viewLabel')}
            className="w-fit"
          />
        )}
        {view === 'zones' ? (
          <PlayerZonasSection zonal={zonal} zoneLink={signals?.find((s) => s.kind === 'zone') ?? null} />
        ) : (
          <div className="space-y-2 border-t border-white/10 pt-2.5" data-testid="player-zonal-shots">
            <ShotMap
              shots={dots}
              frame="attack"
              label={t('sm.playerAria', { n: shots.length })}
              legend={legend}
              hidden={hidden}
              onToggle={sharedImage ? undefined : toggle}
            />
            <FootNote lines={[t('sm.playerNote')]} />
            {zonal.data_provenance && (
              <div className="[&>p]:mb-0">
                <ProvenanceStamp provenance={zonal.data_provenance} />
              </div>
            )}
          </div>
        )}
      </div>
    </div>
  );
}
