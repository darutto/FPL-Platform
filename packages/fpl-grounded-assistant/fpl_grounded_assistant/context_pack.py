"""The context pack: facts code computes about a composed card's clubs and matches (composable answers, PR 8).

    build_pack(spec, card, data, lang) -> (Fact, ...)          () when the card has no club or player to talk about

Pure and free: no model, no fetch. It reads what ``compose`` already had (the FPL fixture calendar with each
match's ``stats``, and the bootstrap). The same input gives the same facts, with the same ids, in the same order.

Each fact's ``text`` is a whole phrase: the number, what it counts and who it is about. The short reading quotes a
fact only by its id and code puts the phrase in, so a number cannot be moved onto another meaning.

* **Table** -- ``team_card.league_table`` (the one that builds rows) over finished matches. *Before* a match:
  the matches that kicked off earlier. *After*: those and the ones that kicked off at the same time. Official
  deductions are not in the fixtures, so the table is said to be computed from results unless the bootstrap's own
  positions agree with today's.
* **Streaks** -- over the club's season up to the card's last match, never over the card's filtered subset.
* **Scorers** -- from the fixture's own ``stats`` (per fixture, so a double gameweek needs no split). A match
  whose stats do not add up to its score gives no scorer facts.
* **Popular players** -- owned by at least :data:`POPULAR_OWNERSHIP_PCT` % today. A player's clean sheet needs his
  minutes; without a minutes source it is left out.

A fact the data cannot back is left out. It is never a zero.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Mapping

from fpl_player_registry import POSITION_BY_ELEMENT_TYPE

from fpl_grounded_assistant.match_selection import PLAYED_MINUTES, Context, TeamMatch, _rows, select_matches
from fpl_grounded_assistant.query_reading import gameweeks_text
from fpl_grounded_assistant.query_spec import QuerySpecError
from fpl_grounded_assistant.query_spec_v2 import QuerySpecV2
from fpl_grounded_assistant.team_card import league_table

#: A player counts as popular at this ownership or more, as it is today.
POPULAR_OWNERSHIP_PCT: float = 15.0
MAX_CLUBS = 2
MAX_MATCHES = 5
MIN_STREAK = 2
MAX_POPULAR = 4


@dataclass(frozen=True)
class Fact:
    id: str                       # f1, f2, ... in the pack's order
    kind: str                     # card | table | result | position | gap | streak | scorer | popular
    club: int | None
    text: str                     # a whole phrase in the card's language

    def to_dict(self) -> dict[str, Any]:
        return {"id": self.id, "text": self.text}


WORDS: dict[str, dict[str, str]] = {
    "es": {
        "card": "{label}: {value} ({subject}, en esta selección)",
        "today": "{club} está hoy en el puesto {pos} con {points} puntos ({source})",
        "computed": "tabla calculada con los resultados", "official": "tabla de hoy",
        "win": "{club} ganó {gf}-{ga} a {opp} en {gw}", "draw": "{club} empató {gf}-{ga} con {opp} en {gw}",
        "loss": "{club} perdió {gf}-{ga} contra {opp} en {gw}",
        "moved": "{club} pasó del puesto {before} al {after} en {gw} ({source})",
        "held": "{club} siguió en el puesto {after} tras {gw} ({source})",
        "lead": "tras {gw}, {club} era líder con {n} puntos de ventaja sobre {other}",
        "lead_level": "tras {gw}, {club} era líder, igualado a puntos con {other}",
        "to_leader": "tras {gw}, {club} estaba a {n} puntos del líder, {other}",
        "to_next": "tras {gw}, {club} estaba a {n} puntos del puesto siguiente por arriba, el de {other}",
        "unbeaten": "{club} lleva {n} partidos seguidos sin perder hasta {gw}",
        "winless": "{club} lleva {n} partidos seguidos sin ganar hasta {gw}",
        "clean": "{club} lleva {n} partidos seguidos con la portería a cero hasta {gw}",
        "conceding": "{club} lleva {n} partidos seguidos recibiendo goles hasta {gw}",
        "scorers": "en {gw}, por {club} marcaron: {names}", "own_goal": "{name} (en propia puerta)",
        "popular": "{name} (con un {own} % de propiedad hoy) sumó {what} en {gws}",
        "goal": "{n} gol", "goals": "{n} goles", "assist": "{n} asistencia", "assists": "{n} asistencias",
        "clean_player": "{n} portería a cero", "clean_players": "{n} porterías a cero", "and": " y ",
    },
    "en": {
        "card": "{label}: {value} ({subject}, in this selection)",
        "today": "{club} are {pos} today with {points} points ({source})",
        "computed": "table computed from results", "official": "today's table",
        "win": "{club} beat {opp} {gf}-{ga} in {gw}", "draw": "{club} drew {gf}-{ga} with {opp} in {gw}",
        "loss": "{club} lost {gf}-{ga} to {opp} in {gw}",
        "moved": "{club} went from {before} to {after} in {gw} ({source})",
        "held": "{club} stayed {after} after {gw} ({source})",
        "lead": "after {gw}, {club} led the table by {n} points from {other}",
        "lead_level": "after {gw}, {club} led the table, level on points with {other}",
        "to_leader": "after {gw}, {club} were {n} points behind the leaders, {other}",
        "to_next": "after {gw}, {club} were {n} points behind the next place up, held by {other}",
        "unbeaten": "{club} are unbeaten in {n} matches in a row up to {gw}",
        "winless": "{club} are without a win in {n} matches in a row up to {gw}",
        "clean": "{club} have {n} clean sheets in a row up to {gw}",
        "conceding": "{club} have conceded in {n} matches in a row up to {gw}",
        "scorers": "in {gw}, the scorers for {club} were: {names}", "own_goal": "{name} (own goal)",
        "popular": "{name} (owned by {own}% today) had {what} in {gws}",
        "goal": "{n} goal", "goals": "{n} goals", "assist": "{n} assist", "assists": "{n} assists",
        "clean_player": "{n} clean sheet", "clean_players": "{n} clean sheets", "and": " and ",
    },
}


def _ordinal(n: int, lang: str) -> str:
    if lang == "es":
        return f"{n}.º"
    suffix = "th" if 10 <= n % 100 <= 20 else {1: "st", 2: "nd", 3: "rd"}.get(n % 10, "th")
    return f"{n}{suffix}"


def _points_word(text: str, n: int) -> str:
    """The singular for one point (both languages write the plural in the phrase)."""
    return text.replace("1 puntos", "1 punto").replace("1 points", "1 point") if n == 1 else text


class _Facts:
    def __init__(self) -> None:
        self.out: list[Fact] = []

    def add(self, kind: str, club: int | None, text: str) -> None:
        self.out.append(Fact(f"f{len(self.out) + 1}", kind, club, text))


def _subject_clubs(spec: QuerySpecV2, ctx: Context) -> list[int]:
    """The clubs the card is about: its subject clubs and club filter, else its players' clubs. At most two."""
    sel = spec.selection
    names = list(sel.subject.clubs)
    for f in sel.population:
        if f.field == "club" and f.op in ("eq", "in"):
            names += list(f.value) if isinstance(f.value, tuple) else [f.value]
    clubs: list[int] = []
    for name in names:
        clubs.append(ctx.club_id(name))
    players = list(sel.subject.players)
    if sel.events is not None and sel.events.shooter:
        players.append(sel.events.shooter)
    if not clubs:
        clubs = [ctx.player(name)["team"] for name in players]
    return list(dict.fromkeys(clubs))[:MAX_CLUBS]


