/**
 * fixture-outlook-provenance — what the /fixtures board is allowed to claim
 * about its own data.
 *
 * Every band on the calendar is FPL's own FDR (decided 2026-12-16), so the
 * stamp states the season, how many gameweeks are played and when the stored
 * file was built, and warns only when the file is behind the league or does not
 * declare that its bands equal FDR.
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
import { DEFAULT_LOCALE, type Locale } from './i18n/locale';

export type FixtureOutlookProvenanceStatus = 'current' | 'not_fdr' | 'stale_gameweeks' | 'unknown';

export interface FixtureOutlookProvenance {
  status: FixtureOutlookProvenanceStatus;
  /** Always-present factual caption: which season, how much of it, when built. */
  label: string;
  /** Just the season, for the caption of a live board (absent when the bundle does not say). */
  season?: string;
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
  const seasonPart = parts[0];

  // Policy: every band is FPL's FDR. The bundle measures that itself
  // (`bands_equal_fdr`, computed from its own output); a bundle that does not
  // say so must not be presented as FPL's difficulty.
  if (!generation.bands_equal_fdr) {
    return { status: 'not_fdr', label, season: seasonPart, warning: translate(locale, 'fx.prov.notFdr') };
  }

  if (liveFinishedGameweek !== null && liveFinishedGameweek > played) {
    return {
      status: 'stale_gameweeks',
      label,
      season: seasonPart,
      warning: translate(locale, 'fx.prov.stale', { live: liveFinishedGameweek, played }),
    };
  }

  return { status: 'current', label, season: seasonPart, warning: null };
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
 * time (season + read time only), or the stored bundle alone, with its warnings, when there
 * was no usable live read.
 */
export function withLiveSource(
  provenance: FixtureOutlookProvenance,
  source: 'live' | 'bundle',
  fetchedAt: string | null,
  locale: Locale = DEFAULT_LOCALE,
  now: Date = new Date(),
): FixtureOutlookProvenance {
  if (source === 'bundle' || !fetchedAt || Number.isNaN(Date.parse(fetchedAt))) {
    return { ...provenance, label: `${provenance.label} ${translate(locale, 'fx.prov.bundleOnly')}` };
  }
  const live = translate(locale, 'fx.prov.liveFdr', { when: localReadTime(fetchedAt, now, locale) });
  // The stored file is not what is on screen: neither its warnings nor its figures apply.
  return {
    status: 'current',
    warning: null,
    season: provenance.season,
    label: provenance.season ? `${provenance.season} · ${live}.` : `${live}.`,
  };
}
