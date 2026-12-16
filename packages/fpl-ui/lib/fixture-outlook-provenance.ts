/**
 * fixture-outlook-provenance — what the /fixtures board is allowed to claim
 * about its own data.
 *
 * The 2026-27 bundle shipped with `attack` and `defence` collapsed onto a
 * single signal, so the Ataque / Portería a cero switcher re-rendered
 * identical rows. It stayed that way six weeks. The footer did admit, in
 * prose, that the defence axis "se ajustará … en cuanto haya resultados" —
 * and nobody read it, which is exactly why a footer is not enough.
 *
 * Two rules carried over from the i74 zonal stamp, and they matter here for
 * the same reason:
 *   1. What the stamp SAYS comes from the bundle's own `generation` block,
 *      never from a constant in this file. A label derived from the same
 *      variable that chose the file is a tautology, not a check.
 *   2. What the stamp COMPARES AGAINST comes from live reality — the FPL
 *      bootstrap's finished-gameweek count, fetched by the board — so
 *      "this bundle is behind the season" is something we can actually find
 *      out rather than assume.
 */
import type { FixtureOutlookGeneration } from './types';
import { formatUtcDate } from './i18n/format';
import { translate } from './i18n/dictionary';
import { axisLabel } from './fixture-outlook-format';
import { DEFAULT_LOCALE, type Locale } from './i18n/locale';

/**
 * Below this many played gameweeks the separation rests on a thin sample.
 *
 * Not a round number picked for feel. compute_rolling_strength blends a team's
 * own results against FPL's captured preseason rating with weight
 * w / (w + 3.0), where w is the decayed count of that team's matches AT ONE
 * VENUE — so roughly half the played gameweeks. Measured own-data share:
 *
 *   3 played -> 22%   5 -> 34%   10 -> 47%   19 -> 52%   38 -> 54%
 *
 * Under ~5 the defence axis is still mostly repeating FPL's preseason opinion,
 * which is why the stamp says so instead of calling the separation settled.
 */
export const THIN_GAMEWEEKS = 5;

export type FixtureOutlookProvenanceStatus =
  | 'current'
  | 'thin'
  | 'season_start'
  | 'axes_collapsed'
  | 'stale_gameweeks'
  | 'unknown';

export interface FixtureOutlookProvenance {
  status: FixtureOutlookProvenanceStatus;
  /** Always-present factual caption: which season, how much of it, when built. */
  label: string;
  /** Gold notice, or null when the data needs no caveat. */
  warning: string | null;
}

/** '2026-09-08T22:14:03Z' -> '8 sep 2026'. Null/unparseable -> null. */
export function formatGeneratedAt(iso: string | null | undefined, locale: Locale = DEFAULT_LOCALE): string | null {
  if (!iso) return null;
  const at = new Date(iso);
  if (Number.isNaN(at.getTime())) return null;
  return formatUtcDate(locale, at);
}

/**
 * Build the board's stamp.
 *
 * @param generation  the bundle's own provenance block (null on a bundle
 *                    predating it — which is itself worth saying out loud).
 * @param liveFinishedGameweek  gameweeks finished according to the live FPL
 *                    bootstrap, or null when that lookup failed. The only
 *                    input here that does not come from the bundle.
 */
export function fixtureOutlookProvenance(
  generation: FixtureOutlookGeneration | null | undefined,
  liveFinishedGameweek: number | null,
  locale: Locale = DEFAULT_LOCALE,
): FixtureOutlookProvenance {
  if (!generation) {
    return {
      status: 'unknown',
      label: translate(locale, 'fx.prov.unknownLabel'),
      warning: translate(locale, 'fx.prov.unknownWarn'),
    };
  }

  const played = generation.gameweeks_played;
  const season = generation.season_label ?? generation.season;
  const builtOn = formatGeneratedAt(generation.generated_at, locale);

  const parts = [translate(locale, 'fx.prov.season', { season })];
  parts.push(
    played > 0 ? translate(locale, 'fx.prov.played', { played }) : translate(locale, 'fx.prov.noneYet'),
  );
  if (builtOn) parts.push(translate(locale, 'fx.prov.updated', { date: builtOn }));
  const label = `${parts.join(' · ')}.`;

  // Order matters: the axes being identical is the thing the user can see on
  // screen, so it outranks every other caveat.
  if (!generation.axes_separated) {
    return played === 0
      ? {
          status: 'season_start',
          label,
          warning: translate(locale, 'fx.prov.seasonStart'),
        }
      : {
          status: 'axes_collapsed',
          label,
          warning: translate(locale, 'fx.prov.collapsed', { played }),
        };
  }

  if (liveFinishedGameweek !== null && liveFinishedGameweek > played) {
    return {
      status: 'stale_gameweeks',
      label,
      warning: translate(locale, 'fx.prov.stale', { live: liveFinishedGameweek, played }),
    };
  }

  if (played < THIN_GAMEWEEKS) {
    return {
      status: 'thin',
      label,
      warning: translate(locale, 'fx.prov.thin', { played }),
    };
  }

  return { status: 'current', label, warning: null };
}

/** The reader's local time of day; with the date too when the read was not today (their clock, not UTC). */
export function localReadTime(iso: string, now: Date, locale: Locale = DEFAULT_LOCALE): string {
  const at = new Date(iso);
  const tag = locale === 'es' ? 'es' : 'en-GB';
  const time = at.toLocaleTimeString(tag, { hour: '2-digit', minute: '2-digit', hour12: false });
  if (at.toDateString() === now.toDateString()) return time;
  return `${at.toLocaleDateString(tag, { day: 'numeric', month: 'short' })} ${time}`;
}

/**
 * The board's caption says where the bands came from: FPL's FDR read at a stated
 * time (attack) plus the weekly model (defence), or the stored bundle alone when
 * there was no usable live read.
 */
export function withLiveSource(
  provenance: FixtureOutlookProvenance,
  source: 'live' | 'bundle',
  fetchedAt: string | null,
  generatedAt: string | null | undefined,
  locale: Locale = DEFAULT_LOCALE,
  now: Date = new Date(),
): FixtureOutlookProvenance {
  if (source === 'bundle' || !fetchedAt || Number.isNaN(Date.parse(fetchedAt))) {
    return { ...provenance, label: `${provenance.label} ${translate(locale, 'fx.prov.bundleOnly')}` };
  }
  const date = formatGeneratedAt(generatedAt, locale);
  const parts = [
    translate(locale, 'fx.prov.liveFdr', { axis: axisLabel('attack', locale), when: localReadTime(fetchedAt, now, locale) }),
  ];
  if (date) parts.push(translate(locale, 'fx.prov.liveModel', { axis: axisLabel('defence', locale), date }));
  return { ...provenance, label: `${provenance.label} ${parts.join(' · ')}.` };
}
