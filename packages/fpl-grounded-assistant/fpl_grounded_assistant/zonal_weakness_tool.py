"""
fpl_grounded_assistant.zonal_weakness_tool
==========================================
Tactical track (T2b / T4a reach) — orchestrator tool wrappers for the
zonal-weakness engine.

This is the **only** place ``TOOL_REGISTRY`` is touched for the tactical
track — the engine in ``zonal_weakness.py`` stays pure and side-effect-free,
mirroring the Track D ``fixture_outlook`` / ``fixture_outlook_tool`` split.
Importing this module (done by ``__init__.py``) registers
``get_zonal_weakness`` and ``get_zonal_opportunity`` so ``run_tool(...)``
works and the orchestrator can reach them from plain-text questions.

Atomic-tool pattern: the LLM-facing schemas live in
``tool_schema_registry`` (``GET_ZONAL_WEAKNESS_SCHEMA`` /
``GET_ZONAL_OPPORTUNITY_SCHEMA``, members of ``_ALL_SCHEMAS``) and the tools
are deliberately kept OUT of ``SUPPORTED_INTENTS`` / the classifier.
T4b partial promotion: ``get_zonal_opportunity`` alone is additionally
mapped in ``_TOOL_TO_INTENT`` (intent ``zonal_opportunity``) so its payload
projects to ``DefensiveZonesMeta`` and the UI renders the Defensive Zones
card; ``get_zonal_weakness`` / ``get_player_zonal_outlook`` stay
text-narrated by the orchestrator.

Handlers return ``status ∈ {ok, not_found, missing_context}`` and never
raise into the orchestrator: an absent tactical store (or any unexpected
engine failure) degrades to ``missing_context``.
"""
from __future__ import annotations

import os
import re
import sys
from typing import Any, Callable

from fpl_player_registry import (
    KNOWN_NICKNAMES,
    RANK_EXACT,
    normalize_player_name,
    resolve_player_candidates,
)
from fpl_tool_runner import TOOL_REGISTRY
from fpl_tool_runner.specs import ToolSpec

from .catalogue import t as _cat
from .locale_types import bootstrap_locale
from .zonal_weakness import (
    _load_shots,
    level_line,
    gw_events_of,
    get_player_zonal_outlook,
    get_zonal_opportunity,
    get_zonal_weakness,
    zonal_weakness_card_fields,
)
# Reuse the proven team-name resolver (name / short_name / alias) and the
# current-GW helper (fixtures come from bootstrap["team_fixtures"]).
from .team_fixture_calendar import (
    _TEAM_RESOLVE_ALIASES,
    _get_current_gameweek,
    _resolve_team,
)

# ---------------------------------------------------------------------------
# i74 — the season the stamp is checked AGAINST comes from the live bootstrap,
# never from the store key. ``fpl_tactical.paths.CURRENT_SEASON`` *is* the
# store key by construction, so comparing the store against it reports "up to
# date" unconditionally — including today, which is exactly the case the
# warning exists to catch. ``derive_live_season`` reads GW1's deadline out of
# bootstrap-static and is the same function the capture guard already uses.
# sys.path shim mirrors owned_store_fallback.py (no pyproject in this repo).
# ---------------------------------------------------------------------------
_FPL_HISTORICAL = os.path.join(
    os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))),
    "fpl-historical",
)
if _FPL_HISTORICAL not in sys.path:
    sys.path.append(_FPL_HISTORICAL)

try:
    from fpl_historical.season_guard import derive_live_season  # type: ignore[import]
except ImportError:  # pragma: no cover - fpl-historical absent on this deploy
    derive_live_season = None  # type: ignore[assignment]


def _live_season(bootstrap: dict[str, Any] | None) -> str | None:
    """Season the FPL API is currently serving, or None when unverifiable.

    Never falls back to a stored season constant: "cannot verify" is a real,
    separately-labelled state, and guessing here would silently restore the
    tautology this whole stamp exists to break.
    """
    if derive_live_season is None or not bootstrap:
        return None
    try:
        return derive_live_season(bootstrap)
    except Exception:  # noqa: BLE001 — never raise into the orchestrator
        return None

# ---------------------------------------------------------------------------
# FPL bootstrap → Understat store team naming bridge.
# _resolve_team canonicalises free text to a bootstrap team dict, but the
# tactical store keeps Understat titles ("Manchester City", not "Man City").
# Keyed by FPL short_name (stable), values are Understat titles as stored.
# ---------------------------------------------------------------------------
# Grows across rollovers rather than tracking one season's roster exactly:
# a promoted team's short code is added when it needs one, and a relegated
# team's entry is left in place rather than deleted, because other code
# (and tests) may still reference a team that isn't in this season's top
# flight. Updated 2026-09 (i83, season rollover to 2026-27): added Coventry,
# Hull and Ipswich (Understat's own short-form titles for these three,
# confirmed against the live tactical store's actual team column -- NOT
# their FPL bootstrap display names "Coventry City"/"Hull City"/"Ipswich
# Town", which don't match Understat's naming and were the original cause
# of this gap: those three teams silently returned not_found for the
# entire 2026-27 season opening until this fix.
_SHORT_TO_UNDERSTAT: dict[str, str] = {
    "ARS": "Arsenal",
    "AVL": "Aston Villa",
    "BOU": "Bournemouth",
    "BRE": "Brentford",
    "BHA": "Brighton",
    "BUR": "Burnley",
    "CHE": "Chelsea",
    "COV": "Coventry",          # promoted 2026-27
    "CRY": "Crystal Palace",
    "EVE": "Everton",
    "FUL": "Fulham",
    "HUL": "Hull",              # promoted 2026-27
    "IPS": "Ipswich",           # promoted 2026-27
    "LEE": "Leeds",
    "LIV": "Liverpool",
    "MCI": "Manchester City",
    "MUN": "Manchester United",
    "NEW": "Newcastle United",
    "NFO": "Nottingham Forest",
    "SUN": "Sunderland",
    "TOT": "Tottenham",
    "WHU": "West Ham",
    "WOL": "Wolverhampton Wanderers",
}


