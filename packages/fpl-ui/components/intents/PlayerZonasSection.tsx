/**
 * PlayerZonasSection — the «Zonas» section of PlayerCard (Bloque 10).
 *
 * Rendered only when the snapshot carries a `zonal` block (the backend
 * omits it when it cannot prove the player's identity or has no pending
 * match). Shows where the player generates his xG and how the PENDING
 * matches of its window (3 gameweeks on the player card) line up with it.
 * PlayerZonalCard draws this same section for a focused zonal question.
 *
 * Units: `share` / `player_share` arrive as 0–1 fractions; `sharePercent`
 * converts them here, once, for display. Chips are not renormalised — they
 * need not sum to 100 % (shots outside every zone count toward the total
 * only).
 *
 * Colour: favorable → turquoise, neutral → grey, no_data → plain text
 * («Sin datos del rival»; never rendered as neutral). Framing is opportunity
 * only. The season stamp is the same component the zonal card uses.
 *
 * The section closes with the team zonal question for the nearest favourable
 * rival («Quién del BHA explota al HUL ›», Leo 2026-11-13) when a row is a
 * favourable matchup and the answer has a chat to send it to.
 */
import type { ReactNode } from 'react';
import type { PlayerSignal, PlayerZonalFixture, PlayerZonalOutlookMeta } from '@/lib/types';
import { useChatAsk } from '@/lib/chat-ask';
import { SignalPill } from './PlayerSignals';
import {
  LEVEL_PILL_CLASS,
  sharePercent,
  zoneChipLabelFor,
} from '@/lib/defensive-zones';
import ProvenanceStamp from '@/components/blocks/ProvenanceStamp';
import { formatVenue } from './FixtureRunTable';
import PlayerZonesPitch, { hasPlaceableZones } from './PlayerZonesPitch';
import { useLocale, useT } from '@/lib/i18n/LocaleProvider';
import { gwLabel, gwRange } from '@/lib/fixture-outlook-format';

interface Props {
  zonal: PlayerZonalOutlookMeta;
  /** The team zonal question for the nearest favourable rival (player_signals.zone_signal); absent = no link. */
  zoneLink?: PlayerSignal | null;
  /** Inside PlayerZonesView, which draws the divider above its switch. */
  embedded?: boolean;
  /**
   * The shots view's layers (PlayerZonesView). Present = one frame for both views: the pitch box always drawn at
   * `frameHeight`, and the side column holding both contents in one cell (the hidden one invisible), so switching
   * changes only what is on the pitch and beside it; header, verdict, rows and stamp stay where they are.
   */
  shotLayer?: { show: boolean; pitch: ReactNode; side: ReactNode; frameHeight: number };
}

/** Whether the section draws at all: data too old for matchup claims comes as the profile only (no rows, no verdict). */
export function hasZonasSection(zonal: PlayerZonalOutlookMeta): boolean {
  return zonal.zones.length > 0 && (zonal.fixtures.length > 0 || zonal.verdict_kind === 'profile');
}

