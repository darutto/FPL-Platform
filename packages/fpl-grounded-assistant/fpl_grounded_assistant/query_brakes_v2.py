"""Code's checks over a door v2 call, read from the user's raw text (composable answers, PR 6).

The word lists, the mention finders and the date rule are v1's (``query_brakes``); only what they are checked
against changed, because one message now holds several parts:

* **date** each part's ``since_date`` / ``date_range`` is placed as v1 places it (:func:`date_part`).
* **B1** a word for ownership *at that time* holds back the parts that filter on ownership. A part that does not is
  not touched ("then" also means "so").
* **B2** (:func:`unused_names`) a club or player named in the text must be in SOME part, or in a quote of
  ``context_ignored`` / ``not_expressible``.
"""
from __future__ import annotations

import datetime as dt
from dataclasses import replace
from typing import Any, Iterable, Mapping

from fpl_player_registry import resolve_player_candidates

from fpl_grounded_assistant import query_brakes as v1
from fpl_grounded_assistant.query_spec_v2 import MatchSet, QuerySpecV2, Window
from fpl_grounded_assistant.team_fixture_calendar import _resolve_team_result


def said_then(raw_text: str) -> bool:
    words = v1._words(raw_text)
    return any(v1._find(words, v1._key(w)) for w in v1.THEN_WORDS)


def asks_ownership(spec: QuerySpecV2) -> bool:
    return any(f.field == "owned_now" for f in spec.selection.population)


def stated_top_n(spec: QuerySpecV2, raw_text: str) -> QuerySpecV2:
    """v1's rule: a list shorter than the default only when the user typed that number."""
    if spec.computation is None:
        return spec
    top_n = v1._stated_top_n(spec.computation, raw_text).top_n       # reads and replaces ``top_n`` only
    return replace(spec, computation=replace(spec.computation, top_n=top_n))


# --------------------------------------------------------------------------------------------------------- dates

def date_part(spec: QuerySpecV2, raw_text: str, bootstrap: Mapping[str, Any],
              today: dt.date) -> tuple[QuerySpecV2, str | None]:
    """(*spec* with its dates placed, the first problem or None). The model's year counts only if the text has it."""
    years = {int(y) for y in v1._YEAR.findall(raw_text)}
    start = v1.season_start(bootstrap)
    problems: list[str] = []

    def placed(ms: MatchSet | None) -> MatchSet | None:
        if ms is None or ms.window.kind not in ("since_date", "date_range"):
            return ms
        ends = (ms.window.value,) if ms.window.kind == "since_date" else ms.window.value
        out = []
        for index, end in enumerate(ends):
            value, problem = v1._place(end, years, start, today)
            # A range that ends after today is a period still running («en noviembre»), not a bad date.
            if problem and not (index == 1 and problem == "date_in_the_future"):
                problems.append(problem)
            out.append(value)
        return replace(ms, window=Window(ms.window.kind, out[0] if ms.window.kind == "since_date" else tuple(out)))

    selection = replace(spec.selection, match_set=placed(spec.selection.match_set),
                        compare_to=placed(spec.selection.compare_to))
    return replace(spec, selection=selection), problems[0] if problems else None


# --------------------------------------------------------------------------------------------------------- names

def _names_of(spec: QuerySpecV2) -> tuple[list[str], list[str]]:
    """(clubs, players) as the spec writes them."""
    sel = spec.selection
    clubs = list(sel.subject.clubs) + list(sel.versus or ())
    players = list(sel.subject.players)
    for ms in (sel.match_set, sel.compare_to):
        if ms is not None:
            clubs += list(ms.opponent)
            players += [p.player for p in ms.players]
    if sel.events is not None and sel.events.shooter:
        players.append(sel.events.shooter)
    for f in sel.population:
        if f.field == "club":
            clubs += list(f.value) if isinstance(f.value, tuple) else [f.value]
    if sel.versus is not None:                       # versus may name two players
        players += list(sel.versus)
    return clubs, players


def _covered(specs: Iterable[QuerySpecV2], bootstrap: Mapping[str, Any]) -> tuple[set[int], set[int], list[tuple]]:
    elements, teams_raw = list(bootstrap.get("elements") or []), list(bootstrap.get("teams") or [])
    team_of = {int(e["id"]): int(e["team"]) for e in elements}
    teams: set[int] = set()
    players: set[int] = set()
    names: list[tuple[str, ...]] = []
    for spec in specs:
        clubs, written_players = _names_of(spec)
        for written in clubs:
            outcome = _resolve_team_result(written, dict(bootstrap))
            if outcome["status"] == "ok":
                teams.add(int(outcome["team_data"]["id"]))
        for written in written_players:
            names.append(v1._key(written))
            found = resolve_player_candidates(written, elements, teams_raw, allow_substring=False)
            best = [m.record.id for m in found.best_matches]
            players.update(best)
            if len(best) == 1 and best[0] in team_of:
                teams.add(team_of[best[0]])          # a player also covers his club
    return teams, players, names


def unused_names(specs: Iterable[QuerySpecV2], raw_text: str, bootstrap: Mapping[str, Any],
                 reports: Iterable[Mapping[str, Any]]) -> list[Any]:
    """The mentions of *raw_text* (v1 ``_Mention``) that no spec uses and no report quotes, in text order."""
    words = v1._words(raw_text)
    quoted = v1._quoted_words(words, reports)
    clubs = v1._club_mentions(raw_text, words, bootstrap)
    taken = {i for m in clubs for i in range(m.first, m.last)}
    teams, players, names = _covered(specs, bootstrap)
    out = []
    for m in sorted(clubs + v1._player_mentions(raw_text, words, bootstrap, taken), key=lambda m: m.first):
        if set(range(m.first, m.last)) <= quoted:
            continue
        if m.kind == "club" and teams.intersection(m.ids):
            continue
        if m.kind == "player":
            key = v1._key(m.written)
            if players.intersection(m.ids) or any(
                    v1._find([v1._Word(w, 0, 0) for w in name], key) for name in names):
                continue
        out.append(m)
    return out


def quoted_by(mention: Any, raw_text: str, quotes: Iterable[str]) -> bool:
    """Whether one of *quotes* holds the mention's words."""
    covered = v1._quoted_words(v1._words(raw_text), [{"quote": list(quotes)}])
    return set(range(mention.first, mention.last)) <= covered


def club_mentions(raw_text: str, bootstrap: Mapping[str, Any]) -> list[Any]:
    return v1._club_mentions(raw_text, v1._words(raw_text), bootstrap)