# Inverted bridge for the T4b card: store (Understat) team name → FPL short.
_UNDERSTAT_TO_SHORT: dict[str, str] = {
    v.lower(): k for k, v in _SHORT_TO_UNDERSTAT.items()
}

_POSITION_SHORT: dict[int, str] = {1: "GKP", 2: "DEF", 3: "MID", 4: "FWD"}


# ---------------------------------------------------------------------------
# i75 — store player name → CURRENT bootstrap element, exact or nickname only.
#
# The store (Understat parquet) names a player's club as the side they shot
# for most recently in the stored season; the bootstrap names the club they
# play for today. Between the two sit every summer transfer (and, inside a
# season, every January one). The card measured 6/71 exploiter rows naming
# the wrong club on 2026-09-13 (Jaidon Anthony x6: store Burnley, now
# Brentford). The fix is per row, never per census: correct the row when the
# name resolves with high confidence, leave it alone when it doesn't.
#
# "High confidence" = the shared registry resolver at RANK_EXACT (0):
# web_name / first / second / full-name equality after
# ``normalize_player_name`` (accents, ø, dashes, apostrophes), or a
# ``KNOWN_NICKNAMES`` alias. Prefix and substring are switched OFF at the
# call and compound forms (rank 1) are rejected: a store name that only
# *starts with* or *contains* a bootstrap name must not move a row to a club.
# See feedback_matcher_relaxation_audit: the PR lists what this resolves
# that the previous tiered matcher did not (4 names, all diacritic/dash
# spellings) and what it would have stopped resolving without the tie-break
# below (4 names, all correct today).
# ---------------------------------------------------------------------------

def resolve_store_player(
    store_name: str, bootstrap: dict[str, Any]
) -> "dict[str, Any] | None":
    """The bootstrap element *store_name* names, or ``None`` -- never a guess.

    Accepts only a unique ``RANK_EXACT`` match. When several elements tie at
    rank 0, exactly one of which matched on its FPL ``web_name`` (the name
    FPL itself displays the player under), that one is taken: "João Pedro"
    is Chelsea's João Pedro (web_name) even though it is also Costinha's
    legal first name; "Gabriel" is Gabriel Magalhães (web_name) even though
    three other Arsenal/Leeds players are legally a Gabriel. Understat names
    a player the way he is known, so equality with a *display* name
    outranks equality with an incidental first name. Two web_name hits, or
    none among the tied, stay ambiguous and resolve to nothing.
    """
    name = str(store_name or "").strip()
    elements = (bootstrap or {}).get("elements") or []
    teams = (bootstrap or {}).get("teams") or []
    if not name or not elements:
        return None
    try:
        resolution = resolve_player_candidates(
            name, elements, teams, allow_prefix=False, allow_substring=False,
        )
    except Exception:  # noqa: BLE001 — enrichment is best-effort, never raises
        return None
    best = [m for m in resolution.best_matches if m.rank == RANK_EXACT]
    if not best:
        return None
    if len(best) > 1:
        via_web = [m for m in best if m.matched_via == "web_name"]
        if len(via_web) != 1:
            return None
        best = via_web
    chosen_id = best[0].record.id
    return next((el for el in elements if el.get("id") == chosen_id), None)


def _team_short_by_id(bootstrap: dict[str, Any]) -> dict[Any, str]:
    return {
        t.get("id"): str(t.get("short_name") or "")
        for t in ((bootstrap or {}).get("teams") or [])
    }


