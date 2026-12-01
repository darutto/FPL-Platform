"""The reading line of a v2 selection: one part per predicate and per default applied (composable answers, PR 1).

:func:`reading_parts` returns ``{key, params}`` in a fixed order; :func:`reading_line` words them in ES or EN.
Defaults in ``defaults_applied`` always get a part. The two ``last_matches`` orders read differently:

    of=all       «Últimos 5 (J8–J12) · de ellos vs NEW»     "Last 5 (GW8–12) · of those, vs NEW"
    of=filtered  «Últimos 5 vs NEW (J2, J9)»                "Last 5 vs NEW (GW2, GW9)"
    last meeting «Último partido vs NEW (J9)»               "Last meeting vs NEW (GW9)"

Gameweeks come from the selected matches when given (:class:`match_selection.Selected`). Names are printed as
the caller passes them (codes or names); a part never reads a number out of a string.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Mapping

from fpl_grounded_assistant.match_selection import Selected
from fpl_grounded_assistant.query_reading import gameweeks_text
from fpl_grounded_assistant.query_spec_v2 import MatchSet, QuerySpecV2, not_executable


@dataclass(frozen=True)
class ReadingPart:
    key: str
    params: Mapping[str, Any]
    default: bool = False


WORDS: dict[str, dict[str, str]] = {
    "es": {
        "window.season": "Temporada", "window.last_n": "Últimas {n} jornadas", "window.gw": "{gws}",
        "window.gw_range": "{gws}", "window.since_date": "Desde el {date}", "window.date_range": "Del {a} al {b}",
        "last.all": "Últimos {n}{held} · de ellos {rest}", "last.all_alone": "Últimos {n}{held}",
        "last.filtered": "Últimos {n} {rest}{held}", "last.meeting": "Último partido {rest}{held}",
        "opponent": "vs {clubs}", "or": " o ",
        "group.opponent": "vs {group}", "group.subject": "Clubes del {group}",
        "group.top6": "Top 6", "group.bottom3": "los 3 últimos", "group.top_half": "mitad de arriba",
        "group.bottom_half": "mitad de abajo", "group.promoted": "recién ascendidos",
        "basis.table_today": "tabla de hoy", "basis.table_before_match": "tabla antes de cada partido",
        "basis.last_season_final": "tabla final de la temporada pasada",
        "venue.home": "En casa", "venue.away": "Fuera",
        "result.win": "Victorias", "result.draw": "Empates", "result.loss": "Derrotas",
        "player.played_60": "Con {player} (60′+)", "player.absent": "Sin {player}",
        "player.started": "{player} titular",
        "pending": "{gws} pendiente", "pending_many": "{gws} pendientes", "no_matches": "sin partidos",
        "open_gw": "{gws} en curso, aún fuera",
        "not_executable": "(aún no disponible: {what})", "sep": " · ",
    },
    "en": {
        "window.season": "Season", "window.last_n": "Last {n} gameweeks", "window.gw": "{gws}",
        "window.gw_range": "{gws}", "window.since_date": "Since {date}", "window.date_range": "{a} to {b}",
        "last.all": "Last {n}{held} · of those, {rest}", "last.all_alone": "Last {n}{held}",
        "last.filtered": "Last {n} {rest}{held}", "last.meeting": "Last meeting {rest}{held}",
        "opponent": "vs {clubs}", "or": " or ",
        "group.opponent": "vs {group}", "group.subject": "{group} clubs",
        "group.top6": "the top 6", "group.bottom3": "the bottom 3", "group.top_half": "the top half",
        "group.bottom_half": "the bottom half", "group.promoted": "promoted clubs",
        "basis.table_today": "today's table", "basis.table_before_match": "table before each match",
        "basis.last_season_final": "last season's final table",
        "venue.home": "Home", "venue.away": "Away",
        "result.win": "Wins", "result.draw": "Draws", "result.loss": "Defeats",
        "player.played_60": "With {player} (60'+)", "player.absent": "Without {player}",
        "player.started": "{player} started",
        "pending": "{gws} pending", "pending_many": "{gws} pending", "no_matches": "no matches",
        "open_gw": "{gws} in progress, not counted yet",
        "not_executable": "(not available yet: {what})", "sep": " · ",
    },
}


def _gws(selected: Selected | None, of: str = "filtered") -> tuple[int, ...] | None:
    """The gameweeks to name; None when nothing was selected (a refusal), which is not «no matches»."""
    if selected is None or (not selected.matches and selected.unknown):
        return None                      # nothing was selected, or nothing could be judged: not «no matches»
    if of == "all":
        return selected.last_gameweeks
    return tuple(sorted({m.gameweek for m in selected.matches}))


def match_set_parts(ms: MatchSet, defaults: tuple[str, ...], selected: Selected | None = None) -> list[ReadingPart]:
    """Window, then last_matches (with the opponent/group it is read against), then the other conditions."""
    parts: list[ReadingPart] = []
    rest: list[ReadingPart] = []
    if ms.opponent:
        rest.append(ReadingPart("opponent", {"clubs": ms.opponent}))
    if ms.group is not None:
        rest.append(ReadingPart(f"group.{ms.group.on}", {"group": ms.group.name, "basis": ms.group.basis},
                                default="group_basis_table_today" in defaults))
    last = ms.last_matches
    if last is None or ms.window.kind != "season":     # «últimos 5» already means within the season
        parts.append(ReadingPart(f"window.{ms.window.kind}", {"value": ms.window.value},
                                 default="window_season" in defaults))
    if last is not None:
        key = ("last.meeting" if "opponent_last_meeting" in defaults
               else "last.all" if last.of == "all" else "last.filtered")
        parts.append(ReadingPart(key, {"n": last.n, "of": last.of, "rest": tuple(rest),
                                       "gws": _gws(selected, "all" if key == "last.all" else "filtered")},
                                 default="opponent_last_meeting" in defaults or "form_last_5" in defaults))
        rest = []
    parts += rest
    if ms.venue is not None:
        parts.append(ReadingPart(f"venue.{ms.venue}", {}))
    if ms.result is not None:
        parts.append(ReadingPart(f"result.{ms.result}", {}))
    for p in ms.players:
        parts.append(ReadingPart(f"player.{p.condition}", {"player": p.player}))
    if selected is not None and selected.pending:
        parts.append(ReadingPart("pending", {"gws": tuple(sorted({m.gameweek for m in selected.pending}))}))
    return parts


def reading_parts(spec: QuerySpecV2, selected: Selected | None = None) -> list[ReadingPart]:
    parts = match_set_parts(spec.selection.match_set, spec.defaults_applied, selected)
    blocked = not_executable(spec)
    if blocked:
        parts.append(ReadingPart("not_executable", {"what": blocked}))
    return parts


def _word(part: ReadingPart, lang: str) -> str:
    w = WORDS[lang]
    p = part.params
    key = part.key
    if key.startswith("window."):
        value = p["value"]
        if key == "window.gw":
            return gameweeks_text((value,), lang)
        if key == "window.gw_range":
            return gameweeks_text(range(value[0], value[1] + 1), lang)
        if key == "window.date_range":
            return w[key].format(a=value[0], b=value[1])
        return w[key].format(n=value, date=value)
    if key.startswith("last."):
        rest = w["sep"].join(_word(r, lang) for r in p["rest"])
        held = ""                                  # nothing was selected: the line says nothing about matches
        if p["gws"] is not None:
            held = f" ({gameweeks_text(p['gws'], lang) if p['gws'] else w['no_matches']})"
        if key == "last.all" and not rest:
            key = "last.all_alone"
        return w[key].format(n=p["n"], rest=rest, held=held)
    if key == "opponent":
        return w["opponent"].format(clubs=w["or"].join(p["clubs"]))
    if key.startswith("group."):
        group = f"{w['group.' + p['group']]} ({w['basis.' + p['basis']]})"
        return w[key].format(group=group)
    if key.startswith("player."):
        return w[key].format(player=p["player"])
    if key == "pending":
        gws = p["gws"]
        return w["pending" if len(gws) == 1 else "pending_many"].format(gws=gameweeks_text(gws, lang))
    if key == "open_gw":
        return w[key].format(gws=gameweeks_text(p["gws"], lang))
    if key == "not_executable":
        return w[key].format(what=", ".join(p["what"]))
    return w[key]


def reading_line(parts: list[ReadingPart], lang: str) -> str:
    return WORDS[lang]["sep"].join(_word(part, lang) for part in parts)
