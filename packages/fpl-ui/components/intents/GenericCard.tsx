/**
 * GenericCard — structured rendering for the generic_card payload.
 *
 * The catch-all card for any intent without a bespoke component (Track B —
 * closes the "plain text block" gap). Rendered beneath final_text when:
 *   response.outcome === 'ok'
 *   response.generic_card !== null
 *   AND no bespoke intent branch matched first — see lib/intent-renderer.ts:
 *   generic_card sits below every bespoke check (captain/comparison/etc.)
 *   and above the web_search fallback (lowest precedence).
 *
 * Layout mirrors CaptainCard/ResourceRankingTable so it sits naturally next
 * to them: uppercase accent-colored title row (+ pills, wrapping on small
 * screens), optional subtitle, optional hero stat (font-display number +
 * uppercase micro-label, toned via lib/theme), a CardTable body when rows
 * are present, and a muted footer line. Mobile-safe at 360px — title/pills
 * wrap, the table scrolls inside itself (see CardTable).
 */
import FootNote from '@/components/blocks/FootNote';
import HeroStat from '@/components/blocks/HeroStat';
import MatchBars from '@/components/blocks/MatchBars';
import { barScale } from '@/components/blocks/tones';
import type { GenericCardMeta } from '@/lib/types';
import {
  CARD_BASE,
  CARD_ACCENT,
  ACCENT_HEX,
  PILL_BASE,
  GENERIC_TONE_CLASSES,
  GENERIC_TONE_TEXT,
} from '@/lib/theme';
import { TriangleField } from './CardOrnaments';
import CardTable from './CardTable';
import InvolvementCompareCard from './InvolvementCompareCard';
import PositionPitch from './PositionPitch';

interface Props {
  data: GenericCardMeta;
}

export default function GenericCard({ data }: Props) {
  // R6 two players side by side: the backend sends its own payload; the plain table stays for other clients.
  if (data.involvement_compare != null) return <InvolvementCompareCard data={data.involvement_compare} />;
  const { accent, title, subtitle, hero, pills, columns, rows, footer, position_pitch, badge_tones, match_bars } = data;
  const accentClasses = CARD_ACCENT[accent] ?? CARD_ACCENT.gray;
  const accentHex = ACCENT_HEX[accent] ?? ACCENT_HEX.gray;

  return (
    <div className={`mt-3 text-sm ${CARD_BASE} ${accentClasses.border}`}>
      <TriangleField color={accentHex} corner="tr" />
      <div className="relative z-10 space-y-3 p-4">
        {/* Title row + pills — wraps on small screens instead of overflowing */}
        <div className="flex flex-wrap items-start justify-between gap-x-3 gap-y-2">
          <span className={`text-xs font-extrabold uppercase tracking-wide ${accentClasses.heading}`}>
            {title}
          </span>
          {pills.length > 0 && (
            <div className="flex flex-wrap items-center justify-end gap-1.5">
              {pills.map((pill, i) => (
                <span
                  key={`${pill.label}-${i}`}
                  className={`${PILL_BASE} ${GENERIC_TONE_CLASSES[pill.tone]}`}
                >
                  {pill.label}
                </span>
              ))}
            </div>
          )}
        </div>

        {/* Subtitle */}
        {subtitle != null && <p className="text-xs leading-relaxed text-bf-gray">{subtitle}</p>}

        {/* Hero stat */}
        {hero != null && (
          <div className="space-y-0.5">
            <HeroStat
              size="large"
              value={hero.value}
              caption={hero.label}
              toneClass={hero.tone != null ? GENERIC_TONE_TEXT[hero.tone] : 'text-white'}
            />
          </div>
        )}

        {/* One figure per match, oldest first (player form); null on every other card */}
        {match_bars != null && (
          <MatchBars
            label={match_bars.label}
            tone="cyan"
            scaleMax={barScale(match_bars.points.map((point) => point.size))}
            points={match_bars.points.map((point) => ({ label: point.label, text: point.value_text, size: point.size }))}
          />
        )}

        {/* Position changes: the mini-pitch and its per-90 table (null on every other card) */}
        {position_pitch != null && <PositionPitch data={position_pitch} />}

        {/* Table body */}
        {rows.length > 0 && columns.length > 0 && <CardTable columns={columns} rows={rows} badgeTones={badge_tones ?? null} />}

        {/* Footer */}
        <FootNote lines={[footer]} preLine />
      </div>
    </div>
  );
}