def _enrich_exploiters(
    exploiters: list[dict[str, Any]], bootstrap: dict[str, Any]
) -> list[dict[str, Any]]:
    """Best-effort FPL enrichment of engine exploiter rows (T4b card).

    Adds ``web_name`` / ``position`` and -- i75 -- the CURRENT club:

    ``team_short``   the bootstrap club when the name resolves exactly
                     (``resolve_store_player``), else the store club bridged
                     through ``_UNDERSTAT_TO_SHORT``;
    ``club_source``  ``"bootstrap"`` or ``"store"`` -- ALWAYS present, so a
                     reader can tell a corrected row from an untouched one;
    ``club_note``    ``"antes en <store club>"`` when the two disagree,
                     else ``None`` -- ALWAYS present (never absent).

    ``team`` (the engine's store club) is left untouched: it is the
    provenance the note refers to. Degrade gracefully: unmatched players
    keep the store name as ``web_name``, ``position: ""`` and the store
    club; a player is never dropped and a club is never invented.
    """
    from .player_signals import position_fact  # noqa: PLC0415

    locale = bootstrap_locale(bootstrap)
    short_by_id = _team_short_by_id(bootstrap)
    out: list[dict[str, Any]] = []
    for entry in exploiters:
        e = dict(entry)
        store_team = str(e.get("team", "") or "")
        store_short = _UNDERSTAT_TO_SHORT.get(store_team.lower(), "")
        el = resolve_store_player(str(e.get("player", "")), bootstrap)
        current_short = str(short_by_id.get(el.get("team"), "") or "") if el is not None else ""
        if el is not None:
            e["web_name"] = str(el.get("web_name") or e.get("player", ""))
            e["position"] = _POSITION_SHORT.get(el.get("element_type"), "")
        else:
            e["web_name"] = str(e.get("player", ""))
            e["position"] = ""
        # The licensed lineups' role, under the player card's own rule: only when the line he mostly starts on is
        # not his FPL one. None otherwise, and the row says FPL's position alone.
        e["played_position"] = position_fact(el, bootstrap) if el is not None else None
        if current_short:
            e["team_short"] = current_short
            e["club_source"] = "bootstrap"
            e["club_note"] = (
                _cat("zonal.club_note", locale, club=store_short or store_team)
                if current_short != store_short else None
            )
        else:
            e["team_short"] = store_short
            e["club_source"] = "store"
            e["club_note"] = None
        out.append(e)
    return out


def _opponent_squad_guard(
    opponent_query: str, bootstrap: dict[str, Any]
) -> "Callable[[str], bool] | None":
    """i75: build the engine's ``currently_at_opponent`` callback.

    Answers "does this store player play for *opponent* NOW?" for every
    player the engine considers -- ~300 league-wide -- so it must be cheap
    for the common "no". A ``resolve_store_player`` call rebuilds the shared
    registry (~70 ms measured on the live 657-element bootstrap), which is
    fine for the handful of ranked rows but not for 300 candidates.

    So: a store name can only resolve at rank 0 to a member of opponent's
    current squad if its normalized form EQUALS one of that member's four
    name fields or a ``KNOWN_NICKNAMES`` alias (the resolver's own rank-0
    condition, same ``normalize_player_name``). Names that fail that exact
    prefilter are a definite ``False`` at set-lookup cost; the few that
    pass are confirmed with the full league-wide resolver, so a name that
    merely equals a squad member's first name ("Kevin" vs Kevin Schade)
    is still judged against every club and comes back ambiguous -> not
    excluded. The prefilter never changes an answer, only skips work.

    Returns ``None`` when the opponent does not resolve in the bootstrap
    or the bootstrap carries no elements (tests / degraded contexts): the
    engine then falls back to store-team exclusion only.
    """
    team = _resolve_team(opponent_query, bootstrap or {})
    elements = (bootstrap or {}).get("elements") or []
    if team is None or not elements:
        return None
    team_id = team.get("id")
    squad = [el for el in elements if el.get("team") == team_id]
    if not squad:
        return None
    squad_ids = {el.get("id") for el in squad}
    exact_keys: set[str] = set()
    for el in squad:
        first = normalize_player_name(el.get("first_name"))
        second = normalize_player_name(el.get("second_name"))
        web = normalize_player_name(el.get("web_name"))
        full = " ".join(part for part in (first, second) if part)
        exact_keys.update(k for k in (web, first, second, full) if k)
    for aliases in KNOWN_NICKNAMES.values():
        for alias in aliases:
            key = normalize_player_name(alias)
            if key:
                exact_keys.add(key)
                exact_keys.add(key.removeprefix("el ").strip())
    cache: dict[str, bool] = {}

    def currently_at_opponent(store_name: str) -> bool:
        if normalize_player_name(store_name) not in exact_keys:
            return False
        if store_name not in cache:
            el = resolve_store_player(store_name, bootstrap)
            cache[store_name] = el is not None and el.get("id") in squad_ids
        return cache[store_name]

    return currently_at_opponent


def _to_store_team(team_query: str, bootstrap: dict[str, Any]) -> str:
    """Best-effort translation of free text into a store (Understat) team name.

    Resolution: bootstrap resolver first (aliases / short names), bridged via
    short_name; falls back to the raw query — the engine matches store names
    case-insensitively, so Understat-style names pass straight through.
    """
    team = _resolve_team(team_query, bootstrap or {})
    if team is not None:
        short = str(team.get("short_name", "")).upper()
        if short in _SHORT_TO_UNDERSTAT:
            return _SHORT_TO_UNDERSTAT[short]
        name = team.get("name")
        if name:
            return str(name)
    return team_query


# ---------------------------------------------------------------------------
# i86 — deterministic subject-team inference for get_zonal_opportunity.
#
# The `team` parameter (i85) is correct when passed, but the orchestrator
# is not reliable about passing it: measured live 2026-09-11, "¿Qué
# jugadores de liverpool pueden explotar las zonas débiles del Fulham?"
# was still dispatched as {opponent: Fulham} with no `team`, even with the
# schema description spelling out exactly that case. A team the user
# literally named is a fact, not a modelling choice, so the handler reads
# the original question (exposed by ask_orchestrated() under the key
# below) and backfills `team` when the question unambiguously names ONE
# team other than the opponent. Anything less than unambiguous -- no other
# team, two other teams, an opponent that didn't resolve -- leaves the
# model's arguments untouched: this must never invent a filter.
# ---------------------------------------------------------------------------

