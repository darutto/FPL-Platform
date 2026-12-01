"""A shooter's name, typed or sent by the door, as the shot store writes it (composable answers, C10a).

    resolve_shooter(written, clubs, bootstrap, known, roster) -> ShooterMatch

No matcher of its own. Two shared steps:

1. the name -> an FPL player: ``fpl_player_registry.resolve_player_candidates``, at the threshold the match
   selector uses. The card's subject clubs settle a tie.
2. the player -> his name in the store: ``player_snapshot_zonal.select_store_profile``, the zonal card's bridge
   (full name and club, else the shared exact resolver and club), over :func:`roster_of` -- EVERY player the store
   has a shot of. The zonal card's own index keeps only players with enough shots to profile, which would call a
   player with two shots absent.

Outcomes (``reason`` None: ``store_name`` is the filter):

    shooter_ambiguous    the name fits two players or more: ask which
    shooter_not_found    it fits nobody, and the store does not write it either
    shooter_no_profile   the bridge finds no store name for this FPL player. It does NOT mean he has no shot: the
                         store may write him in a way the bridge cannot connect, so the card never says he has none
    shooter_moved        the store has him at another club only: a player who moved is matched once the store has a
                         shot of his for the club he is at now
    shooter_unmatched    two store names, or two players, could be him: never a guess

A name that fits no FPL player and is exactly a store name filters as it is. So does one that fits a player the
bridge cannot connect, when the store writes exactly that name at the club he is at now.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Mapping

from fpl_player_registry import RANK_AUTO_RESOLVE_MAX, resolve_player_candidates

from fpl_grounded_assistant.player_snapshot_zonal import normalize_player_name, select_store_profile
from fpl_grounded_assistant.zonal_weakness_tool import _UNDERSTAT_TO_SHORT

AMBIGUOUS, NOT_FOUND, NO_PROFILE, MOVED, UNMATCHED = (
    "shooter_ambiguous", "shooter_not_found", "shooter_no_profile", "shooter_moved", "shooter_unmatched")

_BRIDGE_REASONS = {"team_mismatch": MOVED, "no_store_profile": NO_PROFILE}


@dataclass(frozen=True)
class ShooterMatch:
    reason: str | None
    name: str                                       # how to call him on the card
    store_name: str | None = None
    candidates: tuple[tuple[int, str], ...] = ()    # (element id, "Name (CLUB)"), when ambiguous


def roster_of(shots: Any) -> dict[str, Any]:
    """``select_store_profile``'s bundle over every shooter in the store's rows: {store name: his latest club}."""
    order = "date" if "date" in shots.columns else "match_id"
    latest = shots.dropna(subset=["player"]).sort_values(order).groupby("player")["shooting_team"].last()
    shares = {str(name): {"team": str(team)} for name, team in latest.items()}
    index: dict[str, list[str]] = {}
    for name in shares:
        index.setdefault(normalize_player_name(name), []).append(name)
    return {"shares": shares, "name_index": index}


def _at_his_club(written: str, element: Mapping[str, Any], teams: list, roster: Mapping[str, Any]) -> str | None:
    """The store name that is exactly *written* (case aside) and whose latest club is *element*'s; else None."""
    club = next((str(t.get("short_name") or "").upper() for t in teams if t.get("id") == element.get("team")), "")
    found = [name for name, info in roster["shares"].items()
             if name.casefold() == written.casefold()
             and _UNDERSTAT_TO_SHORT.get(str(info["team"]).lower(), "").upper() == club]
    return found[0] if club and len(found) == 1 else None


def resolve_shooter(written: str, clubs: set[int], bootstrap: Mapping[str, Any], known: set[str],
                    roster: Mapping[str, Any] | None) -> ShooterMatch:
    """*known*: the store's shooter names, casefolded. *roster* None: no bridge, so exact store names only."""
    elements = list(bootstrap.get("elements") or [])
    teams = list(bootstrap.get("teams") or [])
    found = resolve_player_candidates(written, elements, teams, allow_substring=False)
    best = [m for m in found.best_matches if m.rank <= RANK_AUTO_RESOLVE_MAX]
    by_id = {int(e["id"]): e for e in elements}
    if len(best) > 1 and clubs:
        best = [m for m in best if int(by_id[m.record.id]["team"]) in clubs] or best
    if len(best) > 1:
        codes = {int(t["id"]): str(t.get("short_name") or "") for t in teams}
        return ShooterMatch(AMBIGUOUS, written, candidates=tuple(
            (m.record.id, f"{by_id[m.record.id]['web_name']} ({codes.get(int(by_id[m.record.id]['team']), '')})")
            for m in best))
    exact = ShooterMatch(None, written, written) if written.casefold() in known else ShooterMatch(NOT_FOUND, written)
    if not best or roster is None:
        return exact
    element = by_id[best[0].record.id]
    name = str(element.get("web_name") or written)
    store_name, _method, reason = select_store_profile(element, dict(bootstrap), dict(roster))
    if store_name is None:
        store_name = _at_his_club(written, element, teams, roster)      # typed as the store writes him
    if store_name is None:
        return ShooterMatch(_BRIDGE_REASONS.get(reason, UNMATCHED), name)
    return ShooterMatch(None, name, store_name)
