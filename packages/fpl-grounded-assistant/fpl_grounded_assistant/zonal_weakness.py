"""
fpl_grounded_assistant.zonal_weakness
=====================================
Tactical track (T2a) — zonal defensive-weakness engine.

Pure and deterministic — no LLM, no tool registry, no network. Reads the
owned tactical parquet store built by ``packages/fpl-tactical`` (shot events;
the store keeps Understat's coordinate frame whichever source filled it) and turns it into a **relative** zonal-weakness signal. The
tool wrapper (T2b, ``zonal_weakness_tool.py``) is where ``TOOL_REGISTRY``
is touched — mirroring the ``fixture_outlook`` engine/tool split of Track D.

The signal is relative, never absolute
--------------------------------------
Central in-box zones dominate raw xGA for every team in the league (PoC,
2026-07-02: league avg in-box xGA/game — left 0.079 · central 1.159 ·
right 0.081), so raw zone totals say nothing about a *particular* defence.
The only meaningful signal is **deviation from the league baseline per
zone** (``delta_vs_avg``). Verdicts are Spanish, opportunity/weakness-framed
only — advice framing (buy/sell/captain) stays owned by the deterministic
advice engines.

Zone grid (locked from the PoC — do not re-derive; handedness corrected)
-------------------------------------------------------------------------
Depth from Understat ``x``: ``in-box`` if x ≥ 0.84; ``edge-of-box`` if
0.70 ≤ x < 0.84; long-range shots are ignored as noise. Lateral from
Understat ``y``: ``right`` if y < 0.36; ``left`` if y > 0.64; else
``central``. Penalties are excluded from zonal aggregation (their xGA is
reported separately as context).

Coordinate orientation (flank-mirror fix, 2026-07-09)
-----------------------------------------------------
Understat's ``y`` axis grows toward the attacker's LEFT: the low band
(y < 0.36) is the attacker's RIGHT flank, the high band (y > 0.64) the
attacker's LEFT. The original T2a code had this mirrored ("left" for
y < 0.36) — proven wrong with known-flank players (right-siders
Saka/Salah/Bowen cluster in the low band; left-winger Mitoma in the high
band). The flank regression tests in test_zonal_weakness.py pin the
corrected orientation so it cannot silently re-invert.

The whole surface speaks ONE frame — the attacker/opportunity frame ("the
flank you attack down"): zone labels, verdicts ("ataca por la derecha"),
and the card's pitch view all agree. There is no defender-frame flip
anywhere anymore.

This is **zone-of-finish**, not buildup-flank: it says where conceded
chances are struck from, not which flank the attacking moves came down
(buildup-flank needs event-sequence data — Tier-2 FotMob, T3 follow-up).
"""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path
from typing import Any, Callable, Sequence

import pandas as pd

try:
    from .catalogue import t
    from .locale_types import Locale, DEFAULT_LOCALE
except ImportError:  # standalone load (tests load this file bypassing the package)
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    from catalogue import t  # type: ignore[no-redef]
    from locale_types import Locale, DEFAULT_LOCALE  # type: ignore[no-redef]

# ---------------------------------------------------------------------------
# sys.path shim — mirror owned_store_fallback.py's pattern so the shared
# fpl_tactical constants/paths are importable without pyproject changes.
# ---------------------------------------------------------------------------
_HERE = os.path.dirname(os.path.abspath(__file__))         # fpl_grounded_assistant/
_PKG  = os.path.dirname(_HERE)                             # fpl-grounded-assistant/
_PKGS = os.path.dirname(_PKG)                              # packages/
_FPL_TACTICAL = os.path.join(_PKGS, "fpl-tactical")

if _FPL_TACTICAL not in sys.path:
    sys.path.insert(0, _FPL_TACTICAL)

# If fpl-tactical is not on disk this module still loads; every public
# function then degrades to status="missing_context" (the store cannot be
# located without fpl_tactical.paths either, so the two go together).
try:
    from fpl_tactical import PENALTY_SITUATION  # type: ignore[import]
    from fpl_tactical.paths import (  # type: ignore[import]
        CURRENT_SEASON,
        latest_pointer_path,
        shots_parquet_path,
    )
    _FPL_TACTICAL_AVAILABLE = True
except ImportError:
    _FPL_TACTICAL_AVAILABLE = False
    PENALTY_SITUATION = None  # type: ignore[assignment]
    latest_pointer_path = None  # type: ignore[assignment]
    # fpl-tactical itself unavailable — fall back to the single source of
    # truth directly rather than a second, possibly-drifting literal copy.
    _FPL_DATA_CORE = os.path.join(_PKGS, "fpl-data-core")
    if _FPL_DATA_CORE not in sys.path:
        sys.path.append(_FPL_DATA_CORE)
    from fpl_data_core.season_registry import CURRENT_SEASON  # type: ignore[import] # noqa: E402


# ---------------------------------------------------------------------------
# Public constants
# ---------------------------------------------------------------------------

#: Locked zone grid thresholds (PoC 2026-07-02 — do not re-derive).
IN_BOX_MIN_X: float = 0.84
EDGE_MIN_X: float = 0.70
# Lateral bands (attacker frame; Understat y grows toward the attacker's
# LEFT — flank-mirror fix 2026-07-09): low band = right flank, high = left.
RIGHT_MAX_Y: float = 0.36
LEFT_MIN_Y: float = 0.64

#: All zone keys, attacker-perspective lateral labels.
ZONES: tuple[str, ...] = tuple(
    f"{depth} / {lat}"
    for depth in ("in-box", "edge-of-box")
    for lat in ("left", "central", "right")
)

#: A player "operates" in a zone when at least this share of their own
#: non-penalty xG comes from it (T2c opportunity matcher).
PLAYER_ZONE_XG_SHARE_THRESHOLD: float = 0.25

#: Minimum non-penalty shots before a player's zone profile is trusted.
MIN_PLAYER_SHOTS: int = 10

#: Team-scoped gates (i87). When get_zonal_opportunity is asked about ONE
#: team's players, the pool is ~eight attackers and the job is to rank them
#: against each other, not to find league standouts -- so the league gates
#: above are replaced by "any non-penalty shot, any zoned xG". Each row then
#: carries ``n_shots`` / ``zone_share`` / ``sample`` so the thinness is
#: visible instead of gated away. Never applied to the league-wide ranking.
TEAM_SCOPED_MIN_PLAYER_SHOTS: int = 1
TEAM_SCOPED_ZONE_SHARE_THRESHOLD: float = 0.0

#: i88 -- shot origin. Understat's non-penalty situations, as soccerdata
#: stores them. A player's zone profile keeps ALL of these (a centre-back's
#: far-post header from a corner is a real way to exploit a leaky left side
#: of the box), but each exploiter row says WHICH: ``origin`` is
#: ``open_play`` / ``set_piece`` / ``mixed`` from the set-piece share of the
#: player's xG in the zone that ranked them. Found 2026-09-11: Virgil van
#: Dijk ranked #2 "por la izquierda" against Fulham on two corner headers,
#: framed like a winger -- true signal, wrong story.
SET_PIECE_SITUATIONS: frozenset[str] = frozenset({
    "From Corner", "Set Piece", "Direct Freekick",
})
#: Above this set-piece share of the zone's xG the row is ``set_piece``;
#: below ``1 - ORIGIN_SET_PIECE_SHARE`` it is ``open_play``; between, ``mixed``.
ORIGIN_SET_PIECE_SHARE: float = 0.6

#: Max players listed per weak zone in get_zonal_opportunity.
TOP_PLAYERS_PER_ZONE: int = 5

#: Number of weakest zones surfaced (top by delta_vs_avg).
TOP_WEAK_ZONES: int = 2

#: T4b card — zone coding: "opp" marks the single best zone (see ``_top_weak``), "warm" any other zone above the
#: average, "cool" the rest. The percentages also set the verdict's strength, read on the best zone, from
#: ``pct_over_avg = (xga_per_game / league_avg − 1) × 100``. "opp" = clearly
#: above league average (your best zone), "warm" = slightly above, "cool" =
#: at/below. Hand-tuned card heuristic, not a scoring-engine signal.
OPPORTUNITY_OPP_MIN_PCT: float = 15.0
OPPORTUNITY_WARM_MIN_PCT: float = 1.0