#: Must equal orchestrator.QUESTION_CONTEXT_KEY (pinned by a test; spelled
#: here to avoid importing the orchestrator from a tool module).
_QUESTION_KEY: str = "_question"


def _mentioned_teams(question: str, bootstrap: dict[str, Any]) -> list[dict[str, Any]]:
    """Bootstrap teams named anywhere in *question*, deduped by short_name.

    Matches, all as whole words/phrases:
    - a team's bootstrap ``name`` (case-insensitive);
    - an alias from ``_TEAM_RESOLVE_ALIASES`` (case-insensitive), resolved
      through the same resolver every team tool uses;
    - a ``short_name`` code, UPPERCASE ONLY in the original text ("LIV"),
      because lowercase three-letter codes collide with ordinary words
      ("sun", "new", "lee", "eve", "che").
    """
    teams = (bootstrap or {}).get("teams", []) or []
    q_lower = question.lower()
    # short_name -> (first position in the question, team). Position keeps
    # the result in order of first mention, which matters once several
    # teams are a scope (i89): "arsenal, liverpool y city" lists in that order.
    found: dict[str, tuple[int, dict[str, Any]]] = {}

    def _pos(phrase: str, text: str) -> int | None:
        m = re.search(rf"(?<!\w){re.escape(phrase)}(?!\w)", text)
        return m.start() if m else None

    def _note(short: str, t: dict[str, Any], pos: int) -> None:
        prev = found.get(short)
        if prev is None or pos < prev[0]:
            found[short] = (pos, t)

    for t in teams:
        short = str(t.get("short_name", "") or "")
        name = str(t.get("name", "") or "").lower()
        pos = _pos(name, q_lower) if name else None
        if pos is None and short:
            pos = _pos(short, question)  # UPPERCASE only: matched on the raw text
        if pos is not None:
            _note(short, t, pos)
    for alias, code in _TEAM_RESOLVE_ALIASES.items():
        pos = _pos(alias, q_lower)
        if pos is not None:
            t = _resolve_team(code, bootstrap or {})
            if t is not None:
                _note(str(t.get("short_name", "") or ""), t, pos)
    return [t for _, t in sorted(found.values(), key=lambda pt: pt[0])]


def infer_subject_teams(
    question: str, opponent_query: str, bootstrap: dict[str, Any]
) -> list[str]:
    """Every team, other than *opponent_query*, that *question* names.

    Returns their ``short_name`` codes in order of first mention, or ``[]``
    when the question names no other team, or when the opponent itself
    doesn't resolve (then every mention could be the opponent under another
    name, and guessing would filter to the wrong side).

    i89: several teams are a legitimate scope ("jugadores de arsenal,
    liverpool y manchester city para atacar al brighton" is one ranked
    table with three teams in it), so this no longer bails on 2+.
    """
    if not question:
        return []
    opponent = _resolve_team(opponent_query, bootstrap or {})
    if opponent is None:
        return []
    opp_short = str(opponent.get("short_name", "") or "")
    out: list[str] = []
    for t in _mentioned_teams(question, bootstrap):
        short = str(t.get("short_name", "") or "")
        if short and short != opp_short and short not in out:
            out.append(short)
    return out


def infer_subject_team(
    question: str, opponent_query: str, bootstrap: dict[str, Any]
) -> str | None:
    """Single-team form kept for callers/tests: the one other team named,
    or ``None`` when there are zero or several."""
    found = infer_subject_teams(question, opponent_query, bootstrap)
    return found[0] if len(found) == 1 else None


def _goals_per_game(store_team: str, shots: Any, bootstrap: dict[str, Any]) -> float | None:
    """Goals conceded per match over EXACTLY the matches in the shot store, from FPL's finished scores (own
    goals count: they are in the score). None unless every one of those matches is found: never a partial mean."""
    if not (bootstrap or {}).get("teams") or not (bootstrap or {}).get("events"):
        return None
    from .get_team_results import _live_fixtures  # noqa: PLC0415

    fixtures = _live_fixtures(dict(bootstrap))
    if not fixtures or shots is None:
        return None
    id_by_short = {str(tm.get("short_name") or "").upper(): tm.get("id") for tm in bootstrap["teams"]}

    def team_id(name: Any) -> Any:
        return id_by_short.get(_UNDERSTAT_TO_SHORT.get(str(name).lower(), "").upper())

    scores = {(f.get("team_h"), f.get("team_a")): (f.get("team_h_score"), f.get("team_a_score"))
              for f in fixtures if f.get("finished")}
    mine = shots[(shots["conceding_team"] == store_team) | (shots["shooting_team"] == store_team)]
    conceded: list[int] = []
    for _, rows in mine.groupby("match_id"):
        first = rows.iloc[0]
        at_home = bool(first["is_home_shot"])
        home = first["shooting_team"] if at_home else first["conceding_team"]
        away = first["conceding_team"] if at_home else first["shooting_team"]
        score = scores.get((team_id(home), team_id(away)))
        if score is None or None in score:
            return None
        conceded.append(int(score[1] if home == store_team else score[0]))
    return round(sum(conceded) / len(conceded), 2) if conceded else None