def _card_matches(spec: QuerySpecV2, ctx: Context, club: int) -> list[TeamMatch]:
    """The club's matches in the card's selection, its last :data:`MAX_MATCHES`."""
    selected = select_matches(spec.selection, ctx)
    return [m for m in selected.matches if m.team == club][-MAX_MATCHES:]


def _table(fixtures: list[Mapping[str, Any]], teams: list[Mapping[str, Any]], keep) -> list[dict[str, Any]]:
    """``league_table`` over the finished matches *keep* accepts (a live score is not a result)."""
    return league_table([f for f in fixtures if f.get("finished") and keep(str(f.get("kickoff_time") or ""))],
                        list(teams))


def _row(table: list[dict[str, Any]], club: int) -> dict[str, Any]:
    return next(r for r in table if r["team_id"] == club)


def _confirmed(table: list[dict[str, Any]], teams: list[Mapping[str, Any]]) -> bool:
    """Whether the bootstrap's own positions agree with the computed table, club by club."""
    official = {int(t["id"]): t.get("position") for t in teams}
    return all(r["played"] and official.get(r["team_id"]) == r["position"] for r in table)


def _per_side(fixture: Mapping[str, Any], identifier: str) -> dict[str, list[tuple[int, int]]]:
    """{"h": [(element, count)], "a": [...]} of one fixture stat; empty when the fixture carries none."""
    for stat in fixture.get("stats") or []:
        if stat.get("identifier") == identifier:
            return {side: [(int(e["element"]), int(e["value"])) for e in stat.get(side) or []] for side in ("h", "a")}
    return {"h": [], "a": []}


