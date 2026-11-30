"""Select matches independently of the statistic or visualization consuming them."""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from typing import Any, Callable, Iterable, Mapping, Protocol, TypeVar

from .query_spec import Predicate, WINDOW_PREDICATES, parse_date


class Match(Protocol):
    @property
    def opponent(self) -> int | None: ...

    @property
    def gameweek(self) -> int | None: ...

    @property
    def kickoff(self) -> str: ...

    @property
    def home(self) -> bool: ...


M = TypeVar("M", bound=Match)


@dataclass(frozen=True)
class MatchScope:
    opponents: frozenset[int] = frozenset()
    gameweeks: frozenset[int] | None = None
    date_from: date | None = None
    date_to: date | None = None
    home: bool | None = None
    last_matches: int | None = None
    last_gameweeks: int | None = None

    def select(self, matches: Iterable[M]) -> list[M]:
        """Intersect dimensions. Within the opponent list, any named club matches."""
        rows = list(matches)
        gameweeks = self.gameweeks
        if self.last_gameweeks is not None:
            latest = max((m.gameweek for m in rows if m.gameweek is not None), default=0)
            gameweeks = frozenset(range(max(1, latest - self.last_gameweeks + 1), latest + 1))
        date_from = self.date_from.isoformat() if self.date_from else ""
        date_to = self.date_to.isoformat() if self.date_to else ""
        selected = [m for m in rows
                    if (not self.opponents or m.opponent in self.opponents)
                    and (gameweeks is None or m.gameweek in gameweeks)
                    and (self.home is None or m.home == self.home)
                    and (not date_from or date_from <= m.kickoff[:10] <= "9999-12-31")
                    and (not date_to or "" < m.kickoff[:10] <= date_to)]
        if self.last_matches is None:
            return selected
        return sorted(selected, key=lambda m: m.kickoff)[-self.last_matches:]


MATCH_SCOPE_FIELDS = {
    "opponents": {"type": "array", "items": {"type": "string"}, "minItems": 1, "maxItems": 20,
                  "description": "Clubs named as opponents. A match against any one of these qualifies."},
    "gw_from": {"type": "integer", "minimum": 1, "maximum": 38},
    "gw_to": {"type": "integer", "minimum": 1, "maximum": 38},
    "date_from": {"type": "string", "description": "Inclusive start, YYYY-MM-DD."},
    "date_to": {"type": "string", "description": "Inclusive end, YYYY-MM-DD."},
    "last_matches": {"type": "integer", "minimum": 1, "maximum": 38,
                     "description": "Keep this many of the most recent matches that meet the other filters."},
    "last_gameweeks": {"type": "integer", "minimum": 1, "maximum": 38},
    "venue": {"type": "string", "enum": ["home", "away"]},
}


def parse_match_scope(raw: Mapping[str, Any], resolve_club: Callable[[str], int | None]) -> MatchScope:
    """Validate a set of filter arguments and resolve all opponent names before selecting any data."""
    if not isinstance(raw, dict) or raw.keys() - MATCH_SCOPE_FIELDS.keys():
        raise ValueError("unknown match filter")

    def number(key: str) -> int | None:
        if key not in raw:
            return None
        value = raw[key]
        if type(value) is not int or not 1 <= value <= 38:
            raise ValueError(key)
        return value

    def day(key: str) -> date | None:
        if key not in raw:
            return None
        if not isinstance(raw[key], str):
            raise ValueError(key)
        year, month, day_of_month = parse_date(raw[key])
        if year is None:
            raise ValueError(key)
        return date(year, month, day_of_month)

    opponents = raw.get("opponents", [])
    if not isinstance(opponents, list) or len(opponents) > 20 or ("opponents" in raw and not opponents):
        raise ValueError("opponents")
    club_ids = set()
    for name in opponents:
        club_id = resolve_club(name) if isinstance(name, str) else None
        if club_id is None:
            raise ValueError("opponents")
        club_ids.add(club_id)
    gw_from, gw_to = number("gw_from"), number("gw_to")
    date_from, date_to = day("date_from"), day("date_to")
    last_gameweeks = number("last_gameweeks")
    if ((gw_from and gw_to and gw_from > gw_to) or (date_from and date_to and date_from > date_to)
            or (last_gameweeks is not None and (gw_from or gw_to))):
        raise ValueError("conflicting match filters")
    venue = raw.get("venue")
    if "venue" in raw and venue not in ("home", "away"):
        raise ValueError("venue")
    gameweeks = frozenset(range(gw_from or 1, (gw_to or 38) + 1)) if gw_from or gw_to else None
    return MatchScope(opponents=frozenset(club_ids), gameweeks=gameweeks, date_from=date_from, date_to=date_to,
                      home=None if venue is None else venue == "home", last_matches=number("last_matches"),
                      last_gameweeks=last_gameweeks)


def merge_match_filters(previous: Mapping[str, Any] | None, changes: Mapping[str, Any]) -> dict[str, Any]:
    """Replace the specified dimensions while keeping the rest of the previous selection."""
    retained = dict(previous or {})
    for dimension in (("gw_from", "gw_to", "last_gameweeks"), ("date_from", "date_to")):
        if changes.keys() & set(dimension):
            for key in dimension:
                retained.pop(key, None)
    if "opponents" in changes:
        retained.pop("last_matches", None)
    return {**retained, **changes}


def window_predicate(preds: Iterable[Predicate]) -> Predicate:
    return next((p for p in preds if p.pred in WINDOW_PREDICATES), Predicate("season", True))


def since_date(pred: Predicate) -> date:
    year, month, day = parse_date(pred.value)
    if year is None:
        raise ValueError("since_date has no year: assign it before running the query")
    return date(year, month, day)
