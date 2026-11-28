"""get_league_eo: the connected user's mini-league effective-ownership tool.

Who the managers in the user's own private mini-league own, captain and bench. The
compute can take up to ~20 s of FPL calls, so this tool NEVER waits for it: the
first call starts a background job and returns ``status="computing"``; asking again
returns the result (see ``league_eo.LeagueEOService``).

Behind ``FPL_LEAGUE_EO_ENABLED`` (default OFF): when the flag is off the tool is not
offered to the model, and a direct call returns ``status="disabled"``.

Inputs from the session: the team id (``bootstrap["_my_team_id"]``, as ``get_my_squad``
does) and the user's stored main league (``bootstrap["_my_league_id"]``, which the UI
sends as ``main_league_id``). A ``league_name`` argument (the user's own words) wins
over the stored id and is matched against the user's own leagues only.

Without membership: a league the user's own words point at by link or id, or a configured public
league named in them (``league_eo_ref``; the id never comes from a model argument), needs no team.
Which ids may be read that way is ``league_eo_ref.allowed_without_membership``. The gameweek is the
one the user names, once its deadline has passed; otherwise the latest one.

Which league otherwise, in order: ``league_name``; else the stored id; else, if the user has
exactly one private league, that one; else ``status="needs_league"`` with the names
and sizes so the assistant asks. A stored id the user no longer belongs to falls back
to the same picker. The result echoes ``league_id`` so the UI can store it.

Registers ``get_league_eo`` in ``TOOL_REGISTRY`` as a side-effect of import. Its LLM
schema lives in ``tool_schema_registry.LEAGUE_EO_SCHEMA`` (kept OUT of ``_ALL_SCHEMAS``).
"""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

from fpl_tool_runner import TOOL_REGISTRY
from fpl_tool_runner.specs import ToolSpec

from . import league_eo as _core
from . import league_eo_ref as _ref
from .catalogue import t
from .rank_condition_guard import RAW_QUESTION_KEY
from .tool_schema_registry import LEAGUE_EO_SCHEMA
from .get_my_squad import load_linked_squad
from .near_rank_eo_tool import (  # noqa: F401  (the comparison and its thresholds live there, shared with near-rank)
    DIFFERENTIAL_MAX_OWNED_PCT,
    GROUP_SIZE,
    MAX_NAMED,
    RISK_MIN_OWNED_PCT,
    TOP_N,
    _name_index,
    _parse,
    _row,
    _season,
    gw_and_valid_until,
    owned_ids,
    squad_comparison,
    wording_note,
)
from .orch_config import is_league_eo_enabled
from fpl_player_registry import normalize_player_name

_SERVICE: _core.LeagueEOService | None = None


def get_service() -> _core.LeagueEOService:
    """The process-wide service (lazy, so import never builds a thread pool)."""
    global _SERVICE
    if _SERVICE is None:
        _SERVICE = _core.LeagueEOService()
    return _SERVICE


def set_service(service: _core.LeagueEOService | None) -> None:
    """Replace the process-wide service (tests)."""
    global _SERVICE
    _SERVICE = service


def other_eligible_leagues(service: _core.LeagueEOService, team_id: int, current_league_id: Any) -> list[dict[str, Any]]:
    """The user's other private leagues that can be read, from the CACHED list only (no FPL request).

    Non-empty means the user has 2+ eligible leagues, so the card can offer «Change league»."""
    cached_of = getattr(service, "cached_leagues", None)  # a test double may not have it
    cached = (cached_of(team_id) if callable(cached_of) else None) or []
    return [{"league_id": lg["id"], "name": lg["name"], "size": lg["size"]} for lg in cached
            if lg["id"] != current_league_id and _core.check_size(lg["size"]) is None]


