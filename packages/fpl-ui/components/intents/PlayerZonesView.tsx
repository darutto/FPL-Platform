'use client';

/**
 * PlayerZonesView — the «Zonas» section with its optional «shots» view, one piece for every player card.
 *
 * PlayerCard (the snapshot) and PlayerZonalCard draw it the same way. Without shots it is exactly
 * PlayerZonasSection. With shots, a pill under the section's divider switches the section for his shot map
 * (the ShotMap block). The choice and the hidden shot types are the card's (card-view), shared with the share
 * image, which draws what was chosen with no controls.
 */
import type { PlayerSignal, PlayerZonalOutlookMeta, ShotDot } from '@/lib/types';
import PlayerZonasSection, { hasZonasSection } from './PlayerZonasSection';
import ShotMap from '@/components/blocks/ShotMap';
import FootNote from '@/components/blocks/FootNote';
import ProvenanceStamp from '@/components/blocks/ProvenanceStamp';
import PillSwitcher from '@/components/chat/PillSwitcher';
import { useHiddenShotTypes, useZonalView, type ZonalView } from '@/lib/card-view';
import { useSharedImage } from '@/lib/chat-ask';
import { useShotLegend, useShots } from '@/lib/shot-legend';
import { useT } from '@/lib/i18n/LocaleProvider';

interface Props {
  zonal: PlayerZonalOutlookMeta;
  zoneLink?: PlayerSignal | null;
  /** His stored shots; empty or absent = the section alone, no switch. */
  shots?: ShotDot[];
}

export default function PlayerZonesView({ zonal, zoneLink = null, shots = [] }: Props) {
  const t = useT();
  const legend = useShotLegend();
  const dots = useShots(shots);
  const [hidden, toggle] = useHiddenShotTypes();
  const [view, setView] = useZonalView();
  const sharedImage = useSharedImage();

  if (shots.length === 0 || !hasZonasSection(zonal)) {
    return <PlayerZonasSection zonal={zonal} zoneLink={zoneLink} />;
  }
  return (
    <div className="space-y-2 border-t border-white/10 pt-2.5" data-testid="player-zones-view">
      {/* The share image draws what was chosen, with no control. */}
      {!sharedImage && (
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
        <PlayerZonasSection zonal={zonal} zoneLink={zoneLink} embedded />
      ) : (
        <div className="space-y-2" data-testid="player-zonal-shots">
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
  );
}
