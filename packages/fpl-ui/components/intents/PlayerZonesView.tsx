'use client';

/**
 * PlayerZonesView — the «Zonas» section with its optional «shots» view, one piece for every player card.
 *
 * PlayerCard (the snapshot) and PlayerZonalCard draw it the same way. Without shots it is exactly
 * PlayerZonasSection. With shots, a pill under the section's divider switches what is ON the pitch: the zone
 * shading or his shot dots. Both views use one frame (same box, same SVG size, same place in the card) and the
 * side column reserves room for both legends, so nothing moves when switching; header, verdict, rows and stamp
 * are the section's in both views. The choice and the hidden shot types are the card's (card-view), shared with
 * the share image, which draws what was chosen with no controls.
 */
import type { PlayerSignal, PlayerZonalOutlookMeta, ShotDot } from '@/lib/types';
import PlayerZonasSection, { hasZonasSection } from './PlayerZonasSection';
import { SHOT_VIEW_H, ShotPitch, ShotTypeLegend } from '@/components/blocks/ShotMap';
import FootNote from '@/components/blocks/FootNote';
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
  const showShots = view === 'shots';
  return (
    <div className="space-y-2 border-t border-white/10 pt-2.5" data-testid="player-zones-view" data-view={view}>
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
      <PlayerZonasSection
        zonal={zonal}
        zoneLink={zoneLink}
        embedded
        shotLayer={{
          show: showShots,
          frameHeight: SHOT_VIEW_H,
          pitch: <ShotPitch shots={dots} label={t('sm.playerAria', { n: shots.length })} hidden={hidden} />,
          side: (
            <div data-testid="player-zonal-shots" className="space-y-1.5">
              <div className="flex flex-wrap items-center gap-x-1.5 gap-y-1 text-[12px] text-bf-gray">
                <ShotTypeLegend
                  shots={dots}
                  legend={legend}
                  hidden={hidden}
                  onToggle={sharedImage ? undefined : toggle}
                />
              </div>
              <FootNote lines={[t('sm.playerNote')]} />
            </div>
          ),
        }}
      />
    </div>
  );
}