def _add_goals(result: dict[str, Any], subject: str, bootstrap: dict[str, Any]) -> None:
    """Goals conceded onto ``result["level"]`` and its line. Never costs the answer."""
    level = result.get("level")
    if not level:
        return
    try:
        goals = _goals_per_game(result[subject], _load_shots(None), bootstrap)
    except Exception:  # noqa: BLE001
        return
    if goals is None:
        return
    level = {**level, "goals_per_game": goals}
    past = bool((result.get("data_provenance") or {}).get("past_tense"))
    result["level"] = {**level, "line": level_line(level, bootstrap_locale(bootstrap), past)}


def _get_zonal_weakness_handler(
    args:      dict[str, Any],
    bootstrap: dict[str, Any],
) -> dict[str, Any]:
    """Tool-runner handler — delegates to the pure engine. Never raises."""
    team_query = str(args.get("team", "") or "").strip()
    if not team_query:
        return {"status": "not_found", "team": "", "message": "No team given."}
    try:
        result = get_zonal_weakness(
            _to_store_team(team_query, bootstrap),
            live_season=_live_season(bootstrap),
            gw_events=gw_events_of(bootstrap),
            locale=bootstrap_locale(bootstrap),
        )
    except Exception as exc:  # noqa: BLE001 — never raise into the orchestrator
        return {"status": "missing_context", "team": team_query, "message": str(exc)}
    if result["status"] == "not_found":
        result["message"] = f"No zonal data for '{team_query}' in the tactical store."
    elif result["status"] == "missing_context":
        result["message"] = (
            "Tactical (zonal) store not available on this deployment."
        )
    elif result["status"] == "ok":
        # i91: card-shaped enrichment under distinct keys -- `zones` here
        # keeps meaning the existing 6-zone list (LLM narration / callers
        # already depend on that shape); `card_zones` is the 3-in-box-
        # lateral pitch shape the card reads, additive and never colliding.
        # No `exploiters` key is set: the card's extraction function uses
        # its ABSENCE (vs get_zonal_opportunity's always-present, possibly-
        # empty list) as the signal that this is a weakness-only turn, so
        # it renders the pitch without an empty "no matching players" claim
        # nobody asked about.
        _add_goals(result, "team", bootstrap)
        card = zonal_weakness_card_fields(result, bootstrap_locale(bootstrap))
        result["card_zones"] = card["zones"]
        result["card_frontal_zones"] = card["frontal_zones"]
        result["weakness_label"] = card["weakness_label"]
        result["weakness_strength"] = card["weakness_strength"]
    return result


def _team_args(args: dict[str, Any]) -> list[str]:
    """Team scope from the model's arguments, in any of the shapes it may
    send: ``team`` as one name, ``team`` as a comma-separated string,
    ``team`` as a list, or ``teams`` as a list."""
    out: list[str] = []
    for key in ("team", "teams"):
        raw = args.get(key)
        if raw is None:
            continue
        items = raw if isinstance(raw, (list, tuple)) else str(raw).split(",")
        for item in items:
            t = str(item or "").strip()
            if t and t not in out:
                out.append(t)
    return out


#: i90: default lookahead when no team is named and the scope falls back to
#: the fixture calendar (1-5, clamped against MAX_OUTLOOK_HORIZON below).
DEFAULT_OPPORTUNITY_HORIZON: int = 5


def _get_zonal_opportunity_handler(
    args:      dict[str, Any],
    bootstrap: dict[str, Any],
) -> dict[str, Any]:
    """Tool-runner handler — delegates to the pure engine. Never raises."""
    opponent_query = str(args.get("opponent", "") or "").strip()
    if not opponent_query:
        return {"status": "not_found", "opponent": "", "message": "No opponent given."}
    try:
        horizon = int(args.get("horizon", DEFAULT_OPPORTUNITY_HORIZON))
    except (TypeError, ValueError):
        horizon = DEFAULT_OPPORTUNITY_HORIZON
    horizon = max(1, min(horizon, MAX_OUTLOOK_HORIZON))

    team_queries = _team_args(args)
    team_source = "explicit" if team_queries else None
    if not team_queries:
        # i86/i89: the model omitted the team scope; every other team the
        # user's own question names is the scope they asked for.
        inferred = infer_subject_teams(
            str((bootstrap or {}).get(_QUESTION_KEY, "") or ""),
            opponent_query,
            bootstrap,
        )
        if inferred:
            team_queries = inferred
            team_source = "inferred"

    # i90: no team (explicit or inferred) named -> scope defaults to the
    # fixture calendar instead of the whole league. `_fixtures_callback`
    # returns None when the bootstrap carries no team_fixtures/current GW
    # at all, in which case the engine's own "league" branch runs (the
    # unfiltered pre-i90 behaviour) -- never silently invented here.
    fixtures_for_team = (
        _fixtures_callback(bootstrap, horizon) if not team_queries else None
    )

    locale = bootstrap_locale(bootstrap)
    try:
        result = get_zonal_opportunity(
            _to_store_team(opponent_query, bootstrap),
            team=[_to_store_team(t, bootstrap) for t in team_queries] or None,
            fixtures_for_team=fixtures_for_team,
            horizon=horizon,
            live_season=_live_season(bootstrap),
            gw_events=gw_events_of(bootstrap),
            # i75: exclude players who moved TO the opponent since the
            # store was built (the store still lists them under their old
            # club, so the engine alone would rank them against themselves).
            currently_at_opponent=_opponent_squad_guard(opponent_query, bootstrap),
            locale=locale,
        )
    except Exception as exc:  # noqa: BLE001 — never raise into the orchestrator
        return {
            "status": "missing_context", "opponent": opponent_query,
            "message": str(exc),
        }
    if result["status"] == "not_found":
        result["message"] = (
            f"No zonal data for '{opponent_query}' in the tactical store."
        )
    elif result["status"] == "missing_context":
        result["message"] = (
            "Tactical (zonal) store not available on this deployment."
        )
    elif result["status"] == "ok":
        _add_goals(result, "opponent", bootstrap)
        if result.get("exploiters"):
            result["exploiters"] = _enrich_exploiters(result["exploiters"], bootstrap)
        scope_resolution = result.get("scope_resolution")
        tf = result.get("team_filter")
        if tf is not None:
            # Mechanical translation of the engine's scope_resolution --
            # the wrapper never re-derives or second-guesses it.
            if scope_resolution == "fixtures":
                tf["source"] = "fixtures"
            elif scope_resolution == "fixtures_empty_fallback":
                tf["source"] = None
                result["message"] = _cat(
                    "zonal.fixtures_empty", locale, team=opponent_query, horizon=horizon
                )
            else:
                # Provenance of the filter: did the model pass it, or did
                # the handler recover it from the question the model saw?
                tf["source"] = team_source
            # These two messages are about a NAMED team failing to
            # resolve; they don't apply to a derived (fixtures) scope,
            # which never "requested" anything by name and already got
            # its own message above when empty.
            if tf["requested_teams"] and tf["matched"] is None:
                result["message"] = (
                    f"{tf['requested']!r} did not match any team in the tactical "
                    f"store — exploiters/opportunities are empty, not unfiltered."
                )
            elif tf["requested_teams"] and tf.get("unmatched_teams"):
                result["message"] = (
                    f"Scoped to {tf['matched']}; "
                    f"{', '.join(tf['unmatched_teams'])} did not match any team "
                    f"in the tactical store and was ignored."
                )
        elif scope_resolution == "league" and fixtures_for_team is None and not team_queries:
            result["message"] = _cat("zonal.no_calendar", locale)
    return result