#: T4b zone-fit score scale. ``fit_score`` normalises the ranking value
#: ``zone_share × total_xg × delta_vs_avg`` to 0–10 across the
#: returned exploiters (10.0 = this answer's best zone/profile cross). The
#: delta weight is multiplicative so a modest scorer who concentrates xG in
#: a clearly-weak zone (+70%) outranks a volume scorer in a barely-weak one
#: (+2%) — the zone edge is the signal, volume only breaks it. Relative
#: within one answer — never comparable across questions.
FIT_SCORE_MAX: float = 10.0

#: A row needs this many of the player's shots IN the ranked zone. Below it the share and the score rest on too few
#: shots to compare: the row goes last, is marked ``sample: "thin"`` and carries no ``fit_score``.
MIN_ZONE_SHOTS: int = 5

#: Max exploiters returned for the card table (across all weak zones).
TOP_EXPLOITERS: int = 5

#: i90 A1: with 2+ named/matched teams, the cut is no longer one global
#: top-N (which can starve a named team down to zero rows) but up to this
#: many per team, capped overall at TOP_EXPLOITERS_MULTI. With 0-1 teams,
#: behaviour is byte-identical to the pre-i90 single top-N cut.
TOP_EXPLOITERS_PER_TEAM: int = 3
TOP_EXPLOITERS_MULTI: int = 15

#: Attacker-frame lateral label → "the flank you attack down", in Spanish.
#: One frame everywhere — no defender-side flip (see orientation section).
def _side(lat: str, locale: Locale) -> str:
    return t(f"zonal.side.{lat}", locale)


def _depth(depth: str, locale: Locale) -> str:
    return t(f"zonal.depth.{depth}", locale)


def zone_of(x: float, y: float) -> str | None:
    """Return the zone key for a shot at Understat (x, y), or None if long-range."""
    if x >= IN_BOX_MIN_X:
        depth = "in-box"
    elif x >= EDGE_MIN_X:
        depth = "edge-of-box"
    else:
        return None
    if y < RIGHT_MAX_Y:
        lat = "right"
    elif y > LEFT_MIN_Y:
        lat = "left"
    else:
        lat = "central"
    return f"{depth} / {lat}"


# ---------------------------------------------------------------------------
# Store access
# ---------------------------------------------------------------------------

def _load_shots(store: Any) -> pd.DataFrame | None:
    """Resolve *store* into the shots DataFrame, or None when unavailable.

    *store* may be a pandas DataFrame (tests), a path to the season parquet,
    or None → the default owned-store location for CURRENT_SEASON.
    """
    if isinstance(store, pd.DataFrame):
        return store if len(store) else None
    if store is None:
        if not _FPL_TACTICAL_AVAILABLE:
            return None
        path = shots_parquet_path(CURRENT_SEASON)
    else:
        path = Path(store)
    if not path.exists():
        return None
    df = pd.read_parquet(path)
    return df if len(df) else None


def _non_penalty(shots: pd.DataFrame) -> pd.DataFrame:
    """Drop penalties using the shared fpl_tactical constant."""
    return shots[shots["situation"] != PENALTY_SITUATION]


# ---------------------------------------------------------------------------
# Data provenance (i74) — every zonal answer names the season of its data
# ---------------------------------------------------------------------------
#
# Two rules make this a real provenance stamp instead of a tautology; both are
# pinned by mutation-killed tests in test_zonal_provenance.py.
#
#   1. WHAT THE STAMP SAYS comes from the on-disk pointer's own ``season``
#      field, never from CURRENT_SEASON. CURRENT_SEASON only *locates* the
#      store (it is the store key by construction), so a stamp sourced from it
#      could never disagree with the path — it would keep claiming the live
#      season over an empty, half-copied or mis-stamped parquet, because it
#      never looks at the content. When the pointer is absent or carries no
#      season we say so ("desconocida"); we never fall back to CURRENT_SEASON.
#
#   2. WHAT IT IS COMPARED AGAINST is the live season derived from the FPL
#      bootstrap (``fpl_historical.season_guard.derive_live_season``), never
#      CURRENT_SEASON. The store key IS CURRENT_SEASON, so comparing the two
#      reports "up to date" always — including today (2026-09-07: store
#      2025-2026, three gameweeks of 2026-2027 already played), which is
#      precisely the case the warning exists to catch. The comparison happens
#      in the tool wrappers, which are the layer that holds the bootstrap; the
#      engine accepts ``live_season`` and stays bootstrap-agnostic.
#
# Policy is DECLARE, never reject: a season mismatch downgrades the stamp, it
# never downgrades ``status`` to missing_context. Refusing would take the whole
# zonal surface offline until the season rotation (i73) lands.

#: Below this many stored matches the league baseline is too thin to trust —
#: a legitimately-stamped current-season store with only a few gameweeks in it
#: (exactly what the i73 rotation will create) says true things about its
#: season and still cannot support a league-relative signal. ~10 gameweeks of
#: a 20-team league; a full season is 380.
MIN_TRUSTWORTHY_MATCHES: int = 100

#: A full round of a 20-team league. Used only to translate the store's raw
#: (league-wide) match count into gameweeks for the "thin" label -- "sólo 30
#: partidos" reads as "this team has only played 30 matches," which is
#: wrong and alarming; "sólo 3 jornadas" says what's actually true.
MATCHES_PER_FULL_GAMEWEEK: int = 10


def _season_label(season: str) -> str:
    """``"2025-2026"`` -> ``"2025-26"`` for display; unknown shapes pass through."""
    parts = season.split("-")
    if len(parts) == 2 and len(parts[0]) == 4 and len(parts[1]) == 4:
        return f"{parts[0]}-{parts[1][2:]}"
    return season


def _read_pointer(store: Any) -> dict[str, Any] | None:
    """Return the provenance pointer describing the shots *store* resolves to.

    Mirrors ``_load_shots``'s resolution so the stamp always describes the
    bytes actually read: the owned store's ``_tactical_latest.json`` when
    *store* is None, the sibling pointer when *store* is a parquet path, and
    None for an in-memory DataFrame (tests / the nested call inside
    ``get_zonal_opportunity``) which carries no provenance at all.
    """
    if isinstance(store, pd.DataFrame):
        return None
    if store is None:
        if not _FPL_TACTICAL_AVAILABLE or latest_pointer_path is None:
            return None
        path = latest_pointer_path(CURRENT_SEASON)
    else:
        path = Path(store).parent / "_tactical_latest.json"
    if not path.exists():
        return None
    try:
        pointer = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return pointer if isinstance(pointer, dict) else None


#: Honest age of the data (Leo, 2026-11-24). Counted in finished gameweeks
#: between the newest stored shot and the newest finished gameweek.
#: From STAMP_BEHIND_GWS the stamp says «datos hasta la GW8 · 26 oct»; from
#: PAST_BEHIND_GWS verdicts are worded in the past and the fixture cell
#: offers no zonal tap. Tables stay, labelled.
STAMP_BEHIND_GWS: int = 2
PAST_BEHIND_GWS: int = 4


def gw_events_of(bootstrap: dict[str, Any] | None) -> list[dict[str, Any]] | None:
    """The slice of the FPL bootstrap the age stamp needs, or None.

    ``[{"id", "deadline_time", "finished"}]``. Passed down instead of the
    whole bootstrap so the engine stays bootstrap-agnostic.
    """
    try:
        events = (bootstrap or {}).get("events")
        if not events:
            return None
        return [
            {"id": e["id"], "deadline_time": e.get("deadline_time"), "finished": bool(e.get("finished"))}
            for e in events
            if isinstance(e, dict) and "id" in e
        ]
    except Exception:  # noqa: BLE001
        return None


def _gw_of_date(date_str: str, events: list[dict[str, Any]]) -> int | None:
    """Gameweek whose window (its deadline up to the next deadline) holds *date_str*.

    Window-based, not ``n_matches // 10``: a double gameweek or a postponed
    match does not shift it. Shot dates are kickoff times, and a match
    always kicks off after its gameweek's deadline.
    """
    try:
        day = str(date_str)[:19].replace(" ", "T")
        best = None
        for e in sorted(events, key=lambda e: e["id"]):
            deadline = str(e.get("deadline_time") or "")[:19]
            if deadline and deadline <= day:
                best = e["id"]
        return best
    except Exception:  # noqa: BLE001
        return None


