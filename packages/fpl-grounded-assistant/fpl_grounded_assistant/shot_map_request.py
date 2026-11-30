"""Read a shot-map request, validate its parts, and compose the card from scoped data."""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any, Mapping

from fpl_tool_runner import TOOL_REGISTRY, ToolSpec

from .bare_team import bare_team
from .locale_types import Locale
from .match_scope import MATCH_SCOPE_FIELDS, merge_match_filters, parse_match_scope
from .match_scope_text import (explicit_filters_preserved, has_match_filter_cue, match_filter_splits,
                               named_opponents, place_scope_dates, read_match_filters)
from .query_brakes import mentioned_clubs
from .shot_map import SHOT_MAP_TOOL, shot_map_club, shot_map_output

BLOCKS = ("totals", "shot_map", "match_bars")
MAP_WORDS = re.compile(r"\b(?:mapa de (?:tiros|remates|disparos)|shot\s*map|"
                       r"d[oó]nde (?:tir[oó]|remat[oó]|dispar[oó])|plot (?:the |their )?shots)\b", re.I)
_FOLLOWUP_START = re.compile(r"^[¿¡]?\s*(?:y|and|ahora|now|solo|only|qu[eé] tal|what about)\b", re.I)


@dataclass(frozen=True)
class ShotMapRequest:
    team: Mapping[str, Any]
    filters: dict[str, Any] = field(default_factory=dict)
    blocks: tuple[str, ...] = BLOCKS


def read_request(text: str, bootstrap: Mapping[str, Any]) -> ShotMapRequest | None:
    """Fast path for explicit requests. Richer phrasing can use the same typed plan via the model."""
    if team := shot_map_club(text, bootstrap):
        return ShotMapRequest(team)
    if not MAP_WORDS.search(text):
        return None
    query = " ".join(text.strip(" \t\r\n¿?¡!.,").casefold().split())
    for subject, clause in match_filter_splits(query):
        if team := shot_map_club(subject, bootstrap):
            filters = read_match_filters(clause, bootstrap)
            if filters is not None:
                return ShotMapRequest(team, filters)
    return None


def read_followup(text: str, bootstrap: Mapping[str, Any], previous: Mapping[str, Any]) -> ShotMapRequest | None:
    query = " ".join(text.strip(" \t\r\n¿?¡!.,").casefold().split())
    query = re.sub(r"^(?:(?:y|and|ahora|now)\s+)+", "", query)
    filters = read_match_filters(query, bootstrap)
    if not filters:
        return None
    team = context_team(previous, bootstrap)
    if team is None:
        return None
    blocks = tuple(dict.fromkeys(previous.get("blocks") or BLOCKS))
    return ShotMapRequest(team, merge_match_filters(previous.get("scope"), filters), blocks)


def context_team(previous: Mapping[str, Any], bootstrap: Mapping[str, Any]) -> dict[str, Any] | None:
    return next((t for t in bootstrap.get("teams") or [] if t["id"] == previous.get("team_id")), None)


def is_scope_followup(text: str) -> bool:
    return bool(_FOLLOWUP_START.match(text.strip()) and has_match_filter_cue(text))


_TEXT = {
    "es": {"needs_clarification": "¿Qué equipo, rivales y periodo quieres ver en el mapa de tiros?",
           "not_found": "No hay datos de partidos de {team} para esos filtros."},
    "en": {"needs_clarification": "Which club, opponents and time window should the shot map use?",
           "not_found": "There is no match data for {team} with those filters."},
}


def _failure(status: str, locale: Locale, team: str = "") -> dict[str, Any]:
    return {"status": status, "answer_text": _TEXT["en" if locale == "en" else "es"][status].format(team=team)}