GET_ZONAL_WEAKNESS_SPEC = ToolSpec(
    name="get_zonal_weakness",
    description=(
        "Use only when the user asks purely which zones a team concedes in, "
        "with no mention of players or exploiting (those → "
        "get_zonal_opportunity). Where the attacking opportunity is per zone: "
        "xGA/game vs league baseline, owned shot data; penalties "
        "excluded and reported separately. Opportunity read only — no buy/sell advice."
    ),
    parameters={
        "type": "object",
        "properties": {
            "team": {
                "type":        "string",
                "description": "Team name / short_name / alias (e.g. 'Crystal Palace', 'CRY').",
            },
        },
        "required":             ["team"],
        "additionalProperties": False,
    },
    output_schema={
        "type": "object",
        "properties": {
            "status":          {"type": "string"},
            "team":            {"type": "string"},
            "zones":           {"type": "array"},
            "weakest_zones":   {"type": "array"},
            "penalty_context": {"type": "object"},
            "verdict":         {"type": "string"},
            "data_provenance": {"type": "object"},  # i74 season stamp
            "card_zones":        {"type": "array"},   # i91: 3 in-box lateral cells, for the card's pitch view
            "card_frontal_zones": {"type": "array"},  # 3 edge-of-box lateral cells, same shape
            "weakness_label":    {"type": "string"},  # i91
            "level":             {"type": "object"},  # how much: xGA and goals per match, rank, league average, line
            "weakness_strength": {"type": "string"},  # i91: clear | marginal | none
        },
    },
)