def _scorers(fixture: Mapping[str, Any], home: bool) -> list[tuple[int, int, bool]] | None:
    """(element, goals, own goal) of one side. None when the stats do not add up to the side's score."""
    side, other = ("h", "a") if home else ("a", "h")
    scored = [(e, n, False) for e, n in _per_side(fixture, "goals_scored")[side]]
    scored += [(e, n, True) for e, n in _per_side(fixture, "own_goals")[other]]
    goals = fixture.get("team_h_score" if home else "team_a_score")
    if goals is None or sum(n for _, n, _ in scored) != int(goals):
        return None
    return scored


def _count(w: Mapping[str, str], one: str, many: str, n: int) -> str:
    return w[one if n == 1 else many].format(n=n)


def build_pack(spec: QuerySpecV2, card: Mapping[str, Any], data: Any, lang: str = "es") -> tuple[Fact, ...]:
    """The facts about *card*. ``()`` when it names no club or player, or a name does not resolve."""
    bootstrap = data.bootstrap
    ctx = Context(bootstrap, data.calendar, data.minutes)
    try:
        clubs = _subject_clubs(spec, ctx)
        matches_of = {club: _card_matches(spec, ctx, club) for club in clubs}
    except QuerySpecError:
        return ()
    if not any(matches_of.values()):
        return ()
    w = WORDS[lang]
    teams = list(bootstrap.get("teams") or [])
    name = {int(t["id"]): str(t.get("name") or "") for t in teams}
    elements = {int(e["id"]): e for e in bootstrap.get("elements") or []}
    fixtures = [dict(f) for f in data.calendar]
    by_id = {int(f["id"]): f for f in fixtures if f.get("id") is not None}
    today = _table(fixtures, teams, lambda _k: True)
    source = w["official" if _confirmed(today, teams) else "computed"]
    facts = _Facts()

    subject = " / ".join(name[c] for c in clubs)
    for block in card.get("blocks") or []:
        if block["id"] == "StatGrid":
            for stat in block["props"]["stats"]:
                facts.add("card", None, w["card"].format(label=stat["label"], value=stat["value"]["display"],
                                                         subject=subject))

    for club in clubs:
        matches = matches_of[club]
        if not matches:
            continue
        now = _row(today, club)
        facts.add("table", club, _points_word(w["today"].format(
            club=name[club], pos=_ordinal(now["position"], lang), points=now["points"], source=source),
            now["points"]))
        for m in matches:
            gw = gameweeks_text((m.gameweek,), lang)
            facts.add("result", club, w[m.result].format(club=name[club], opp=name[m.opponent], gf=m.goals_for,
                                                         ga=m.goals_against, gw=gw))
        last = matches[-1]
        for m in matches:
            gw = gameweeks_text((m.gameweek,), lang)
            before = _table(fixtures, teams, lambda k, m=m: k < m.kickoff)
            after = _table(fixtures, teams, lambda k, m=m: k <= m.kickoff)
            place = _row(after, club)["position"]
            if _row(before, club)["played"]:
                was = _row(before, club)["position"]
                facts.add("position", club, w["moved" if was != place else "held"].format(
                    club=name[club], before=_ordinal(was, lang), after=_ordinal(place, lang), gw=gw, source=source))
            if m is last:
                _gaps(facts, after, club, name, gw, w)
        _streaks(facts, [r for r in _rows(fixtures) if r.team == club and r.status == "finished"
                         and r.kickoff <= last.kickoff], club, name[club], lang)
        for m in matches:
            scored = _scorers(by_id.get(m.fixture_id, {}), m.home)
            if not scored or any(e not in elements for e, _, _ in scored):
                continue
            names = ", ".join(
                w["own_goal"].format(name=elements[e]["web_name"]) if own
                else elements[e]["web_name"] + (f" ({n})" if n > 1 else "") for e, n, own in scored)
            facts.add("scorer", club, w["scorers"].format(gw=gameweeks_text((m.gameweek,), lang), club=name[club],
                                                          names=names))
        _popular(facts, matches, by_id, elements, data.minutes, club, lang)
    return tuple(facts.out)