def _data_age(
    pointer: dict[str, Any] | None, shots: pd.DataFrame | None, events: list[dict[str, Any]] | None
) -> dict[str, Any] | None:
    """``{"data_gw", "date", "behind"}`` for the stored shots, or None when unknowable."""
    if not events:
        return None
    newest = (pointer or {}).get("newest_shot_date")
    if not newest and shots is not None and len(shots) and "date" in shots.columns:
        newest = str(shots["date"].max())
    if not newest:
        return None
    data_gw = _gw_of_date(str(newest), events)
    last_done = max((e["id"] for e in events if e.get("finished")), default=None)
    if data_gw is None or last_done is None:
        return None
    return {"data_gw": data_gw, "date": str(newest)[:10], "behind": max(0, last_done - data_gw)}


def build_data_provenance(
    pointer: dict[str, Any] | None,
    live_season: str | None,
    locale: Locale = DEFAULT_LOCALE,
    data_age: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Build the season stamp from *pointer* content vs the *live_season*.

    ``season`` is read out of the pointer file itself (rule 1 above);
    ``live_season`` must come from ``derive_live_season(bootstrap)`` (rule 2).
    ``status`` is one of:

    ``current``      pointer season == live season, with enough matches stored;
    ``stale_season`` pointer season != live season — the loud case;
    ``aged``         right season, but the newest stored shot is
                     ``STAMP_BEHIND_GWS`` or more finished gameweeks behind
                     (needs *data_age*; wins over ``thin``: it says since when);
    ``thin``         right season, but under ``MIN_TRUSTWORTHY_MATCHES``;
    ``unverified``   season known but no live season to check it against;
    ``unknown``      the store declares no season at all.

    Never raises and never guesses: an absent pointer yields ``unknown``,
    it does not silently adopt CURRENT_SEASON.
    """
    season = (pointer or {}).get("season")
    season = str(season) if season else None
    n_matches = (pointer or {}).get("n_matches")
    n_shots = (pointer or {}).get("n_shots")

    prov: dict[str, Any] = {
        "season": season,
        "season_label": _season_label(season) if season else None,
        "live_season": live_season,
        "live_season_label": _season_label(live_season) if live_season else None,
        "ingested_at": (pointer or {}).get("ingested_at"),
        "n_matches": int(n_matches) if isinstance(n_matches, (int, float)) else None,
        "n_shots": int(n_shots) if isinstance(n_shots, (int, float)) else None,
    }

    if season is None:
        prov["status"] = "unknown"
        prov["is_current"] = False
        prov["label"] = t("zonal.prov_unknown", locale)
    elif live_season is None:
        prov["status"] = "unverified"
        prov["is_current"] = False
        prov["label"] = t("zonal.prov_unverified", locale, label=prov["season_label"])
    elif season != live_season:
        prov["status"] = "stale_season"
        prov["is_current"] = False
        prov["label"] = t(
            "zonal.prov_stale", locale, label=prov["season_label"], live=prov["live_season_label"]
        )
    elif data_age is not None and data_age["behind"] >= STAMP_BEHIND_GWS:
        day = int(data_age["date"][8:10])
        month = t(f"zonal.mon.{int(data_age['date'][5:7])}", locale)
        prov["status"] = "aged"
        prov["is_current"] = True
        prov["label"] = t("zonal.prov_aged", locale, gw=data_age["data_gw"], day=day, month=month)
    elif prov["n_matches"] is not None and prov["n_matches"] < MIN_TRUSTWORTHY_MATCHES:
        prov["status"] = "thin"
        prov["is_current"] = True
        n_gameweeks = max(1, prov["n_matches"] // MATCHES_PER_FULL_GAMEWEEK)
        unit = t("zonal.gw_one" if n_gameweeks == 1 else "zonal.gw_many", locale)
        prov["label"] = t(
            "zonal.prov_thin", locale, label=prov["season_label"], n=n_gameweeks, unit=unit
        )
    else:
        prov["status"] = "current"
        prov["is_current"] = True
        prov["label"] = t("zonal.prov_current", locale, label=prov["season_label"])
    if data_age is not None:
        prov["data_through_gw"] = data_age["data_gw"]
        prov["data_through_date"] = data_age["date"]
        prov["gws_behind"] = data_age["behind"]
        prov["past_tense"] = data_age["behind"] >= PAST_BEHIND_GWS
    return prov


def _provenance_for(
    store: Any,
    live_season: str | None,
    locale: Locale = DEFAULT_LOCALE,
    gw_events: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Convenience: read the pointer for *store* and stamp it.

    With *gw_events* (``gw_events_of(bootstrap)``) the stamp also says how old
    the data is, from the newest stored shot date. Same rule for any source.
    """
    pointer = _read_pointer(store)
    data_age = None
    if gw_events:
        shots = None
        if not (pointer or {}).get("newest_shot_date"):
            try:
                shots = _load_shots(store)
            except Exception:  # noqa: BLE001
                shots = None
        data_age = _data_age(pointer, shots, gw_events)
    return build_data_provenance(pointer, live_season, locale, data_age)


# ---------------------------------------------------------------------------
# Aggregation
# ---------------------------------------------------------------------------

def compute_team_zone_profiles(
    shots: pd.DataFrame, *, min_x: float = EDGE_MIN_X
) -> dict[str, dict[str, dict[str, float]]]:
    """Per-team defensive zone profiles from normalized shot rows.

    Returns ``{team: {zone: {"shots": n, "xga": x, "goals": g, "games": m}}}``
    with every team carrying all zones (zero-filled) so downstream baselines
    average correctly. Penalties are excluded; ``games`` counts the team's
    distinct matches in the store (including matches with no in-zone shots).
    """
    games = shots.groupby("conceding_team")["match_id"].nunique()
    np_shots = _non_penalty(shots)

    profiles: dict[str, dict[str, dict[str, float]]] = {
        team: {
            zone: {"shots": 0, "xga": 0.0, "goals": 0, "games": int(n_games)}
            for zone in ZONES
        }
        for team, n_games in games.items()
    }
    for row in np_shots.itertuples(index=False):
        if row.x < min_x:
            continue
        zone = zone_of(row.x, row.y)
        if zone is None:
            continue
        cell = profiles[row.conceding_team][zone]
        cell["shots"] += 1
        cell["xga"] += float(row.xg)
        cell["goals"] += 1 if row.result == "Goal" else 0
    return profiles


def compute_league_baseline(
    profiles: dict[str, dict[str, dict[str, float]]],
) -> dict[str, float]:
    """League mean xGA/game per zone across all teams in *profiles*."""
    if not profiles:
        return {}
    baseline: dict[str, float] = {}
    for zone in ZONES:
        per_game = [
            team_zones[zone]["xga"] / team_zones[zone]["games"]
            for team_zones in profiles.values()
            if team_zones[zone]["games"] > 0
        ]
        baseline[zone] = sum(per_game) / len(per_game) if per_game else 0.0
    return baseline


def compute_team_levels(shots: pd.DataFrame) -> dict[str, dict[str, float]]:
    """``{team: {"xga": per match, "matches": n}}``: HOW MUCH each team concedes, beside the zones' WHERE.

    Every shot counts (all depths, penalties included); a team's matches are those it appears in on either side.
    """
    conceded = shots.groupby("conceding_team")["xg"].sum()
    sides = pd.concat([shots[["conceding_team", "match_id"]].set_axis(["team", "match_id"], axis=1),
                       shots[["shooting_team", "match_id"]].set_axis(["team", "match_id"], axis=1)])
    matches = sides.groupby("team")["match_id"].nunique()
    return {str(team): {"xga": float(conceded.get(team, 0.0)) / int(n), "matches": int(n)}
            for team, n in matches.items()}


def _rank_text(rank: int, from_bottom: int, teams: int, locale: Locale) -> str:
    """``8.º más alto`` in the top half, ``2.º más bajo`` / ``el más bajo de 20`` below it. *rank* 1 concedes
    most; *from_bottom* 1 concedes least (counted apart, so ties read right from either end)."""
    top = rank <= teams // 2
    place = rank if top else from_bottom
    if place == 1:
        return t("zonal.rank_first" if top else "zonal.rank_last", locale, teams=teams)
    suffix = "th" if 10 <= place % 100 <= 20 else {1: "st", 2: "nd", 3: "rd"}.get(place % 10, "th")
    return t("zonal.rank_nth" if top else "zonal.rank_nth_low", locale, n=place, ordinal=f"{place}{suffix}")


def level_line(level: dict[str, Any], locale: Locale = DEFAULT_LOCALE, past: bool = False) -> str:
    """The card's and the text answer's one line. Dot decimals in both languages."""
    line = t("zonal.level_past" if past else "zonal.level", locale, xga=f"{level['xga_per_game']:.2f}",
             rank=level["rank_text"], avg=f"{level['league_avg']:.2f}")
    if level.get("goals_per_game") is not None:
        line += " · " + t("zonal.level_goals", locale, goals=f"{level['goals_per_game']:.1f}")
    return line


def team_level(levels: dict[str, dict[str, float]], team: str, locale: Locale = DEFAULT_LOCALE,
               past: bool = False) -> dict[str, Any] | None:
    """*team*'s level among *levels*, or None when it is not there. Goals are added by whoever holds FPL data."""
    mine = levels.get(team)
    if mine is None:
        return None
    average = sum(v["xga"] for v in levels.values()) / len(levels)
    rank = 1 + sum(v["xga"] > mine["xga"] for v in levels.values())
    from_bottom = 1 + sum(v["xga"] < mine["xga"] for v in levels.values())
    level: dict[str, Any] = {
        "xga_per_game": round(mine["xga"], 2), "league_avg": round(average, 2), "rank": rank,
        "teams": len(levels), "matches": mine["matches"], "above_average": mine["xga"] > average,
        "goals_per_game": None, "rank_text": _rank_text(rank, from_bottom, len(levels), locale),
    }
    level["line"] = level_line(level, locale, past)
    return level


def _match_team(name: str, teams: list[str]) -> str | None:
    """Case-insensitive exact match of *name* against stored team names."""
    lowered = name.strip().lower()
    for team in teams:
        if team.lower() == lowered:
            return team
    return None


def _split_zone(zone: str) -> tuple[str, str]:
    depth, lat = zone.split(" / ")
    return depth, lat


def _pct_over_avg(per_game: float, league_avg: float) -> float:
    """Deviation from the league baseline as a percentage (T4b card).

    ``league_avg <= 0`` cannot be divided through: 0 conceded against a 0
    baseline is no signal (0.0); anything conceded against a 0 baseline is
    capped at +100.0 rather than exploding.
    """
    if league_avg <= 0:
        return 0.0 if per_game <= 0 else 100.0
    return round((per_game / league_avg - 1.0) * 100.0, 1)


def _top_weak(weakest: list[dict[str, Any]]) -> dict[str, Any] | None:
    """THE best zone, the one rule every surface uses: the most extra chances (xG) per match over the league
    (``delta_vs_avg``; *weakest* is sorted by it) among zones at least ``OPPORTUNITY_WARM_MIN_PCT`` above it. The
    percentage is its label, never what ranks it: a high percentage of very little is not the best zone."""
    return next((z for z in weakest if z["delta_vs_avg"] > 0
                 and _pct_over_avg(z["xga_per_game"], z["league_avg"]) >= OPPORTUNITY_WARM_MIN_PCT), None)


def _higher_pct_elsewhere(zones: list[dict[str, Any]]) -> bool:
    """Some zone's percentage would read as clear. With a best zone under that, "no zone is clearly above average"
    would be false."""
    return any(_pct_over_avg(z["xga_per_game"], z["league_avg"]) >= OPPORTUNITY_OPP_MIN_PCT for z in zones)


def weakness_strength(weakest: list[dict[str, Any]]) -> str:
    """``clear`` / ``marginal`` / ``none`` from the top weak zone's pct.

    i89: a lone exploiter under a +2% zone was being served with the same
    framing as a +70% one (found 2026-09-11, Sunderland: the only zone above
    average was in-box/left at +1.8%, one player in the league cleared the
    gate there, and the card presented him as if the read were strong).
    Thresholds are the card's own opportunity coding: ``clear`` = the top
    zone would shade "opp", ``marginal`` = it would shade "warm".
    """
    top = _top_weak(weakest)
    if top is None:
        return "none"
    pct = _pct_over_avg(top["xga_per_game"], top["league_avg"])
    if pct >= OPPORTUNITY_OPP_MIN_PCT:
        return "clear"
    if pct >= OPPORTUNITY_WARM_MIN_PCT:
        return "marginal"
    return "none"


def _weakness_label(weakest: list[dict[str, Any]], locale: Locale = DEFAULT_LOCALE, high: bool = False) -> str:
    """Card pill label from the top genuinely-weak zone's depth and strength."""
    top = _top_weak(weakest)
    strength = weakness_strength(weakest)
    if top is None or strength == "none":
        return t("zonal.label_none_high" if high else "zonal.label_none", locale)
    depth, _ = _split_zone(top["zone"])
    return t(f"zonal.label_{'clear' if strength == 'clear' else 'marginal'}.{depth}", locale)


def _opportunity_verdict(
    team: str, weakest: list[dict[str, Any]], locale: Locale = DEFAULT_LOCALE, past: bool = False,
    high: bool = False, higher_pct: bool = False,
) -> str:
    """Spanish card verdict — attacker/opportunity frame ("ataca por…"),
    headline pct included. Never "débil por", never buy/sell. A marginal
    read says so FIRST, then names the least-bad zone."""
    # ``high``: the team concedes more than average IN TOTAL. "No weak zone" must then never read as "no problem".
    top = _top_weak(weakest)
    strength = weakness_strength(weakest)
    sfx = "_past" if past else ""
    if top is None or strength == "none":
        return t(f"zonal.verdict_none{'_high' if high else ''}{sfx}", locale, team=team)
    depth, lat = _split_zone(top["zone"])
    pct = _pct_over_avg(top["xga_per_game"], top["league_avg"])
    kind = ("marginal_high" if high else "marginal") if strength == "marginal" else "clear"
    if strength == "marginal" and higher_pct:
        kind = "best_small_pct"
    key = f"zonal.verdict_{kind}{sfx}"
    return t(key, locale, team=team, side=_side(lat, locale), depth=_depth(depth, locale), pct=pct)


def _weakness_verdict(
    team: str, weakest: list[dict[str, Any]], locale: Locale = DEFAULT_LOCALE, past: bool = False,
    high: bool = False, higher_pct: bool = False,
) -> str:
    """Spanish one-liner for the text tool — same attacker/opportunity
    frame as the card ("ataca por…"). Never buy/sell."""
    sfx = "_past" if past else ""
    above = [z for z in weakest if z["delta_vs_avg"] > 0]
    if not above or weakness_strength(weakest) == "none":
        return t(f"zonal.verdict_none{'_high' if high else ''}{sfx}", locale, team=team)
    if weakness_strength(weakest) == "marginal":
        return _opportunity_verdict(team, weakest, locale, past, high, higher_pct)
    parts = []
    for zone_row in above:
        depth, lat = _split_zone(zone_row["zone"])
        parts.append(f"{_side(lat, locale)} {_depth(depth, locale)}")
    return t(f"zonal.verdict_multi{sfx}", locale, team=team, parts=t("zonal.and", locale).join(parts))


# ---------------------------------------------------------------------------
# Public entry points
# ---------------------------------------------------------------------------

def get_zonal_weakness(
    team: str, *, store: Any = None, live_season: str | None = None, gw_events: list[dict[str, Any]] | None = None,
    locale: Locale = DEFAULT_LOCALE,
) -> dict[str, Any]:
    """Relative zonal-weakness read for one team's defence.

    Returns ``status ∈ {ok, not_found, missing_context}``; on ok, each zone
    row carries ``xga_per_game``, the ``league_avg`` for that zone, the
    ``delta_vs_avg`` deviation (the signal — positive = leakier than the
    league), and ``rank`` (1 = league's most vulnerable defence in that
    zone). ``weakest_zones`` is the top-``TOP_WEAK_ZONES`` by delta;
    ``penalty_context`` reports penalty xGA separately (excluded from zones).
    """
    provenance = _provenance_for(store, live_season, locale, gw_events)
    shots = _load_shots(store)
    if shots is None:
        return {"status": "missing_context", "team": team}

    profiles = compute_team_zone_profiles(shots)
    matched = _match_team(team, list(profiles))
    if matched is None:
        return {"status": "not_found", "team": team}

    baseline = compute_league_baseline(profiles)

    # League-wide per-zone deltas → rank of each team within each zone.
    deltas_by_zone: dict[str, dict[str, float]] = {}
    for zone in ZONES:
        deltas_by_zone[zone] = {
            t: (p[zone]["xga"] / p[zone]["games"] if p[zone]["games"] else 0.0)
            - baseline[zone]
            for t, p in profiles.items()
        }

    zones_out: list[dict[str, Any]] = []
    for zone in ZONES:
        cell = profiles[matched][zone]
        per_game = cell["xga"] / cell["games"] if cell["games"] else 0.0
        delta = deltas_by_zone[zone][matched]
        rank = 1 + sum(
            1 for d in deltas_by_zone[zone].values() if d > delta
        )
        zones_out.append(
            {
                "zone": zone,
                "xga_per_game": round(per_game, 4),
                "league_avg": round(baseline[zone], 4),
                "delta_vs_avg": round(delta, 4),
                "rank": rank,
            }
        )
    weakest = sorted(zones_out, key=lambda z: -z["delta_vs_avg"])[:TOP_WEAK_ZONES]

    team_rows = shots[shots["conceding_team"] == matched]
    pen_rows = team_rows[team_rows["situation"] == PENALTY_SITUATION]
    n_games = int(team_rows["match_id"].nunique())
    pen_xga = float(pen_rows["xg"].sum())

    past = bool(provenance.get("past_tense"))
    level = team_level(compute_team_levels(shots), matched, locale, past)
    high = bool(level and level["above_average"])

    return {
        "status": "ok",
        "team": matched,
        "level": level,
        "zones": zones_out,
        "weakest_zones": weakest,
        "penalty_context": {
            "penalty_xga": round(pen_xga, 4),
            "penalty_xga_per_game": round(pen_xga / n_games, 4) if n_games else 0.0,
        },
        "verdict": _weakness_verdict(matched, weakest, locale, past, high, _higher_pct_elsewhere(zones_out)),
        "data_provenance": provenance,
    }


def zonal_weakness_card_fields(
    weakness: dict[str, Any], locale: Locale = DEFAULT_LOCALE
) -> dict[str, Any]:
    """T4b card-shaped enrichment derived from an ``ok`` ``get_zonal_weakness()``
    result: the 3 in-box lateral cells (attacker-frame ``lateral`` ∈
    left/central/right, with ``pct_over_avg`` / ``opportunity_level`` for the
    pitch view), the 3 edge-of-box cells of the same shape (``frontal_zones``
    -- the headline may name a frontal zone, so the pitch must draw it),
    ``weakness_label``, and ``weakness_strength``.

    i91: shared by ``get_zonal_opportunity`` (which already needed this for
    its own card, from its own internal ``get_zonal_weakness()`` call) and
    the weakness-only card path (a question that never asks about players
    still gets the pitch view — it just has no exploiter table), so both
    surfaces compute identical shading/label for the same team from the
    same math, never two copies that can drift.
    """
    zone_rows = {z["zone"]: z for z in weakness["zones"]}
    best = _top_weak(weakness["weakest_zones"])
    best_zone = best["zone"] if best else None

    def _level(zone: str, pct: float) -> str:
        if zone == best_zone:                      # the one «tu mejor zona»: the zone the verdict names
            return "opp"
        return "cool" if pct < OPPORTUNITY_WARM_MIN_PCT else "warm"

    def _cells(depth: str) -> list[dict[str, Any]]:
        cells: list[dict[str, Any]] = []
        for lat in ("left", "central", "right"):
            row = zone_rows[f"{depth} / {lat}"]
            pct = _pct_over_avg(row["xga_per_game"], row["league_avg"])
            cells.append(
                {
                    "lateral": lat,
                    "zone": row["zone"],
                    "pct_over_avg": pct,
                    "opportunity_level": _level(row["zone"], pct),
                }
            )
        return cells

    return {
        "zones": _cells("in-box"),
        "frontal_zones": _cells("edge-of-box"),
        "weakness_label": _weakness_label(
            weakness["weakest_zones"], locale, bool((weakness.get("level") or {}).get("above_average"))),
        "weakness_strength": weakness_strength(weakness["weakest_zones"]),
    }


def compute_player_zone_shares(
    shots: pd.DataFrame,
    *,
    min_shots: int = MIN_PLAYER_SHOTS,
) -> dict[str, dict[str, Any]]:
    """Per-player share of own non-penalty xG per zone.

    Returns ``{player: {"team": str, "total_xg": float, "n_shots": int,
    "zone_share": {zone: share}}}`` for players with at least *min_shots*
    non-penalty shots (default ``MIN_PLAYER_SHOTS``). Long-range shots count
    toward the totals but no zone, so shares are conservative.
    """
    np_shots = _non_penalty(shots)
    out: dict[str, dict[str, Any]] = {}
    for player, rows in np_shots.groupby("player"):
        if len(rows) < min_shots:
            continue
        total_xg = float(rows["xg"].sum())
        if total_xg <= 0:
            continue
        zone_xg: dict[str, float] = {zone: 0.0 for zone in ZONES}
        zone_sp_xg: dict[str, float] = {zone: 0.0 for zone in ZONES}
        zone_shots: dict[str, int] = {zone: 0 for zone in ZONES}
        # Origin is only meaningful when EVERY shot in the zone has a known
        # situation. A source with no situation field (StrikerAPI) stores
        # None; unknown must never read as open play, so such a zone gets no
        # origin at all (see get_zonal_opportunity).
        zone_origin_known: dict[str, bool] = {zone: True for zone in ZONES}
        for row in rows.itertuples(index=False):
            zone = zone_of(row.x, row.y)
            if zone is not None:
                zone_xg[zone] += float(row.xg)
                zone_shots[zone] += 1
                situation = getattr(row, "situation", None)
                if situation is None or pd.isna(situation):
                    zone_origin_known[zone] = False
                elif str(situation) in SET_PIECE_SITUATIONS:
                    zone_sp_xg[zone] += float(row.xg)
        out[str(player)] = {
            # a player's team = the side they shot for most recently
            "team": str(rows.sort_values("date").iloc[-1]["shooting_team"]),
            "total_xg": total_xg,
            "n_shots": int(len(rows)),
            "zone_share": {z: xg / total_xg for z, xg in zone_xg.items()},
            # i88: per-zone evidence -- shots taken there, and what fraction
            # of the zone's xG came from set pieces (0.0 when no zoned xG).
            "zone_shots": zone_shots,
            "zone_set_piece_share": {
                z: (zone_sp_xg[z] / xg if xg > 0 else 0.0) for z, xg in zone_xg.items()
            },
            "zone_origin_known": zone_origin_known,
        }
    return out


def _fit_legend(locale: Locale) -> str:
    return t("zonal.fit_legend", locale, min=MIN_ZONE_SHOTS)


def _origin_label(set_piece_share: float) -> str:
    """``set_piece`` / ``open_play`` / ``mixed`` from a zone's set-piece share."""
    if set_piece_share >= ORIGIN_SET_PIECE_SHARE:
        return "set_piece"
    if set_piece_share <= 1.0 - ORIGIN_SET_PIECE_SHARE:
        return "open_play"
    return "mixed"


def get_zonal_opportunity(
    opponent: str,
    *,
    position: str | None = None,
    team: "str | Sequence[str] | None" = None,
    fixtures_for_team: "Callable[[str], list[dict[str, Any]]] | None" = None,
    horizon: int | None = None,
    store: Any = None,
    live_season: str | None = None,
    gw_events: list[dict[str, Any]] | None = None,
    locale: Locale = DEFAULT_LOCALE,
    currently_at_opponent: "Callable[[str], bool] | None" = None,
) -> dict[str, Any]:
    """Join *opponent*'s weak zones to players who operate in those zones.

    i75: ``currently_at_opponent`` is the wrapper's answer to one question
    the engine cannot answer from the store -- "does this store player NOW
    play for *opponent*?". A player's store team is the side they shot for
    most recently *in the store* (last season until Understat publishes the
    new one, and stale until the January window inside a season), so a
    player who has since moved TO *opponent* would otherwise be ranked as a
    fit against his own current club. When the callback says ``True`` the
    player is excluded exactly like *opponent*'s own store players; when it
    is ``None`` (no bootstrap, tests) only the store team is consulted,
    which is the pre-i75 behaviour. The engine stays bootstrap-agnostic.

    i90: when ``team`` is omitted and *fixtures_for_team* is given (same
    callable shape the wrapper injects into ``get_player_zonal_outlook``:
    ``(store_team_name) -> [{"gameweek", "opponent", "is_home"}, ...]``,
    from *opponent*'s own perspective), the scope becomes "whoever plays
    *opponent* in the fixture window" instead of the whole league --
    without a named team, "who can exploit Fulham's weak zones" defaulted
    to a league-wide xG ranking that always surfaced the same global
    standouts (Haaland, Salah), blind to who actually faces Fulham soon.
    Resolution order: ``team`` given -> explicit scope (as before);
    ``team`` absent + callback present -> fixture-derived scope; neither
    -> league-wide, unchanged. ``scope_resolution`` in the return value
    names which branch ran, always, so a caller never has to infer it from
    incidental fields (``matched_teams`` empty is NOT itself a signal --
    it's ambiguous between "callback returned no fixtures" and "league").

    ``fixture_window``/``fixtures``/``scheduled_opponents`` are populated
    only under the fixture-derived branch; ``team_filter.requested_teams``
    stays ``[]`` there (the scope was derived, not asked for by name) and
    the derived opponents live only in ``matched_teams`` /
    ``scheduled_opponents``.

    i89: ``team`` may be one team or several -- "players from Arsenal,
    Liverpool and Man City to attack Brighton" is one table, ranked
    together, each row carrying its team. ``team_filter`` then reports
    ``requested_teams`` / ``matched_teams`` / ``unmatched_teams`` alongside
    the joined ``requested`` / ``matched`` strings the single-team callers
    and the card already read.

    A player "operates" in a zone when ≥ ``PLAYER_ZONE_XG_SHARE_THRESHOLD``
    of their own non-penalty xG comes from it (with ≥ ``MIN_PLAYER_SHOTS``
    shots). Players of *opponent* itself are excluded; the rest are ranked
    by their xG concentration in the zone, top ``TOP_PLAYERS_PER_ZONE``.

    ``team``, when given, restricts every ranking to players whose store
    team matches it (case-insensitive exact match against the store's own
    team names — same convention as ``opponent``). Without it, rankings run
    across the whole league. This exists because "which of TEAM's players
    can exploit OPPONENT" is a different, legitimate question from "who
    overall can exploit OPPONENT" — the unfiltered top-``TOP_EXPLOITERS``
    list can easily contain zero players from a specific team even when
    that team has a real (if not globally top-ranked) zonal fit; silently
    reusing the unfiltered list for a team-scoped question misreads "not in
    the global top 5" as "no such player exists," which is a materially
    different and false claim (found 2026-09-11 asking about Liverpool
    players against Fulham — none of Fulham's global top-5 exploiters play
    for Liverpool, which said nothing about whether any Liverpool player
    actually qualifies). ``team_filter`` in the response echoes what was
    (or was not) matched, so a caller can tell "filtered, zero qualified"
    apart from "filter didn't resolve."

    ``position`` is reserved: the Understat store carries no player
    positions, so filtering by position needs an FPL-bootstrap join (T4
    follow-up). It is accepted and ignored for now, and the tool schema
    does not expose it.

    T4b card enrichment (additive): ``zones`` carries the three in-box
    lateral cells (attacker-frame ``lateral`` ∈ left/central/right) with
    ``pct_over_avg`` and ``opportunity_level`` for the pitch view;
    ``exploiters`` is the flat ranked table — the zone-fit heuristic
    ``zone_share × total_xg × delta_vs_avg`` normalised to
    a 0–10 ``fit_score`` (see ``FIT_SCORE_MAX``), deduped to each player's
    best zone, opponent's own players excluded; ``weakness_label`` /
    ``verdict`` / ``penalty_context`` feed the card header and footer.
    Everything is opportunity/suitability-framed — never buy/sell.
    """
    provenance = _provenance_for(store, live_season, locale, gw_events)
    shots = _load_shots(store)
    if shots is None:
        return {"status": "missing_context", "opponent": opponent}

    weakness = get_zonal_weakness(opponent, store=shots, locale=locale)
    if weakness["status"] != "ok":
        return {"status": weakness["status"], "opponent": opponent}
    matched = weakness["team"]

    # Gates. League-wide, the question is "who STANDS OUT in this zone" and
    # the gates prune a ~500-player pool to players with a real, established
    # zonal profile. Team-scoped, the question is "rank THIS team's
    # attackers by fit" -- a pool of maybe eight -- and the same gates just
    # empty the answer (measured 2026-09-11: 3 GWs in, Liverpool scoped
    # against Fulham returned [] because no Liverpool player had 10
    # non-penalty shots yet; a caller deciding between that team's wingers
    # learns nothing from an empty list). So a resolved team filter ranks
    # every player of that team with any zoned xG, with the thin per-player
    # samples made visible (``n_shots``, ``zone_share``, ``sample``) instead
    # of hidden behind a gate.
    requested_teams: list[str] = (
        [team] if isinstance(team, str) else [str(t) for t in (team or []) if str(t).strip()]
    )
    matched_teams: list[str] = []
    unmatched_teams: list[str] = []
    fixture_meta: dict[str, Any] | None = None
    fixtures_by_team: dict[str, list[dict[str, Any]]] = {}
    if requested_teams:
        scope_resolution = "explicit"
        # Match against every team that has shot for itself in the store
        # (shooting_team) -- not just teams already surviving into `shares`,
        # so a team with real data but no individual qualifying scorer
        # still resolves (to zero exploiters), rather than being reported
        # as an unresolved filter.
        store_teams = sorted(shots["shooting_team"].unique())
        for t in requested_teams:
            m = _match_team(t, store_teams)
            if m is None:
                unmatched_teams.append(t)
            elif m not in matched_teams:
                matched_teams.append(m)
    elif fixtures_for_team is not None:
        raw_fixtures = fixtures_for_team(matched) or []
        if not raw_fixtures:
            # A blank gameweek for *opponent* in the window -- not "no
            # scope resolved," the callback ran fine and found nothing.
            scope_resolution = "fixtures_empty_fallback"
        else:
            scope_resolution = "fixtures"
            sorted_fx = sorted(raw_fixtures, key=lambda f: int(f.get("gameweek", 0)))
            scheduled_opponents: list[str] = []
            raw_fixtures_by_team: dict[str, list[dict[str, Any]]] = {}
            for fx in sorted_fx:
                opp_team = str(fx.get("opponent", "") or "")
                if not opp_team:
                    continue
                # `fx["is_home"]` is *opponent*'s (the weak team's) home/away
                # -- the attacking team's is the negation. Getting this
                # backwards is the single easiest mistake here: it would
                # tell an attacking team they're at home when they're away.
                entry = {"gameweek": int(fx.get("gameweek", 0)), "is_home": not bool(fx.get("is_home", False))}
                raw_fixtures_by_team.setdefault(opp_team, []).append(entry)
                if opp_team not in scheduled_opponents:
                    scheduled_opponents.append(opp_team)
            # The callback names a team via the FPL->Understat bridge (see
            # _team_to_store_name); a gap there (missing/mistranslated code)
            # must surface as an unmatched team, exactly like the explicit
            # path -- never as a row that silently vanishes with zero
            # candidates. Resolve against the tactical store's own team
            # names, same convention as `opponent`/`team` everywhere else.
            store_teams = sorted(shots["shooting_team"].unique())
            for opp_team in scheduled_opponents:
                m = _match_team(opp_team, store_teams)
                if m is None:
                    unmatched_teams.append(opp_team)
                    continue
                fixtures_by_team[m] = raw_fixtures_by_team[opp_team]
                if m not in matched_teams:
                    matched_teams.append(m)
            gws = [int(fx.get("gameweek", 0)) for fx in sorted_fx]
            fixture_meta = {
                "fixture_window": {
                    "from_gw": min(gws), "to_gw": max(gws),
                    "horizon": horizon if horizon is not None else (max(gws) - min(gws) + 1),
                },
                "fixtures": [
                    {"gameweek": e["gameweek"], "team": t, "is_home": e["is_home"]}
                    for t, entries in fixtures_by_team.items() for e in entries
                ],
                "scheduled_opponents": scheduled_opponents,
            }
    else:
        scope_resolution = "league"
    team_filter_matched: str | None = ", ".join(matched_teams) if matched_teams else None
    team_scoped = bool(matched_teams)
    min_shots = TEAM_SCOPED_MIN_PLAYER_SHOTS if team_scoped else MIN_PLAYER_SHOTS
    share_threshold = (
        TEAM_SCOPED_ZONE_SHARE_THRESHOLD if team_scoped else PLAYER_ZONE_XG_SHARE_THRESHOLD
    )

    shares = compute_player_zone_shares(shots, min_shots=min_shots)
    if requested_teams or matched_teams:
        _matched_set = set(matched_teams)
        shares = (
            {p: info for p, info in shares.items() if info["team"] in _matched_set}
            if team_scoped
            else {}
        )

    # i75 -- the exclusion mine. ONE set, consulted by both rankings below,
    # so the per-zone lists and the fit table can never disagree about who
    # is "one of opponent's own". A player is opponent's own when the store
    # says so (shot for them most recently) OR when the wrapper's bootstrap
    # says they play there NOW (transferred in since the store was built).
    def _is_opponents_own(player: str, info: dict[str, Any]) -> bool:
        if info["team"] == matched:
            return True
        if currently_at_opponent is not None and currently_at_opponent(player):
            return True
        return False

    excluded_players: set[str] = {
        player for player, info in shares.items() if _is_opponents_own(player, info)
    }

    opportunities: list[dict[str, Any]] = []
    for zone_row in weakness["weakest_zones"]:
        if zone_row["delta_vs_avg"] <= 0:
            continue  # only zones genuinely above league average
        zone = zone_row["zone"]
        candidates = [
            (info["zone_shots"][zone] < MIN_ZONE_SHOTS, info["zone_share"][zone] * info["total_xg"], player)
            for player, info in shares.items()
            if player not in excluded_players
            and info["zone_share"][zone] >= share_threshold
            and info["zone_share"][zone] > 0
        ]
        candidates.sort(key=lambda c: (c[0], -c[1], c[2]))
        opportunities.append(
            {
                "zone": zone,
                "delta_vs_avg": zone_row["delta_vs_avg"],
                "players": [c[2] for c in candidates[:TOP_PLAYERS_PER_ZONE]],
            }
        )

    # ------------------------------------------------------------------
    # T4b card enrichment — pitch cells, ranked exploiters, header/footer.
    # i91: pitch cells + label + strength come from the shared helper so
    # this and the weakness-only card path never compute them two
    # different ways for the same team.
    # ------------------------------------------------------------------
    card_fields = zonal_weakness_card_fields(weakness, locale)
    zones_out = card_fields["zones"]

    # Zone-fit ranking across the weak zones; each player keeps their best
    # zone (raw = zone_share × total_xg × delta_vs_avg, see FIT_SCORE_MAX
    # docs). Ties break alphabetically for determinism.
    raw_by_player: dict[str, tuple[float, str, str]] = {}

    def _small(player: str, zone: str) -> bool:
        return shares[player]["zone_shots"][zone] < MIN_ZONE_SHOTS

    for zone_row in weakness["weakest_zones"]:
        if zone_row["delta_vs_avg"] <= 0:
            continue
        zone = zone_row["zone"]
        weight = zone_row["delta_vs_avg"]        # extra chances per match: the rule that names the best zone
        for player, info in shares.items():
            if player in excluded_players:
                continue
            share = info["zone_share"][zone]
            if share < share_threshold or share <= 0:
                continue
            raw = share * info["total_xg"] * weight
            prev = raw_by_player.get(player)
            # His best zone, a zone with enough shots before any with too few.
            if prev is None or (not _small(player, zone), raw) > (not _small(player, prev[1]), prev[0]):
                raw_by_player[player] = (raw, zone, info["team"])
    sorted_all = sorted(raw_by_player.items(), key=lambda kv: (_small(kv[0], kv[1][1]), -kv[1][0], kv[0]))
    candidates_per_team: dict[str, int] | None = None
    # i90: fixture-derived scope always uses the per-team cap (even a lone
    # scheduled opponent is "that team's players," not a global top-5), on
    # top of i89's original 2+-explicit-teams trigger.
    if scope_resolution == "fixtures" or len(matched_teams) >= 2:
        # i90 A1: one global top-N starves a named team down to zero rows
        # whenever its best fit ranks below the cut everywhere else. Keep
        # the global fit order (so within-team relative ranking is
        # unchanged) but cap each team at TOP_EXPLOITERS_PER_TEAM, and the
        # whole table at TOP_EXPLOITERS_MULTI.
        candidates_per_team = {t: 0 for t in matched_teams}
        for _player, (_raw, _zone, team_name) in sorted_all:
            if team_name in candidates_per_team:
                candidates_per_team[team_name] += 1
        per_team_count: dict[str, int] = {}
        ranked = []
        for player, (raw, zone, team_name) in sorted_all:
            if len(ranked) >= TOP_EXPLOITERS_MULTI:
                break
            if per_team_count.get(team_name, 0) >= TOP_EXPLOITERS_PER_TEAM:
                continue
            per_team_count[team_name] = per_team_count.get(team_name, 0) + 1
            ranked.append((player, (raw, zone, team_name)))
    else:
        # 0-1 teams: identical to pre-i90 behaviour (pinned byte-identical).
        ranked = sorted_all[:TOP_EXPLOITERS]
    # 10.0 is the best row that has a score; a thin row never sets the scale.
    max_raw = max((raw for player, (raw, zone, _t) in ranked if not _small(player, zone)), default=0.0)
    exploiters = []
    for i, (player, (raw, zone, team_name)) in enumerate(ranked):
        row: dict[str, Any] = {
            "rank": i + 1,
            "player": player,
            "team": team_name,
            "zone": zone,
            "fit_score": None if _small(player, zone)
            else (round(FIT_SCORE_MAX * raw / max_raw, 1) if max_raw > 0 else 0.0),
            # Per-player evidence behind the score, so a thin sample is
            # visible rather than hidden behind a gate (matters most when
            # team-scoped, where the gates are relaxed on purpose).
            "n_shots": shares[player]["n_shots"],
            "zone_share": round(shares[player]["zone_share"][zone], 3),
            "sample": "thin" if _small(player, zone) else "ok",
            # i88: why this player fits THIS zone -- how many of their shots
            # were struck there, and whether that xG came from open play or
            # set pieces. A row can be a real fit and still be "two corner
            # headers"; the reader must be able to see which.
            "zone_shots": shares[player]["zone_shots"][zone],
            # i90: which fixture earns this row a place under fixture-scope
            # (attacker-perspective is_home). None outside that scope.
            "gameweek": None,
            "is_home": None,
        }
        if shares[player]["zone_origin_known"][zone]:
            row["set_piece_share"] = round(shares[player]["zone_set_piece_share"][zone], 3)
            row["origin"] = _origin_label(shares[player]["zone_set_piece_share"][zone])
        team_fixtures = fixtures_by_team.get(team_name)
        if team_fixtures:
            row["gameweek"] = team_fixtures[0]["gameweek"]
            row["is_home"] = team_fixtures[0]["is_home"]
            row["fixtures"] = list(team_fixtures)
        exploiters.append(row)

    past = bool(provenance.get("past_tense"))
    level = weakness.get("level")
    if level is not None:
        level = {**level, "line": level_line(level, locale, past)}

    result: dict[str, Any] = {
        "status": "ok",
        "opponent": matched,
        "level": level,
        "scope_resolution": scope_resolution,
        "opportunities": opportunities,
        "zones": zones_out,
        "exploiters": exploiters,
        # What the score is, in the card's own words, so the prose explains it the same way.
        "fit_legend": _fit_legend(locale),
        "frontal_zones": card_fields["frontal_zones"],
        "weakness_label": card_fields["weakness_label"],
        "verdict": _opportunity_verdict(matched, weakness["weakest_zones"], locale, past,
                                        bool(level and level["above_average"]),
                                        _higher_pct_elsewhere(weakness["zones"])),
        "penalty_context": weakness["penalty_context"],
        "data_provenance": provenance,
    }
    result["weakness_strength"] = card_fields["weakness_strength"]
    if provenance.get("past_tense"):
        # Four or more gameweeks old: "these players fit that weakness now"
        # is a forward claim read off a picture of the past. The opponent's
        # zone table stays (a past fact, stamped); the player list goes, and
        # the flag lets the card and the text drop the section instead of
        # announcing an empty one.
        result["exploiters"] = []
        result["opportunities"] = [{**o, "players": []} for o in opportunities]
        result["exploiters_withheld"] = True
    if requested_teams or scope_resolution in ("fixtures", "fixtures_empty_fallback"):
        # matched is None when NO requested team resolved against the store
        # -- distinct from resolving fine but nobody on those teams having
        # any zoned xG at all (exploiters would then just be empty with
        # matched set). Partial resolution lists the misses in
        # unmatched_teams and proceeds with the rest.
        #
        # i90: under fixture-derived scope, nobody named these teams --
        # the system derived them from the calendar -- so `requested`/
        # `requested_teams` must NOT claim a user selection that didn't
        # happen. The effective scope lives only in `matched_teams`
        # (mirrored in `scheduled_opponents` so it's clear where it came
        # from); `unmatched_teams` stays empty (there was nothing
        # "requested" to fail to match).
        result["team_filter"] = {
            "requested": None if not requested_teams else ", ".join(requested_teams),
            "matched": team_filter_matched,
            "requested_teams": requested_teams,
            "matched_teams": matched_teams,
            "unmatched_teams": unmatched_teams,
            # The gates actually applied, so the consumer knows the ranking
            # is "this team's attackers relative to each other" and not
            # "league standouts" -- and the LLM can say so.
            "min_shots": min_shots,
            "zone_share_threshold": share_threshold,
        }
        if candidates_per_team is not None:
            # So a reader can tell a team with 0 rows from "no encaje" (n=0)
            # apart from "encajó pero se topó con el tope" (n > rows shown).
            result["team_filter"]["candidates_per_team"] = candidates_per_team
        if fixture_meta is not None:
            result["team_filter"].update(fixture_meta)
    return result


# ---------------------------------------------------------------------------
# Player-centric outlook (T-player: /player Saka → next fixtures matchup read)
# ---------------------------------------------------------------------------

def _find_store_player(
    player_query: str, shares: dict[str, dict[str, Any]]
) -> tuple[str | None, list[str]]:
    """Match *player_query* against store player names.

    Case-insensitive exact match wins; otherwise substring. Returns
    ``(match, candidates)`` — a unique match, or None with the (possibly
    empty / multiple) candidate list for not_found / ambiguous handling.
    """
    q = player_query.strip().lower()
    exact = [p for p in shares if p.lower() == q]
    candidates = exact or [p for p in shares if q in p.lower()]
    if len(candidates) == 1:
        return candidates[0], candidates
    return None, sorted(candidates)


def get_player_zonal_outlook(
    player_query: str,
    *,
    fixtures_for_team: Any,
    store: Any = None,
    live_season: str | None = None,
    gw_events: list[dict[str, Any]] | None = None,
    locale: Locale = DEFAULT_LOCALE,
) -> dict[str, Any]:
    """Per-fixture zonal matchup read for one player's upcoming opponents.

    *fixtures_for_team* is a callable ``(store_team_name) -> list[fixture]``
    injected by the tool wrapper (fixtures live in the FPL bootstrap, not in
    the tactical store — the engine stays bootstrap-agnostic). Each fixture
    dict: ``{"gameweek": int, "opponent": <store team name>, "is_home": bool}``.

    A fixture is ``favorable`` when the opponent concedes above the league
    baseline in a zone (their top-``TOP_WEAK_ZONES``, positive delta only)
    where the player concentrates ≥ ``PLAYER_ZONE_XG_SHARE_THRESHOLD`` of
    their own non-penalty xG; ``neutral`` otherwise; ``no_data`` when the
    opponent is absent from the store (e.g. newly promoted side).

    Returns ``status ∈ {ok, not_found, ambiguous, missing_context}``; on ok:
    ``player``, ``team``, ``player_zones`` (zones the player operates in,
    share-sorted), ``outlook`` (per-fixture entries with ``matches`` carrying
    ``zone`` / ``delta_vs_avg`` / ``player_share``), and a Spanish,
    opportunity-framed ``verdict`` (never buy/sell).
    """
    provenance = _provenance_for(store, live_season, locale, gw_events)
    shots = _load_shots(store)
    if shots is None:
        return {"status": "missing_context", "player": player_query}

    shares = compute_player_zone_shares(shots)
    player, candidates = _find_store_player(player_query, shares)
    if player is None:
        if candidates:
            return {
                "status": "ambiguous",
                "player": player_query,
                "candidates": candidates[:5],
            }
        return {"status": "not_found", "player": player_query}

    info = shares[player]
    player_zones = player_zone_list(info)

    fixtures = fixtures_for_team(info["team"]) or []
    if not fixtures:
        return {"status": "missing_context", "player": player, "team": info["team"]}

    profiles = compute_team_zone_profiles(shots)
    baseline = compute_league_baseline(profiles)

    return build_player_outlook(player, info, fixtures, profiles, baseline, provenance, locale)


def player_zone_list(info: dict[str, Any]) -> list[dict[str, Any]]:
    """Zones where the player concentrates at least the share threshold of
    their own non-penalty xG, share-sorted. ``share`` is a 0-1 fraction."""
    return sorted(
        (
            {"zone": zone, "share": round(share, 4)}
            for zone, share in info["zone_share"].items()
            if share >= PLAYER_ZONE_XG_SHARE_THRESHOLD
        ),
        key=lambda z: -z["share"],
    )


def build_player_outlook(
    player: str,
    info: dict[str, Any],
    fixtures: Sequence[dict[str, Any]],
    profiles: dict[str, Any],
    baseline: dict[str, float],
    provenance: dict[str, Any],
    locale: Locale = DEFAULT_LOCALE,
) -> dict[str, Any]:
    """Per-fixture zonal read for an ALREADY-SELECTED store profile.

    Strict entry (Bloque 10): takes the profile (*player*, *info*) the caller
    chose, never a name to search for, so a composition cannot reopen the
    flexible name match. ``get_player_zonal_outlook`` is a thin wrapper that
    selects the profile by name and delegates here, so both paths share the
    exact same read.
    """
    player_zones = player_zone_list(info)

    # Four or more gameweeks old: no per-opponent matchup claim at all. The
    # player's own zone profile stays (a fact about the past), stamped.
    if provenance.get("past_tense"):
        return {
            "status": "ok",
            "player": player,
            "team": info["team"],
            "player_zones": player_zones,
            "outlook": [],
            "verdict": "",
            "data_provenance": provenance,
        }

    outlook: list[dict[str, Any]] = []
    for fx in fixtures:
        opponent_raw = str(fx.get("opponent", ""))
        entry: dict[str, Any] = {
            "gameweek": int(fx.get("gameweek", 0)),
            "opponent": opponent_raw,
            "is_home": bool(fx.get("is_home", False)),
            "matches": [],
        }
        matched = _match_team(opponent_raw, list(profiles))
        if matched is None:
            entry["status"] = "no_data"
            outlook.append(entry)
            continue
        entry["opponent"] = matched
        deltas = sorted(
            (
                (
                    (profiles[matched][zone]["xga"] / profiles[matched][zone]["games"]
                     if profiles[matched][zone]["games"] else 0.0) - baseline[zone],
                    zone,
                )
                for zone in ZONES
            ),
            reverse=True,
        )[:TOP_WEAK_ZONES]
        for delta, zone in deltas:
            if delta <= 0:
                continue
            share = info["zone_share"][zone]
            if share >= PLAYER_ZONE_XG_SHARE_THRESHOLD:
                entry["matches"].append(
                    {
                        "zone": zone,
                        "delta_vs_avg": round(delta, 4),
                        "player_share": round(share, 4),
                    }
                )
        entry["status"] = "favorable" if entry["matches"] else "neutral"
        outlook.append(entry)

    favorable = [e for e in outlook if e["status"] == "favorable"]
    if favorable:
        gw_short = t("zonal.gw_short", locale)
        gws = t("zonal.and", locale).join(
            f"{gw_short}{e['gameweek']} ({e['opponent']})" for e in favorable
        )
        verdict = t("zonal.player_favorable", locale, player=player, gws=gws)
    else:
        verdict = t("zonal.player_neutral", locale, player=player, n=len(outlook))

    return {
        "status": "ok",
        "player": player,
        "team": info["team"],
        "player_zones": player_zones,
        "outlook": outlook,
        "verdict": verdict,
        "data_provenance": provenance,
    }