def league_picker(bootstrap: dict[str, Any] | None, now: datetime | None = None) -> dict[str, Any] | None:
    """The league picker for «Change league»: the user's OTHER readable leagues, or ``None`` when there is
    nothing to pick (flag off, no team, fewer than 2 eligible leagues, any problem): the caller falls through."""
    if not is_league_eo_enabled():
        return None
    boot = bootstrap or {}
    team_id = boot.get("_my_team_id")
    if not team_id:
        return None
    now = now or datetime.now(timezone.utc)
    gw, valid_until = gw_and_valid_until(boot.get("events") or [], now)
    season = _season(boot)
    if gw is None or season is None:
        return None
    try:
        listed = get_service().status(season, gw, int(team_id), None, valid_until=valid_until)
    except Exception:  # noqa: BLE001
        return None
    if listed.get("status") != "ready" or "leagues" not in listed.get("data", {}):
        return None  # still loading, or unavailable
    stored = boot.get("_my_league_id")
    eligible = [lg for lg in listed["data"]["leagues"] if _core.check_size(lg["size"]) is None]
    others = [lg for lg in eligible if not stored or lg["id"] != int(stored)]
    if len(eligible) < 2 or not others:
        return None
    return {"status": "ok", "stage": "needs_league", "message": "Pick a league.",
            "leagues": [{"league_id": lg["id"], "name": lg["name"], "size": lg["size"]} for lg in others]}


def shape_result(data: dict[str, Any], bootstrap: dict[str, Any], player_names: list[str],
                 squad: dict[str, Any] | None = None,
                 other_leagues: list[dict[str, Any]] | None = None) -> dict[str, Any]:
    """The compact answer for the model: the top EO players, any the user named, and the squad comparison."""
    by_id, teams = _name_index(bootstrap)
    players = data["players"]
    top_ids = sorted(players, key=lambda k: players[k]["eo"], reverse=True)[:TOP_N]
    named_ids: list[str] = []
    for name in player_names[:MAX_NAMED]:
        wanted = normalize_player_name(name)
        if not wanted:
            continue
        for element_id, element in by_id.items():
            if element_id in players and wanted in (normalize_player_name(element.get("web_name")),
                                                    normalize_player_name(element.get("second_name"))):
                named_ids.append(element_id)
    own = owned_ids(squad)
    return {
        **({"other_leagues": other_leagues} if other_leagues else {}),
        "status": "ok", "tier": "league", "gw": data["gw"],
        "league_id": data["league_id"], "league_name": data["league_name"], "league_size": data["league_size"],
        "exact": data["exact"], "approx": data["approx"], "n_sampled": data["n_sampled"], "label": data["label"],
        "top_players": [_row(i, players[i], by_id, teams, own) for i in top_ids],
        "named_players": [_row(i, players[i], by_id, teams, own) for i in dict.fromkeys(named_ids)],
        **squad_comparison(players, squad, by_id, teams),
        "note": ("EO = how many copies of the player the managers of this league hold, counting captains "
                 "double. Quote the label: 'exact' means every member was read, 'approx.' a sample. "
                 + wording_note("League has him", "La liga lo tiene")),
    }


#: Session keys POST /eo/poll sets: the league and gameweek its marker named.
POLL_LEAGUE_KEY = "_poll_league_id"
POLL_GW_KEY = "_poll_gw"
_QUESTION_KEY = "_question"  # orchestrator.QUESTION_CONTEXT_KEY (the orchestrator imports this module)


def _user_text(boot: dict[str, Any]) -> str:
    return str(boot.get(RAW_QUESTION_KEY) or boot.get(_QUESTION_KEY) or "")


def _public_league_id(boot: dict[str, Any], text: str, league_name: str | None) -> int | None:
    """The league to read without membership: one pointed at by link, id or poll marker, or a configured
    public league named in the user's words. None when there is none, or it is not allowed."""
    named = boot.get(POLL_LEAGUE_KEY) or _ref.parse_league_id(text)
    if named:
        return int(named) if _ref.allowed_without_membership(int(named)) else None
    found = _ref.configured_league(league_name, text)
    team_id = boot.get("_my_team_id")
    if found is not None and team_id and league_name:
        cached_of = getattr(get_service(), "cached_leagues", None)
        own = cached_of(int(team_id)) if callable(cached_of) else None
        if own and _core.resolve_league(own, None, league_name)[0]:
            return None  # the user's own league of that name comes first
    return found


def _ask_for_link() -> dict[str, Any]:
    return {"status": "ok", "stage": "need_league_link",
            "message": ("Reply with ONE line asking only for the league's link or id: on the FPL site, "
                        "Leagues, open the league and copy the address (the number in it is the id). "
                        "Do not ask the user to connect a team.")}


