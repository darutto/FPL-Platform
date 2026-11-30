"""Shot maps from the owned shot store: a club's shots for, and a player's shots. No model.

    team_shot_map(team_id, bootstrap, locale) -> the team card, or None when the store has nothing for the club
    player_shots(store_player)                -> the dots of one store profile

A dot is ``{x, y, xg, outcome}`` in the STORE frame (x grows toward the goal; y grows toward the attacker's
LEFT, see ``zonal_weakness``). The UI draws it; nothing here flips an axis.

Licensed data: dots carry no name, minute or match, so the payload is a picture's coordinates and not a shot
table. Penalties are shots and are included (and counted). Own goals are not the club's shots and are left out.
A row with a missing coordinate or xG fails the whole map: totals are never partial.
"""
from __future__ import annotations

import logging
import math
import re
from dataclasses import dataclass
from typing import Any, Mapping

import pandas as pd

from .bare_team import bare_team
from .locale_types import DEFAULT_LOCALE, Locale
from .match_scope import MatchScope
from .zonal_weakness import PENALTY_SITUATION, _gw_of_date, _load_shots, _provenance_for, gw_events_of
from .zonal_weakness_tool import _UNDERSTAT_TO_SHORT, _live_season, _team_to_store_name

_LOG = logging.getLogger(__name__)

SHOT_MAP_TOOL = "get_team_shot_map"
#: Test seam: a DataFrame / parquet path used instead of the owned store.
STORE_KEY = "_shot_store"

OUTCOME_GOAL = "goal"
OUTCOME_ON_TARGET = "on_target"
OUTCOME_OTHER = "other"
_OUTCOMES = {"Goal": OUTCOME_GOAL, "Saved Shot": OUTCOME_ON_TARGET}
_OWN_GOAL = "OwnGoal"

# The whole input only: a shot-map phrase around a club, with the season / xG tail the suggested question has.
_LEAD = r"(?:(?:mu[eé]strame|ens[eé][ñn]ame|ver|dame|show me|show)\s+)?"
_SEASON = r"(?:\s+(?:de |en )?(?:esta temporada|this season))?"
_XG = r"(?:\s+(?:y c[oó]mo se compara con su xg|and how (?:it|that) compares (?:with|to) (?:its|their) xg))?"
_PHRASES = tuple(re.compile(f"{_LEAD}{core}{_SEASON}{_XG}") for core in (
    r"(?:el )?mapa de (?:tiros|remates|disparos) (?:del|de) (?P<club>.+?)",
    r"(?:the )?shot ?map (?:of|for) (?P<club>.+?)",
    r"(?:the )?(?P<club>.+?)(?:'s)? shot ?map",
))
_EDGES = " \t\r\n¿?¡!.,"


def shot_map_club(text: str, bootstrap: Mapping[str, Any]) -> dict[str, Any] | None:
    """The club whose shot map *text* asks for, when that is all it asks; else ``None``."""
    query = " ".join(str(text).strip(_EDGES).casefold().replace("’", "'").split())
    for phrase in _PHRASES:
        found = phrase.fullmatch(query)
        if found:
            return bare_team(found.group("club"), bootstrap)
    return None


def _dots(shots: pd.DataFrame) -> list[dict[str, Any]]:
    out = []
    for row in shots.itertuples(index=False):
        x, y, xg = float(row.x), float(row.y), float(row.xg)
        if not all(math.isfinite(v) for v in (x, y, xg)):
            raise ValueError("shot row without coordinates or xG")
        out.append({"x": round(x, 3), "y": round(y, 3), "xg": round(xg, 2),
                    "outcome": _OUTCOMES.get(row.result, OUTCOME_OTHER)})
    return out


def _without_own_goals(shots: pd.DataFrame) -> pd.DataFrame:
    return shots[shots["result"] != _OWN_GOAL]


def player_shots(store_player: str, store: Any = None) -> list[dict[str, Any]]:
    """The dots of one store profile, exact store name only; empty when unavailable."""
    shots = _load_shots(store)
    if shots is None:
        return []
    return _dots(_without_own_goals(shots[shots["player"] == store_player]))


