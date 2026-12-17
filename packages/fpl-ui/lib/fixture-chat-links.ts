/**
 * fixture-chat-links — the deep-link questions that turn a browsed fixture cell
 * or team row into a chat prompt (Track D / FI7).
 *
 * The /fixtures surface never gives advice itself (schedule reads only); it
 * hands the user a ready-made question so the owning engines answer in chat.
 * The team-row tap asks the board's one calendar question. The wording is the former attack
 * one, kept because the question goes to the model and its text decides which tool answers.
 */
import type { FixtureOutlookGW } from './types';
import { translate } from './i18n/dictionary';
import { DEFAULT_LOCALE, type Locale } from './i18n/locale';

/** Whole-team outlook question (team code / row tap). */
export function teamOutlookQuestion(teamName: string, locale: Locale = DEFAULT_LOCALE): string {
  return translate(locale, 'fx.q.teamAttack', { team: teamName });
}

/**
 * Single-fixture question (one GW cell tap). Mentions both matches on a DGW.
 * Axis-independent: the phrase asks for the attacking AND the defensive read
 * of that match, so the answer is the whole profile of the fixture.
 */
export function fixtureCellQuestion(teamName: string, gw: FixtureOutlookGW, locale: Locale = DEFAULT_LOCALE): string {
  if (gw.fixtures.length === 0) {
    return translate(locale, 'fx.q.cellBlank', { team: teamName, gw: gw.gameweek });
  }
  const matchup = gw.fixtures
    .map(
      (f) =>
        `${teamName} vs ${f.opponent_short} (${translate(locale, f.is_home ? 'fx.q.venueHome' : 'fx.q.venueAway')})`,
    )
    .join(translate(locale, 'fx.q.matchupJoin'));
  const jornada = gw.is_dgw
    ? translate(locale, 'fx.q.gwDouble', { gw: gw.gameweek })
    : translate(locale, 'fx.gw', { n: gw.gameweek });
  return translate(locale, 'fx.q.cell', { matchup, gw: jornada, team: teamName });
}