def _gw_not_open(gw: int, deadline: datetime) -> dict[str, Any]:
    stamp = deadline.astimezone(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
    return {"status": "ok", "stage": "gw_not_open", "gw": gw, "opens_at": stamp,
            "message": (f"The league's picks for gameweek {gw} are not public yet: say they open after its "
                        f"deadline, {stamp}. Give no numbers.")}


def stage_line(raw_output: dict[str, Any], locale: str) -> str | None:
    """The fixed one-line answer of the two stages that need no model wording, or None."""
    if raw_output.get("stage") == "need_league_link":
        return t("league_eo.need_link", locale)
    if raw_output.get("stage") == "gw_not_open":
        return t("league_eo.gw_not_open", locale, gw=raw_output.get("gw"), when=raw_output.get("opens_at"))
    return None


def _answer(result: dict[str, Any], boot: dict[str, Any], gw: int, player_names: list[str],
            league_id: int | None, others: Any = None) -> dict[str, Any] | None:
    """The answer for a ready or computing service result, or None for anything else.

    ``others`` is a callable giving the user's other leagues (asked only for a ready answer)."""
    if result["status"] == "ready":
        squad = None
        if boot.get("_my_team_id"):
            try:
                squad = load_linked_squad(boot, gw)  # one small FPL call (the user's own picks); None if it fails
            except Exception:  # noqa: BLE001
                squad = None
        out = shape_result(result["data"], boot, player_names, squad,
                           others(result["data"]) if others else None)
        if not boot.get("_my_team_id"):
            out["no_team"] = True
        return out
    if result["status"] == "computing":
        return {
            "status": "computing", "tier": "league", "eta_s": result["eta_s"], "gw": gw,
            # echoed: the UI polls for exactly this league. While only the leagues LIST is loading it may be unknown
            # (None): then the name the user gave, if any, is echoed instead and the poll resolves it itself.
            "league_id": league_id,
            "message": ("Being calculated in the background (up to about 30 seconds). Tell the user it is "
                        "not ready yet and that they can ask again shortly; do not guess numbers."),
        }
    return None


def get_league_eo(bootstrap: dict[str, Any] | None, *, league_name: str | None = None,
                  player_names: list[str] | None = None, now: datetime | None = None) -> dict[str, Any]:
    if not is_league_eo_enabled():
        return {"status": "disabled", "code": "league_eo_disabled"}
    boot = bootstrap or {}
    team_id = boot.get("_my_team_id")
    text = _user_text(boot)
    public_id = _public_league_id(boot, text, league_name)
    if not team_id and public_id is None:
        if _ref.open_link_lookup():
            return _ask_for_link()
        return {"status": "no_team_connected", "code": "no_team_connected"}
    now = now or datetime.now(timezone.utc)
    events = boot.get("events") or []
    gw, valid_until = gw_and_valid_until(events, now)
    season = _season(boot)
    wanted_gw = boot.get(POLL_GW_KEY) or _ref.parse_gameweek(text)
    if wanted_gw is not None:
        deadline = next((_parse(e.get("deadline_time")) for e in events if e.get("id") == wanted_gw), None)
        if deadline is not None and deadline > now:
            return _gw_not_open(int(wanted_gw), deadline)
        if deadline is not None:
            gw = int(wanted_gw)
    if gw is None or season is None:
        return {"status": "unavailable", "reason": "no_gameweek"}
    names = list(player_names or [])
    if public_id is not None:
        try:
            result = get_service().public_status(season, gw, public_id, valid_until=valid_until)
            out = _answer(result, boot, gw, names, public_id)
        except Exception:  # noqa: BLE001  (a tool never raises into the turn)
            return {"status": "unavailable", "reason": "error"}
        return out or {"status": "unavailable", "reason": result.get("reason", "error")}
    # A link or id in the user's words that is not readable without membership can only be one of their own
    # leagues. It wins over the stored league and any name, and it never falls back to a different league.
    pasted = _ref.parse_league_id(text)
    if pasted:
        league_name = None
    stored = pasted or boot.get("_my_league_id")
    service = get_service()
    # The league this call is about, when it is known: the stored one (a name, if given, wins over it), the user's
    # only league, but never a stored id the user no longer belongs to. Echoed on ``computing`` so the UI can poll.
    resolved: int | None = int(stored) if stored and not league_name else None

    def ask(league_id: int | None, name: str | None) -> dict[str, Any]:
        return service.status(season, gw, int(team_id), league_id, league_name=name, valid_until=valid_until)

    try:
        result = ask(int(stored) if stored else None, league_name)
        if result.get("reason") == "not_a_member" and not league_name and not pasted:
            result = ask(None, None)  # a stale stored league: fall back to the picker
            resolved = None  # and never echo the stale id
        if result["status"] == "ready" and "leagues" in result["data"]:
            leagues = result["data"]["leagues"]
            if not leagues:
                return {"status": "no_league", "code": "no_private_league"}
            if len(leagues) > 1:
                # status "ok" + stage, like plan_to_sign's choose_moves: a question for the user, not a failure, so
                # the turn is a grounded one and the league chips can be armed on it.
                return {"status": "ok", "stage": "needs_league",
                        "message": ("Ask the user which league; the league names are shown to them as buttons. "
                                    "Then call again with league_name."),
                        "leagues": [{"league_id": lg["id"], "name": lg["name"], "size": lg["size"]} for lg in leagues]}
            resolved = int(leagues[0]["id"])
            result = ask(resolved, None)  # exactly one: it is the one
    except Exception:  # noqa: BLE001  (a tool never raises into the turn)
        return {"status": "unavailable", "reason": "error"}
    if result["status"] == "ready":
        return _answer(result, boot, gw, names, resolved,
                       lambda data: other_eligible_leagues(service, int(team_id), data.get("league_id")))
    if result["status"] == "computing":
        out = _answer(result, boot, gw, names, resolved)
        if resolved is None and league_name:
            out["league_name"] = league_name
        if pasted:
            cached_of = getattr(service, "cached_leagues", None)
            own = cached_of(int(team_id)) if callable(cached_of) else None
            if not any(lg["id"] == pasted for lg in own or []):
                # Membership is not known yet, and a poll for a stranger's id would fall back to another
                # league: no automatic poll, the user asks again.
                out["no_poll"] = True
        return out
    if result.get("reason") == "league_not_found" and _ref.open_link_lookup():
        return _ask_for_link()
    return {"status": "unavailable", "reason": result.get("reason", "error")}


LEAGUE_EO_SPEC = ToolSpec(
    name="get_league_eo",
    description=LEAGUE_EO_SCHEMA.description,  # one text for the model, here and in the schema
    parameters={
        "type": "object",
        "properties": {
            "league_name": {"type": "string", "description": "Name of one of the user's own leagues (optional)."},
            "player_names": {"type": "array", "items": {"type": "string"}, "maxItems": MAX_NAMED,
                             "description": "Players whose EO the user asked about (web names); optional."},
        },
        "required": [],
        "additionalProperties": False,
    },
    output_schema={
        "type": "object",
        "properties": {
            "status": {"type": "string"},
            "tier": {"type": "string"},
            "gw": {"type": "integer"},
            "league_id": {"type": "integer"},
            "league_name": {"type": "string"},
            "league_size": {"type": "integer"},
            "exact": {"type": "boolean"},
            "approx": {"type": "boolean"},
            "n_sampled": {"type": "integer"},
            "label": {"type": "string"},
            "top_players": {"type": "array"},
            "named_players": {"type": "array"},
            "leagues": {"type": "array"},
            "eta_s": {"type": "integer"},
            "reason": {"type": "string"},
        },
    },
)


def _handler(args: dict[str, Any], bootstrap: dict[str, Any]) -> dict[str, Any]:
    names = args.get("player_names")
    name = args.get("league_name")
    return get_league_eo(
        bootstrap,
        league_name=name if isinstance(name, str) and name.strip() else None,
        player_names=[n for n in names if isinstance(n, str)] if isinstance(names, list) else None,
    )


TOOL_REGISTRY.register(LEAGUE_EO_SPEC, _handler)