GET_ZONAL_OPPORTUNITY_SPEC = ToolSpec(
    name="get_zonal_opportunity",
    description=(
        "Use whenever the user asks who/which players can exploit or attack "
        "an opponent's weak zones — even if the question also asks which "
        "zones they concede. Primary tool for any 'zones + players' question: "
        "where to attack WITH the matched players to exploit each zone. "
        "Opportunity signal only — no buy/sell advice. If the user asks about "
        "a SPECIFIC team's players (e.g. 'which Liverpool players can exploit "
        "Fulham'), pass `team`. Without `team`, do NOT invent one: the ranking "
        "defaults to `opponent`'s own upcoming opponents over the next few "
        "gameweeks (whoever actually plays them soon), not the whole league — "
        "see `horizon`."
    ),
    parameters={
        "type": "object",
        "properties": {
            "opponent": {
                "type":        "string",
                "description": "Opposing team name / short_name / alias whose defence to probe.",
            },
            "team": {
                "type":        "string",
                "description": (
                    "Optional. Team name / short_name / alias to restrict the "
                    "exploiter ranking to — only that team's players are "
                    "considered. For several teams, comma-separate them or "
                    "use `teams`. Omit for an unfiltered, league-wide ranking."
                ),
            },
            "teams": {
                "type":        "array",
                "items":       {"type": "string"},
                "description": (
                    "Optional. Several teams whose players to rank together "
                    "against `opponent` (e.g. the user names Arsenal, Liverpool "
                    "and Man City). Each row carries its team."
                ),
            },
            "horizon": {
                "type":        "integer",
                "description": (
                    "Optional. Only applies when `team`/`teams` are omitted: "
                    "how many upcoming gameweeks of `opponent`'s calendar to "
                    "scope the ranking to (1-5, default 5)."
                ),
            },
        },
        "required":             ["opponent"],
        "additionalProperties": False,
    },
    output_schema={
        "type": "object",
        "properties": {
            "status":          {"type": "string"},
            "opponent":        {"type": "string"},
            "scope_resolution": {"type": "string"},  # i90: explicit | fixtures | fixtures_empty_fallback | league
            "opportunities":   {"type": "array"},
            "zones":           {"type": "array"},   # T4b: 3 in-box lateral cells
            "frontal_zones":   {"type": "array"},   # 3 edge-of-box lateral cells, same shape
            "fit_legend":      {"type": "string"},  # what fit_score means and the small-sample rule, in words
            "exploiters":      {"type": "array"},   # T4b: ranked zone-fit table; i90 adds gameweek/is_home/fixtures under fixture scope; i75: team_short is the CURRENT club, club_source ∈ bootstrap|store, club_note "antes en X" | null
            "exploiters_withheld": {"type": "boolean"},   # true when the data is 4+ GWs old: no player list, the card drops the section
            "team_filter":     {"type": "object"},  # i85–i90: {requested, matched, source, *_teams, fixture_window, fixtures, scheduled_opponents, candidates_per_team}; present when a team scope was given, inferred, or fixture-derived
            "weakness_strength": {"type": "string"},  # i89: clear | marginal | none
            "weakness_label":  {"type": "string"},  # T4b
            "level":           {"type": "object"},  # how much: xGA and goals per match, rank, league average, line
            "verdict":         {"type": "string"},  # T4b
            "penalty_context": {"type": "object"},  # T4b
            "data_provenance": {"type": "object"},   # i74 season stamp
        },
    },
)


# ---------------------------------------------------------------------------
# T-player: player-centric zonal outlook over upcoming fixtures
# ---------------------------------------------------------------------------

#: GW lookahead for the player outlook (a 5-fixture report is a wall of text).
DEFAULT_OUTLOOK_HORIZON: int = 3
MAX_OUTLOOK_HORIZON: int = 5


def _team_to_store_name(team: dict[str, Any]) -> str:
    """Bridge one bootstrap team dict to its Understat store name."""
    short = str(team.get("short_name", "")).upper()
    return _SHORT_TO_UNDERSTAT.get(short) or str(team.get("name", ""))


def _fixtures_callback(
    bootstrap: dict[str, Any], horizon: int,
) -> "Any | None":
    """Build the ``fixtures_for_team`` callback both zonal handlers inject
    into their engines (i90: extracted from the outlook handler so
    ``get_zonal_opportunity`` reuses the exact same bootstrap→store-name
    bridge and window logic rather than a second, possibly-drifting copy).

    Returns ``None`` when ``team_fixtures`` or the current GW are missing
    from *bootstrap* — the caller then knows there's no calendar to scope
    by and should degrade to whatever "no callback" means for it.
    """
    bootstrap = bootstrap or {}
    team_fixtures: dict = bootstrap.get("team_fixtures") or {}
    current_gw = _get_current_gameweek(bootstrap)
    if not team_fixtures or current_gw is None:
        return None

    teams_by_id: dict[int, dict[str, Any]] = {
        int(t["id"]): t for t in bootstrap.get("teams", []) if t.get("id") is not None
    }

    def fixtures_for_team(store_team_name: str) -> list[dict[str, Any]]:
        team_id = next(
            (
                tid for tid, t in teams_by_id.items()
                if _team_to_store_name(t).lower() == store_team_name.lower()
            ),
            None,
        )
        if team_id is None:
            return []
        raw = team_fixtures.get(team_id) or team_fixtures.get(str(team_id)) or []
        window = sorted(
            (f for f in raw
             if current_gw <= int(f.get("gameweek", 0)) < current_gw + horizon),
            key=lambda f: int(f.get("gameweek", 0)),
        )
        out: list[dict[str, Any]] = []
        for f in window:
            opp = teams_by_id.get(int(f.get("opponent_team", 0)))
            out.append({
                "gameweek": int(f.get("gameweek", 0)),
                "opponent": _team_to_store_name(opp) if opp else str(f.get("opponent_team", "?")),
                "is_home": bool(f.get("is_home", False)),
            })
        return out

    return fixtures_for_team


def _card_shots(store_player: str) -> list[dict[str, Any]]:
    """The card's «ver tiros» dots, from the same store profile its zones came from. Best effort."""
    from .player_snapshot_zonal import _STORE_OVERRIDE  # noqa: PLC0415
    from .shot_map import player_shots  # noqa: PLC0415

    try:
        return player_shots(store_player, _STORE_OVERRIDE)
    except Exception:  # noqa: BLE001 -- the zones must not be lost for the dots
        return []


