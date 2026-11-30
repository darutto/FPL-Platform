"""Shared Spanish and English match-filter clauses and checks on free-text plans."""
from __future__ import annotations

import re
from typing import Any, Iterator, Mapping

from .bare_team import bare_team
from .query_brakes import season_start
from .query_spec import parse_date

_SINGULAR = r"(?:(?:solo|only)\s+)?(?:en |in )?(?:el |the )?(?:partido|match)\s+"
_VS = r"(?:vs\.?|versus|contra|against|ante)"
_FILTER_MARKER = re.compile(
    r"\s+(?=(?:en |entre |de |desde |del |hasta |in |from |through |since |el |on )?"
    r"(?:gw\s*\d|jornadas?\s*\d|gameweeks?\s*\d|\d{4}-\d\d-\d\d)|"
    rf"{_SINGULAR}|"
    rf"(?:solo |only )?(?:{_VS} |at home\b|away\b|en casa\b|de local\b|de visita\b)|"
    r"(?:en las? |de las? |in the |en los |de los )?(?:[uú]ltim[oa]s? |last ))", re.I,
)
_GW = r"(?:gw|jornadas?|gameweeks?)\s*"
_WINDOW = re.compile(rf"(?:(en|entre|de|desde|del|hasta|in|from|through) )?{_GW}(\d{{1,2}})"
                     rf"(?:\s*(?:-|–|a |al |and |y |to |hasta )\s*(?:{_GW})?(\d{{1,2}}))?", re.I)
_DAY = r"\d{4}-\d{2}-\d{2}"
_DATES = re.compile(rf"(?:entre |de |del |from )?({_DAY})\s*(?:a |al |and |y |to |hasta |–)\s*({_DAY})", re.I)
_SINCE = re.compile(rf"(?:desde|since)\s+({_DAY})", re.I)
_THROUGH = re.compile(rf"(?:hasta|through)\s+({_DAY})", re.I)
_ON_DATE = re.compile(rf"(?:en |el |on )?({_DAY})", re.I)
_RECENT = re.compile(r"(?:en las? |de las? |in the |en los |de los )?(?:[uú]ltim[oa]s?|last)\s+"
                     r"(\d{1,2})\s+(partidos|matches|games|jornadas|gameweeks|gws)", re.I)
_RIVAL = re.compile(rf"(?:solo |only )?{_VS}\s+(.+)", re.I)
_HOME = {"at home": "home", "en casa": "home", "de local": "home",
         "away": "away", "de visita": "away"}
_AWAY_OR_HOME = re.compile(r"\b(?:" + "|".join(_HOME) + r")\b", re.I)
_EXPLICIT_GW = re.compile(rf"\b{_WINDOW.pattern}\b", re.I)
_EXPLICIT_RECENT = re.compile(rf"\b{_RECENT.pattern}\b", re.I)
_OPPONENT_CUE = re.compile(rf"\b{_VS}\s+(?!s[uú] |its |their |xg\b)", re.I)


def _gameweek_filters(match: re.Match[str]) -> dict[str, int]:
    prefix, first, last = match.groups()
    if not last and prefix:
        if prefix.casefold() in ("desde", "from"):
            return {"gw_from": int(first)}
        if prefix.casefold() in ("hasta", "through"):
            return {"gw_to": int(first)}
    return {"gw_from": int(first), "gw_to": int(last or first)}


def _filter(text: str, bootstrap: Mapping[str, Any]) -> dict[str, Any] | None:
    if match := _WINDOW.fullmatch(text):
        return _gameweek_filters(match)
    if match := _DATES.fullmatch(text):
        return {"date_from": match[1], "date_to": match[2]}
    if match := _SINCE.fullmatch(text):
        return {"date_from": match[1]}
    if match := _THROUGH.fullmatch(text):
        return {"date_to": match[1]}
    if match := _ON_DATE.fullmatch(text):
        return {"date_from": match[1], "date_to": match[1]}
    if match := _RECENT.fullmatch(text):
        field = "last_matches" if match[2].casefold() in ("partidos", "matches", "games") else "last_gameweeks"
        return {field: int(match[1])}
    if text in _HOME:
        return {"venue": _HOME[text]}
    rival, singular = re.subn("^" + _SINGULAR, "", text)
    if match := _RIVAL.fullmatch(rival):
        named = match[1]
        names = [named] if bare_team(named, bootstrap) else re.split(r"\s+(?:y|and|o|or)\s+|\s*,\s*", named)
        if all(bare_team(name, bootstrap) for name in names):
            return {"opponents": names, **({"last_matches": 1} if singular else {})}
    return None


def read_match_filters(text: str, bootstrap: Mapping[str, Any]) -> dict[str, Any] | None:
    # Try the whole clause first so «entre GW4 y GW7» is one range.
    if single := _filter(text, bootstrap):
        return single
    for before, after in match_filter_splits(text):
        left = _filter(before, bootstrap)
        if left is None:
            continue
        right = read_match_filters(after, bootstrap)
        if right is not None and not left.keys() & right.keys():
            return {**left, **right}
    return None


def explicit_filters_preserved(question: str, filters: dict[str, Any]) -> bool:
    for match in _EXPLICIT_GW.finditer(question):
        if _gameweek_filters(match) != {key: filters[key] for key in ("gw_from", "gw_to") if key in filters}:
            return False
    for match in _EXPLICIT_RECENT.finditer(question):
        n, unit = match.groups()
        key = "last_matches" if unit.casefold() in ("partidos", "matches", "games") else "last_gameweeks"
        if filters.get(key) != int(n):
            return False
    for match in _AWAY_OR_HOME.finditer(question):
        if filters.get("venue") != _HOME[match[0].casefold()]:
            return False
    return (not _OPPONENT_CUE.search(question) or bool(filters.get("opponents"))) and all(
        value in (filters.get("date_from"), filters.get("date_to")) for value in re.findall(_DAY, question)
    )


def named_opponents(question: str, bootstrap: Mapping[str, Any]) -> set[int]:
    """A club immediately after a rival marker must be an opponent, even when both clubs were named."""
    opponents = set()
    for marker in _OPPONENT_CUE.finditer(question):
        tail = re.sub(r"^(?:el |la |the )", "", question[marker.end():], flags=re.I)
        words = tail.split()[:6]
        for length in range(len(words), 0, -1):
            name = " ".join(words[:length]).rstrip(",.;:!?…")
            if team := bare_team(name, bootstrap):
                opponents.add(int(team["id"]))
                break
    return opponents


def place_scope_dates(filters: dict[str, Any], bootstrap: Mapping[str, Any]) -> dict[str, Any]:
    placed = dict(filters)
    start = season_start(bootstrap) if any(key in filters for key in ("date_from", "date_to")) else None
    for key in ("date_from", "date_to"):
        if key not in filters:
            continue
        year, month, day = parse_date(filters[key])
        if year is None and start is not None:
            year = start.year + ((month, day) < (start.month, start.day))
            placed[key] = f"{year:04d}-{month:02d}-{day:02d}"
    return placed


def match_filter_splits(text: str) -> Iterator[tuple[str, str]]:
    """Candidate boundaries between a request or filter clause and the next filter."""
    for marker in _FILTER_MARKER.finditer(text):
        yield text[:marker.start()].strip(" ,"), text[marker.end():]


def has_match_filter_cue(text: str) -> bool:
    return any(pattern.search(text) for pattern in (
        _OPPONENT_CUE, _EXPLICIT_GW, _EXPLICIT_RECENT, _AWAY_OR_HOME, _DATES, _SINCE, _THROUGH,
    ))