def _gaps(facts: _Facts, table: list[dict[str, Any]], club: int, name: Mapping[int, str], gw: str,
          w: Mapping[str, str]) -> None:
    row = _row(table, club)
    if row["position"] == 1:
        if len(table) < 2:
            return
        n, other = row["points"] - table[1]["points"], name[table[1]["team_id"]]
        key = "lead" if n else "lead_level"
        facts.add("gap", club, _points_word(w[key].format(gw=gw, club=name[club], n=n, other=other), n))
        return
    leader, above = table[0], table[row["position"] - 2]
    for key, target in (("to_leader", leader), ("to_next", above)):
        n = target["points"] - row["points"]
        if n and not (key == "to_next" and target is leader):
            facts.add("gap", club, _points_word(w[key].format(gw=gw, club=name[club], n=n,
                                                              other=name[target["team_id"]]), n))


def _streaks(facts: _Facts, season: list[TeamMatch], club: int, club_name: str, lang: str) -> None:
    if not season:
        return
    gw = gameweeks_text((season[-1].gameweek,), lang)
    for key, holds in (("unbeaten", lambda m: m.result != "loss"), ("winless", lambda m: m.result != "win"),
                       ("clean", lambda m: m.goals_against == 0), ("conceding", lambda m: m.goals_against > 0)):
        n = 0
        for m in reversed(season):
            if not holds(m):
                break
            n += 1
        if n >= MIN_STREAK:
            facts.add("streak", club, WORDS[lang][key].format(club=club_name, n=n, gw=gw))


def _ownership(element: Mapping[str, Any]) -> float:
    try:
        return float(element.get("selected_by_percent"))
    except (TypeError, ValueError):
        return 0.0


def _popular(facts: _Facts, matches: list[TeamMatch], by_id: Mapping[int, Mapping[str, Any]],
             elements: Mapping[int, Mapping[str, Any]], minutes: Any, club: int, lang: str) -> None:
    """Popular players' returns over the card's matches. Only what the fixtures' stats (and, for a clean sheet,
    a minutes source) show: a player with nothing to show gets no fact."""
    w = WORDS[lang]
    found = []
    for element_id, element in elements.items():
        if int(element.get("team") or 0) != club or _ownership(element) < POPULAR_OWNERSHIP_PCT:
            continue
        goals = assists = cleans = 0
        gameweeks: set[int] = set()
        keeps_clean = POSITION_BY_ELEMENT_TYPE.get(element.get("element_type")) in ("GKP", "DEF")
        for m in matches:
            side = "h" if m.home else "a"
            fixture = by_id.get(m.fixture_id, {})
            g = sum(n for e, n in _per_side(fixture, "goals_scored")[side] if e == element_id)
            a = sum(n for e, n in _per_side(fixture, "assists")[side] if e == element_id)
            c = int(keeps_clean and m.goals_against == 0 and minutes is not None
                    and (minutes.minutes(element_id, m.fixture_id, m.gameweek) or 0) >= PLAYED_MINUTES)
            goals, assists, cleans = goals + g, assists + a, cleans + c
            if g or a or c:
                gameweeks.add(m.gameweek)
        if gameweeks:
            found.append((_ownership(element), element_id, element, goals, assists, cleans, sorted(gameweeks)))
    for own, _, element, goals, assists, cleans, gameweeks in sorted(found, key=lambda r: (-r[0], r[1]))[:MAX_POPULAR]:
        what = [_count(w, one, many, n) for one, many, n in (
            ("goal", "goals", goals), ("assist", "assists", assists), ("clean_player", "clean_players", cleans)) if n]
        joined = w["and"].join([", ".join(what[:-1]), what[-1]]) if len(what) > 1 else what[0]
        facts.add("popular", club, w["popular"].format(name=element["web_name"], own=f"{own:.1f}", what=joined,
                                                       gws=gameweeks_text(gameweeks, lang)))
