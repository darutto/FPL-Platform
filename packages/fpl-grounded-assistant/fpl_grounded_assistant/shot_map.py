"""Shot maps from the owned shot store: a club's shots for, and a player's shots. No model.

    team_shot_map(team_id, bootstrap, locale) -> the team card, or None when the store has nothing for the club
    player_shots(store_player)                -> the dots of one store profile
    card_shots(store_player)                  -> the same for a player card (zonal card or snapshot), best effort

A dot is ``{x, y, xg, outcome, player, minute, opponent_short}`` in the STORE frame (x grows toward the goal;
y grows toward the attacker's LEFT, see ``zonal_weakness``). The UI draws it; nothing here flips an axis.
``outcome`` is one of goal / on_target / off_target (woodwork included) / blocked.

Licensed data (StrikerAPI terms checked 2026-11-29): the browser may receive the fields a dot's hover shows
(player, minute, opponent, xG, outcome), so a dot carries them. The payload stays one card's shots: there is no
season-wide shot route and no export. Penalties are shots and are included (and counted). Own goals are not the
club's shots and are left out. A row with a missing coordinate or xG fails the whole map: totals are never partial.
"""
from __future__ import annotations

import logging
import math
import re
from typing import Any, Mapping

import pandas as pd

from .bare_team import bare_team
from .locale_types import DEFAULT_LOCALE, Locale
from .zonal_weakness import PENALTY_SITUATION, _gw_of_date, _load_shots, _provenance_for, gw_events_of
from .zonal_weakness_tool import _UNDERSTAT_TO_SHORT, _live_season, _team_to_store_name

_LOG = logging.getLogger(__name__)

SHOT_MAP_TOOL = "get_team_shot_map"
#: Test seam: a DataFrame / parquet path used instead of the owned store.
STORE_KEY = "_shot_store"

OUTCOME_GOAL = "goal"
OUTCOME_ON_TARGET = "on_target"
OUTCOME_OFF_TARGET = "off_target"
OUTCOME_BLOCKED = "blocked"
#: The store's result vocabulary (fpl_tactical RESULT_MAP). Hitting the woodwork is off target.
_OUTCOMES = {"Goal": OUTCOME_GOAL, "Saved Shot": OUTCOME_ON_TARGET, "Missed Shot": OUTCOME_OFF_TARGET,
             "Shot On Post": OUTCOME_OFF_TARGET, "Blocked Shot": OUTCOME_BLOCKED}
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


def _minute(value: Any) -> int | None:
    try:
        minute = float(value)
    except (TypeError, ValueError):
        return None
    return int(minute) if math.isfinite(minute) else None


def _dots(shots: pd.DataFrame) -> list[dict[str, Any]]:
    out = []
    for row in shots.itertuples(index=False):
        x, y, xg = float(row.x), float(row.y), float(row.xg)
        if not all(math.isfinite(v) for v in (x, y, xg)):
            raise ValueError("shot row without coordinates or xG")
        outcome = _OUTCOMES.get(row.result)
        if outcome is None:
            raise ValueError(f"shot result outside the store vocabulary: {row.result!r}")
        out.append({"x": round(x, 3), "y": round(y, 3), "xg": round(xg, 2), "outcome": outcome,
                    "player": str(row.player), "minute": _minute(getattr(row, "minute", None)),
                    "opponent_short": _short(str(row.conceding_team))})
    return out


def _without_own_goals(shots: pd.DataFrame) -> pd.DataFrame:
    return shots[shots["result"] != _OWN_GOAL]


def player_shots(store_player: str, store: Any = None) -> list[dict[str, Any]]:
    """The dots of one store profile, exact store name only; empty when unavailable."""
    shots = _load_shots(store)
    if shots is None:
        return []
    return _dots(_without_own_goals(shots[shots["player"] == store_player]))


def card_shots(store_player: str) -> list[dict[str, Any]]:
    """A player card's «shots» dots, from the same store profile its zones came from. Best effort: ``[]`` on failure."""
    from .player_snapshot_zonal import _STORE_OVERRIDE  # noqa: PLC0415

    try:
        return player_shots(store_player, _STORE_OVERRIDE)
    except Exception:  # noqa: BLE001 -- the zones must not be lost for the dots
        _LOG.exception("player shots failed")
        return []


def _short(store_team: str) -> str:
    return _UNDERSTAT_TO_SHORT.get(store_team.lower(), store_team)


def _totals(shots: pd.DataFrame) -> dict[str, Any]:
    return {
        "shots": int(len(shots)),
        "goals": int((shots["result"] == "Goal").sum()),
        "xg": round(float(shots["xg"].sum()), 2),
    }


def _match_rows(played: pd.DataFrame, name: str, events: list[dict[str, Any]] | None) -> list[dict[str, Any]]:
    """One row per stored match the club appears in, oldest first, its shots for (zero is a real zero)."""
    rows = []
    for match_id, match in played.groupby("match_id", sort=False):
        own = _without_own_goals(match[match["shooting_team"].str.lower() == name])
        first = match.iloc[0]
        shooting = str(first["shooting_team"]).lower() == name
        is_home = bool(first["is_home_shot"]) == shooting
        opponent = str(first["conceding_team"] if shooting else first["shooting_team"])
        date = str(first["date"])
        rows.append({
            "match_id": int(match_id), "date": date,
            "gameweek": _gw_of_date(date, events) if events else None,
            "opponent_short": _short(opponent), "is_home": is_home, **_totals(own),
        })
    rows.sort(key=lambda r: (r["date"], r["match_id"]))
    return [{k: v for k, v in r.items() if k not in ("match_id", "date")} for r in rows]


def team_shot_map(team_id: int, bootstrap: Mapping[str, Any],
                  locale: Locale = DEFAULT_LOCALE) -> dict[str, Any] | None:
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
        own = _without_own_goals(played[played["shooting_team"].str.lower() == name])
        if not len(own):
            return None
        events = gw_events_of(dict(bootstrap))
        totals = _totals(own)
        totals["penalties"] = int((own["situation"] == PENALTY_SITUATION).sum())
        return {
            "team": {"id": team_id, "name": str(team.get("name") or ""),
                     "short_name": str(team.get("short_name") or "")},
            "shots": _dots(own),
            "totals": totals,
            "matches": _match_rows(played, name, events),
            "data_provenance": _provenance_for(store, _live_season(dict(bootstrap)), locale, events),
        }
    except Exception:  # noqa: BLE001 -- no map is better than a wrong one
        _LOG.exception("shot map failed")
        return None


def shot_map_output(team: Mapping[str, Any], bootstrap: Mapping[str, Any], locale: str) -> dict[str, Any] | None:
    """The tool-shaped result, or ``None`` when there is no map to serve."""
    card = team_shot_map(int(team["id"]), bootstrap, locale)  # type: ignore[arg-type]
    if card is None:
        return None
    return {"status": "ok", "team_name": card["team"]["name"], "shot_map": card}