def _with_player_card(
    result: dict[str, Any], bootstrap: dict[str, Any], horizon: int,
) -> dict[str, Any]:
    """Add the card of an ``ok`` outlook, composed by the snapshot card's own
    ``compose_player_zonal`` (same identity, pending-only calendar, old-data
    profile mode). The model's rows, verdict and stamp are then the card's, so
    prose and card cannot disagree. No provable identity or calendar: the
    result is returned as it was and the answer stays text."""
    # Imported here: player_snapshot_zonal imports this module.
    from .player_signals import zone_signal  # noqa: PLC0415
    from .player_snapshot_zonal import compose_player_zonal, element_for_store_player  # noqa: PLC0415

    element = element_for_store_player(result["player"], bootstrap)
    if element is None:
        return result
    composed = compose_player_zonal(element, bootstrap, horizon)
    if composed.zonal is None or composed.store_player != result["player"]:
        return result
    zonal = composed.zonal
    team = next(
        (tm for tm in bootstrap.get("teams") or [] if tm.get("id") == element.get("team")), {}
    )
    position = next(
        (
            str(et.get("singular_name_short") or "")
            for et in bootstrap.get("element_types") or []
            if et.get("id") == element.get("element_type")
        ),
        "",
    )
    link = zone_signal(element, zonal, bootstrap)
    return {
        **result,
        "outlook": zonal["fixtures"],
        "verdict": zonal["verdict"],
        "verdict_kind": zonal["verdict_kind"],
        "data_provenance": zonal["data_provenance"],
        # UI only (orchestrator._MODEL_HIDDEN_FIELDS): the facts above are the card's.
        "card": {
            "id": element.get("id"),
            "web_name": str(element.get("web_name") or result["player"]),
            "team_short": str(team.get("short_name") or ""),
            "position": position,
            "zonal": zonal,
            "signals": [link] if link else [],
            "shots": _card_shots(composed.store_player),
        },
    }


def _get_player_zonal_outlook_handler(
    args:      dict[str, Any],
    bootstrap: dict[str, Any],
) -> dict[str, Any]:
    """Tool-runner handler — delegates to the pure engine. Never raises.

    The engine is bootstrap-agnostic: this wrapper injects a
    ``fixtures_for_team`` callback that reads ``bootstrap["team_fixtures"]``
    and translates opponent ids to Understat store names via the short-name
    bridge.
    """
    player_query = str(args.get("player", "") or "").strip()
    if not player_query:
        return {"status": "not_found", "player": "", "message": "No player given."}
    try:
        horizon = int(args.get("horizon", DEFAULT_OUTLOOK_HORIZON))
    except (TypeError, ValueError):
        horizon = DEFAULT_OUTLOOK_HORIZON
    horizon = max(1, min(horizon, MAX_OUTLOOK_HORIZON))

    fixtures_for_team = _fixtures_callback(bootstrap, horizon)
    if fixtures_for_team is None:
        return {
            "status": "missing_context",
            "player": player_query,
            "message": (
                "No team fixture schedule available "
                "(team_fixtures/current GW not in bootstrap)."
            ),
        }

    try:
        result = get_player_zonal_outlook(
            player_query,
            fixtures_for_team=fixtures_for_team,
            live_season=_live_season(bootstrap),
            gw_events=gw_events_of(bootstrap),
            locale=bootstrap_locale(bootstrap),
        )
    except Exception as exc:  # noqa: BLE001 — never raise into the orchestrator
        return {"status": "missing_context", "player": player_query, "message": str(exc)}

    if result["status"] == "not_found":
        result["message"] = (
            f"No shot profile for '{player_query}' in the tactical store "
            f"(needs >=10 non-penalty shots this season)."
        )
    elif result["status"] == "ambiguous":
        result["message"] = (
            f"Multiple players match '{player_query}': "
            f"{', '.join(result.get('candidates', []))}."
        )
    elif result["status"] == "missing_context" and "message" not in result:
        result["message"] = (
            "Tactical store or upcoming fixtures unavailable for this player."
        )
    if result["status"] == "ok":
        try:
            result = _with_player_card(result, bootstrap, horizon)
        except Exception:  # noqa: BLE001 -- the card must not cost the text answer
            pass
    return result


GET_PLAYER_ZONAL_OUTLOOK_SPEC = ToolSpec(
    name="get_player_zonal_outlook",
    description=(
        "Use when the subject is a specific named player and whether his "
        "upcoming fixtures suit him zonally (do the next opponents' weak "
        "zones fit the player's shot profile). Per-GW favorable/neutral "
        "matchup read over the next 1-5 fixtures. Opportunity signal only — "
        "no buy/sell advice."
    ),
    parameters={
        "type": "object",
        "properties": {
            "player": {
                "type":        "string",
                "description": "Player name as known (e.g. 'Saka', 'Bukayo Saka').",
            },
            "horizon": {
                "type":        "integer",
                "description": "Upcoming GWs to analyse (1-5, default 3).",
            },
        },
        "required":             ["player"],
        "additionalProperties": False,
    },
    output_schema={
        "type": "object",
        "properties": {
            "status":       {"type": "string"},
            "player":       {"type": "string"},
            "team":         {"type": "string"},
            "player_zones": {"type": "array"},
            "outlook":      {"type": "array"},
            "verdict":      {"type": "string"},
            "verdict_kind": {"type": "string"},
            "card":         {"type": "object"},  # UI only
            "data_provenance": {"type": "object"},  # i74 season stamp
        },
    },
)


TOOL_REGISTRY.register(GET_ZONAL_WEAKNESS_SPEC, _get_zonal_weakness_handler)
TOOL_REGISTRY.register(GET_ZONAL_OPPORTUNITY_SPEC, _get_zonal_opportunity_handler)
TOOL_REGISTRY.register(GET_PLAYER_ZONAL_OUTLOOK_SPEC, _get_player_zonal_outlook_handler)