export default function PlayerZonasSection({ zonal, zoneLink = null, embedded = false, shotLayer }: Props) {
  const t = useT();
  const { locale } = useLocale();
  const ask = useChatAsk();
  // Only where a row is a favourable matchup, and only with a chat to send to (not on a shared answer).
  const link =
    ask != null && zoneLink?.kind === 'zone' && zoneLink.label && zoneLink.send_text &&
    zonal.fixtures.some((f) => f.status === 'favorable')
      ? zoneLink
      : null;
  const profileOnly = zonal.fixtures.length === 0;
  if (!hasZonasSection(zonal)) return null;
  const { gw_from, gw_to } = zonal;
  const hasPitch = hasPlaceableZones(zonal.zones);
  const range = gw_from === gw_to ? gwLabel(gw_from, locale) : gwRange(gw_from, gw_to, locale);

  return (
    <section
      data-testid="player-zonas"
      data-verdict-kind={zonal.verdict_kind}
      className={embedded ? 'space-y-2' : 'space-y-2 border-t border-white/10 pt-2.5'}
    >
      <div className="flex flex-wrap items-baseline justify-between gap-x-2">
        <h3 className="text-[10px] font-extrabold uppercase tracking-wider text-bf-gray">{t('pz.title')}</h3>
        {!profileOnly && (
          <span className="text-[10px] text-bf-gray">
            {gw_from === gw_to
              ? t('pz.windowOne', { range })
              : t('pz.window', { n: gw_to - gw_from + 1, range })}
          </span>
        )}
      </div>

      {zonal.verdict && (
      <p
        data-testid="player-zonas-verdict"
        className={`text-xs leading-snug ${
          zonal.verdict_kind === 'favorable'
            ? 'text-bf-turquoise'
            : zonal.verdict_kind === 'no_data'
              ? 'text-bf-gray'
              : 'text-bf-text/80'
        }`}
      >
        {zonal.verdict}
      </p>
      )}

      <div className="flex flex-col gap-3 min-[481px]:flex-row min-[481px]:items-start">
        {(hasPitch || shotLayer) && (
          <div className="w-full min-[481px]:w-[220px] min-[481px]:flex-shrink-0" data-testid="player-zonas-pitch-wrap">
            {shotLayer?.show ? (
              shotLayer.pitch
            ) : (
              <PlayerZonesPitch
                zones={zonal.zones}
                fixtures={zonal.fixtures}
                viewHeight={shotLayer?.frameHeight}
                allowEmpty={shotLayer != null}
              />
            )}
          </div>
        )}
        <div className="grid min-w-0 flex-1" data-testid="player-zonas-side">
        {shotLayer && (
          <div
            className={`col-start-1 row-start-1 space-y-1.5 ${shotLayer.show ? '' : 'invisible'}`}
            aria-hidden={!shotLayer.show}
            data-testid="player-zonas-side-shots"
          >
            {shotLayer.side}
          </div>
        )}
        <div
          className={`min-w-0 space-y-1.5 ${shotLayer ? `col-start-1 row-start-1 ${shotLayer.show ? 'invisible' : ''}` : ''}`}
          aria-hidden={shotLayer?.show || undefined}
          data-testid="player-zonas-side-zones"
        >
          <div className="flex flex-wrap gap-1.5" data-testid="player-zonas-chips">
            {zonal.zones.map((z) => (
              <span
                key={z.zone}
                className="rounded-full border border-white/10 bg-white/[0.04] px-2 py-0.5 text-[10px] font-bold text-white"
              >
                {t('pz.chip', { zone: zoneChipLabelFor(z.zone, locale), pct: sharePercent(z.share) })}
              </span>
            ))}
          </div>
          {zonal.fixtures.some((f) => f.status === 'favorable') && (
            <p data-testid="player-zonas-legend" className="text-[10px] leading-snug text-bf-gray">
              {t('pz.legend')}
            </p>
          )}
        </div>
        </div>
      </div>

      {!profileOnly && (
        <ul className="space-y-1" data-testid="player-zonas-rows">
          {zonal.fixtures.map((f) => (
            <ZonasRow key={`${f.fixture_id ?? 'x'}-${f.gameweek}-${f.opponent_short}`} fixture={f} />
          ))}
        </ul>
      )}

      {link && ask && (
        <div className="flex flex-wrap gap-2" data-testid="player-zonas-link">
          <SignalPill kind="zone" label={link.label} sendText={link.send_text} onAsk={ask} />
        </div>
      )}

      {zonal.data_provenance && <ProvenanceStamp provenance={zonal.data_provenance} />}
    </section>
  );
}

function ZonasRow({ fixture }: { fixture: PlayerZonalFixture }) {
  const t = useT();
  const { locale } = useLocale();
  const { gameweek, opponent, is_home, status, matches } = fixture;
  const zones = matches.map((m) => zoneChipLabelFor(m.zone, locale)).join(', ');
  return (
    <li
      data-testid="player-zonas-row"
      data-status={status}
      className="flex flex-wrap items-center justify-between gap-x-2 gap-y-0.5 text-xs"
    >
      <span className="min-w-0 truncate text-white">
        <span className="font-bold text-bf-gray">{gwLabel(gameweek, locale)}</span>{' '}
        {opponent} <span className="text-bf-gray">({formatVenue(is_home, locale)})</span>
      </span>
      {status === 'favorable' ? (
        <span
          className={`flex-shrink-0 rounded-full border px-2 py-0.5 text-[10px] font-bold ${LEVEL_PILL_CLASS.opp}`}
        >
          {t('pz.favourable')}{zones ? ` · ${zones}` : ''}
        </span>
      ) : status === 'no_data' ? (
        <span className="flex-shrink-0 text-[10px] text-bf-gray">{t('pz.noData')}</span>
      ) : (
        <span
          className={`flex-shrink-0 rounded-full border px-2 py-0.5 text-[10px] font-bold ${LEVEL_PILL_CLASS.cool}`}
        >
          {t('pz.neutral')}
        </span>
      )}
      {fixture.level_text && (
        <span className="w-full text-[10px] text-bf-gray" data-testid="player-zonas-level">
          {fixture.level_text}
        </span>
      )}
    </li>
  );
}