def _short(store_team: str) -> str:
    return _UNDERSTAT_TO_SHORT.get(store_team.lower(), store_team)


def _totals(shots: pd.DataFrame) -> dict[str, Any]:
    return {
        "shots": int(len(shots)),
        "goals": int((shots["result"] == "Goal").sum()),
        "xg": round(float(shots["xg"].sum()), 2),
    }


@dataclass(frozen=True)
class _ShotMatch:
    match_id: int
    opponent: int | None
    opponent_short: str
    gameweek: int | None
    kickoff: str
    home: bool


def _matches(played: pd.DataFrame, name: str, team_id: int, bootstrap: Mapping[str, Any],
             events: list[dict[str, Any]] | None) -> list[_ShotMatch]:
    """Identify stored matches before filtering or aggregating shots, including games with zero shots for."""
    opponents = {_team_to_store_name(t).casefold(): int(t["id"]) for t in bootstrap.get("teams") or []}
    calendar = bootstrap.get("team_fixtures") or {}
    fixtures = calendar.get(team_id) or calendar.get(str(team_id)) or []
    gameweeks = {(f.get("opponent_team"), f.get("is_home")): f.get("gameweek") for f in fixtures}
    rows = []
    for match_id, match in played.groupby("match_id", sort=False):
        first = match.iloc[0]
        shooting = str(first["shooting_team"]).lower() == name
        is_home = bool(first["is_home_shot"]) == shooting
        opponent = str(first["conceding_team"] if shooting else first["shooting_team"])
        opponent_id = opponents.get(opponent.casefold())
        kickoff = str(first["date"])
        gameweek = gameweeks.get((opponent_id, is_home))
        if gameweek is None and events:
            gameweek = _gw_of_date(kickoff, events)
        rows.append(_ShotMatch(int(match_id), opponent_id, _short(opponent), gameweek, kickoff, is_home))
    return sorted(rows, key=lambda row: (row.kickoff, row.match_id))


def team_shot_map(team_id: int, bootstrap: Mapping[str, Any],
                  locale: Locale = DEFAULT_LOCALE, *, scope: MatchScope = MatchScope()) -> dict[str, Any] | None:
    team = next((t for t in bootstrap.get("teams") or [] if t.get("id") == team_id), None)
    if team is None:
        return None
    try:
        store = bootstrap.get(STORE_KEY)
        shots = _load_shots(store)
        if shots is None:
            return None
        name = _team_to_store_name(dict(team)).lower()
        played = shots[(shots["shooting_team"].str.lower() == name)
                       | (shots["conceding_team"].str.lower() == name)]
        events = gw_events_of(dict(bootstrap))
        matches = scope.select(_matches(played, name, team_id, bootstrap, events))
        if not matches:
            return None
        own = _without_own_goals(played[played["shooting_team"].str.lower() == name])
        own = own[own["match_id"].isin({m.match_id for m in matches})]
        grouped = {match_id: group for match_id, group in own.groupby("match_id", sort=False)}
        totals = _totals(own)
        totals["penalties"] = int((own["situation"] == PENALTY_SITUATION).sum())
        return {
            "team": {"id": team_id, "name": str(team.get("name") or ""),
                     "short_name": str(team.get("short_name") or "")},
            "shots": _dots(own),
            "totals": totals,
            "matches": [{"gameweek": m.gameweek, "opponent_short": m.opponent_short, "is_home": m.home,
                         **_totals(grouped.get(m.match_id, own.iloc[:0]))} for m in matches],
            "data_provenance": _provenance_for(store, _live_season(dict(bootstrap)), locale, events),
        }
    except Exception:  # noqa: BLE001 -- no map is better than a wrong one
        _LOG.exception("shot map failed")
        return None


def shot_map_output(team: Mapping[str, Any], bootstrap: Mapping[str, Any], locale: Locale,
                    *, scope: MatchScope = MatchScope()) -> dict[str, Any] | None:
    """The tool-shaped result, or ``None`` when there is no map to serve."""
    card = team_shot_map(int(team["id"]), bootstrap, locale, scope=scope)
    if card is None:
        return None
    return {"status": "ok", "team_name": card["team"]["name"], "shot_map": card}