def answer(request: ShotMapRequest, bootstrap: Mapping[str, Any], locale: Locale) -> dict[str, Any]:
    def club_id(name: str) -> int | None:
        club = bare_team(name, bootstrap)
        return int(club["id"]) if club else None

    try:
        scope = parse_match_scope(request.filters, club_id)
    except ValueError:
        return _failure("needs_clarification", locale)
    if int(request.team["id"]) in scope.opponents:
        return _failure("needs_clarification", locale)
    output = shot_map_output(request.team, bootstrap, locale, scope=scope)
    if output is None:
        return _failure("not_found", locale, str(request.team["name"]))
    card = output["shot_map"]
    if request.filters:
        card["scope"] = dict(request.filters)
        if scope.opponents:
            card["scope"]["opponents"] = [str(team["name"]) for team in bootstrap.get("teams") or []
                                          if int(team["id"]) in scope.opponents]
    if request.blocks != BLOCKS:
        card["blocks"] = list(request.blocks)
    return {**output, "answer_text": output["team_name"]}


SHOT_MAP_SPEC = ToolSpec(
    name=SHOT_MAP_TOOL,
    description=("Compose a card when the user asks for a shot map for one Premier League club. "
                 "Read the whole message, including clauses before and after the map request. "
                 "The shooting club is team; the clubs it played against go in scope.opponents. "
                 "Combine opponents, dates or gameweeks, and venue when stated. Use both GW bounds for a single GW. "
                 "For the singular match against a rival with no date, select the latest with last_matches=1. "
                 "Omit blocks for the standard map, totals and match bars. When asked for a custom layout, list "
                 "the relevant blocks in display order. If a condition cannot be represented, supply its exact "
                 "phrase in unresolved instead of returning a broader map."),
    parameters={"type": "object", "additionalProperties": False, "required": ["team"], "properties": {
        "team": {"type": "string", "description": "Name of the club whose shots to show."},
        "scope": {"type": "object", "additionalProperties": False, "properties": {
            **MATCH_SCOPE_FIELDS,
            **{key: {"type": "string", "description": "Inclusive date. Use MM-DD if the user did not give a year."}
               for key in ("date_from", "date_to")},
        }},
        "blocks": {"type": "array", "items": {"type": "string", "enum": list(BLOCKS)},
                   "minItems": 1, "maxItems": len(BLOCKS)},
        "unresolved": {"type": "string", "description": "Unrepresentable or ambiguous constraint, if any."},
    }},
    output_schema={"type": "object"},
)


def _execute(args: dict[str, Any], bootstrap: dict[str, Any]) -> dict[str, Any]:
    locale: Locale = "en" if bootstrap.get("_shot_map_locale") == "en" else "es"
    team = bare_team(args.get("team", ""), bootstrap)
    filters = args.get("scope", {})
    blocks = args.get("blocks", list(BLOCKS))
    if (team is None or args.get("unresolved") or not isinstance(filters, dict)
            or not isinstance(blocks, list) or not 1 <= len(blocks) <= len(BLOCKS)
            or any(b not in BLOCKS for b in blocks)):
        return _failure("needs_clarification", locale)
    question = str(bootstrap.get("_question") or "")
    previous = bootstrap.get("_shot_map_context") if is_scope_followup(question) and not MAP_WORDS.search(question) else None
    if question:
        clubs, ambiguous = mentioned_clubs(question, bootstrap)
        opponents = filters.get("opponents", [])
        if not isinstance(opponents, list):
            return _failure("needs_clarification", locale)
        requested = {int(club["id"]) for name in opponents if (club := bare_team(name, bootstrap))}
        if previous and (earlier := context_team(previous, bootstrap)) and earlier["id"] == team["id"]:
            clubs = clubs | {int(earlier["id"])}
        else:
            previous = None
        if (ambiguous or clubs != ({int(team["id"])} | requested)
                or not named_opponents(question, bootstrap) <= requested
                or not explicit_filters_preserved(question, filters)):
            return _failure("needs_clarification", locale)
    try:
        filters = place_scope_dates(filters, bootstrap)
    except (TypeError, ValueError):
        return _failure("needs_clarification", locale)
    if previous:
        filters = merge_match_filters(previous.get("scope"), filters)
        if "blocks" not in args:
            blocks = previous.get("blocks") or blocks
    return answer(ShotMapRequest(team, filters, tuple(dict.fromkeys(blocks))), bootstrap, locale)


TOOL_REGISTRY.register(SHOT_MAP_SPEC, _execute)
