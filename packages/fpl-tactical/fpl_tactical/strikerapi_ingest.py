"""
fpl_tactical.strikerapi_ingest
==============================
StrikerAPI shots -> the owned shot schema, with the checks that decide
whether a store may be published.

Pure functions first (normalize, validate, canaries), then the two commands
that spend credits (``sync`` daily and cheap, ``load_by_team`` once).

Coordinates
-----------
The store's frame IS Understat's. StrikerAPI -> store::

    x_store = 1 - x_api / 2        y_store = 1 - y_api      (y is MIRRORED)

Pinned in tests on the penalty spot (x_api 0.23 -> 0.885) and one shot per
flank. A wrong sign on y swaps every flank, so the vendor flipping an axis is
also watched by two live canaries, not only by fixtures.

``situation``: StrikerAPI has no situation field. Penalties are labelled from
its ``penalty`` flag; every other row has ``situation = None`` (unknown) and
consumers must treat unknown as unknown, never as open play.
"""

from __future__ import annotations

import html
import json
import os
import re
import unicodedata
import urllib.request
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Callable, Iterable

import pandas as pd

from fpl_tactical import PENALTY_SITUATION, store
from fpl_tactical.paths import (
    SOURCE_STRIKERAPI,
    source_pointer_path,
    source_shots_path,
)
from fpl_tactical.strikerapi_budget import affordable, within_ceiling
from fpl_tactical.strikerapi_client import (
    COST_LIST_GAMES,
    COST_SHOT_MAP,
    StrikerApiClient,
    games_page,
    parse_data,
    shots_of,
)
from fpl_tactical.strikerapi_raw import RawCache
from fpl_tactical.strikerapi_manifest import build_manifest, ingested_at_of
from fpl_tactical.teams import API_CODE_TO_STORE, store_name_from_api, store_name_from_fpl

SHOT_COLUMNS: list[str] = [
    "season", "match_id", "date", "shooting_team", "conceding_team", "player",
    "is_home_shot", "minute", "x", "y", "xg", "situation", "shot_type", "result",
]
_PRIVATE = ["_player_id"]

#: Today's store vocabulary (verified on the 2025-26 store). Values the
#: source sends that are not listed here fail the run.
RESULT_MAP: dict[str, str] = {
    "goal": "Goal",
    "saved": "Saved Shot",
    "missed": "Missed Shot",
    "blocked": "Blocked Shot",
    "woodwork": "Shot On Post",
}
#: The 2025-26 store holds exactly two values, "Left Foot" and "Right Foot",
#: and null for every other shot (checked on the real store).
#: A header or an unnamed body part is therefore stored as null.
SHOT_TYPE_MAP: dict[object, str | None] = {
    "left_foot": "Left Foot",
    "right_foot": "Right Foot",
    "header": None,
    None: None,
}

#: Full time is assumed at kickoff + 2 h. The source refreshes a match for
#: about 36 h after full time, so a match is fetched ONCE, after that window.
#: No refetches.
FULL_TIME_AFTER_KICKOFF = timedelta(hours=2)
SETTLE_AFTER_FULL_TIME = timedelta(hours=36)
#: A due match still absent from list_games this long after it was due
#: raises an alert (-> the one GitHub issue).
MISSING_ALERT_AFTER = timedelta(days=3)

DEFAULT_MAX_CREDITS = 130
FIRST_LOAD_MAX_CREDITS = COST_LIST_GAMES + 20 * COST_SHOT_MAP  # 202

# First-load canary (overlap with the other source's rows).
# Measured on 2025-26, four clubs, this source against the real store (paired
# shots; whole season, first 6/11/13 matches, ten 11-match windows):
# zone agreement 0.945-0.974, opposite flank 0.000, shots ratio 0.942-0.977.
# The same rows with y mirrored: zone agreement 0.655, opposite flank 0.218.
CANARY_MIN_MATCHES = 20
CANARY_MIN_MATCHED_SHOTS = 200
CANARY_ZONE_AGREE_MIN = 0.90
CANARY_OPPOSITE_FLANK_MAX = 0.02
CANARY_SHOTS_PER_MATCH_TOL = 0.15
# Every-sync pooled known-flank canary. The pool is the matches no verdict has
# covered yet, never the whole store (old rows would hide a new flip). Every
# pooled shot is on one flank or the other, so one limit says it all.
# Measured as above: opposite share 0.115-0.12 over the season, up to 0.175 in
# pools of about 40 shots (a 0.15 limit raised 1 false alarm in 5); mirrored
# 0.885. Only four clubs' shots, so 3-13 known-flank players.
FLANK_CANARY_MIN_POOLED = 40
FLANK_CANARY_OPPOSITE_MAX = 0.25
FLANK_PLAYER_MIN_SHOTS = 8
FLANK_PLAYER_PURITY = 0.80
FLANK_CANARY_MAX_PLAYERS = 25

# Zone geometry. Mirrors fpl_grounded_assistant.zonal_weakness (a test in that
# package pins the two together).
IN_BOX_MIN_X = 0.84
EDGE_MIN_X = 0.70
RIGHT_MAX_Y = 0.36
LEFT_MIN_Y = 0.64


class IngestError(RuntimeError):
    """Bad source data: the run fails and nothing is written."""


class ValidationFailed(IngestError):
    """One or more publish checks failed; ``problems`` lists them."""

    def __init__(self, problems: list[str]):
        more = f" (+{len(problems) - 6} more)" if len(problems) > 6 else ""
        super().__init__("; ".join(problems[:6]) + more)
        self.problems = problems


class SyncRefused(RuntimeError):
    """Not enough credits for what is due, or over the ceiling."""


# ---------------------------------------------------------------------------
# Coordinates and zones
# ---------------------------------------------------------------------------

def api_to_store_xy(x_api: float, y_api: float) -> tuple[float, float]:
    """StrikerAPI (x, y) -> the store's Understat frame. y is mirrored."""
    return 1.0 - x_api / 2.0, 1.0 - y_api


def flank_zone(x: float, y: float) -> str | None:
    """``"in-box / left"`` etc. in the store frame, or None for long range."""
    if x >= IN_BOX_MIN_X:
        depth = "in-box"
    elif x >= EDGE_MIN_X:
        depth = "edge-of-box"
    else:
        return None
    lat = "right" if y < RIGHT_MAX_Y else "left" if y > LEFT_MIN_Y else "central"
    return f"{depth} / {lat}"


def _flank(zone: str | None) -> str | None:
    if zone is None:
        return None
    lat = zone.split(" / ")[1]
    return lat if lat in ("left", "right") else None


# ---------------------------------------------------------------------------
# Normalize
# ---------------------------------------------------------------------------

def schedule_from_games(games: Iterable[dict]) -> dict[str, dict]:
    """``{game_id: {date, kickoff, home, away, final}}`` in store team names."""
    out: dict[str, dict] = {}
    for g in games:
        home = store_name_from_api(g["home"]["abbrev"])
        away = store_name_from_api(g["away"]["abbrev"])
        starts = str(g.get("starts_at") or "")
        try:
            kickoff = datetime.fromisoformat(starts.replace("Z", "+00:00"))
        except ValueError:
            raise IngestError(f"game {g.get('game_id')} has no readable starts_at") from None
        kickoff = kickoff.astimezone(timezone.utc)
        out[str(g["game_id"])] = {
            "date": kickoff.strftime("%Y-%m-%dT%H:%M:%S"),
            "kickoff": kickoff,
            "home": home,
            "away": away,
            "final": g.get("status") == "final",
        }
    return out


def normalize_shots(shots: Iterable[dict], schedule: dict[str, dict], season: str) -> pd.DataFrame:
    """Raw StrikerAPI shot dicts -> the owned schema. Pure; fails on anything unknown."""
    rows = []
    seen_events: set[tuple[str, str]] = set()
    for s in shots:
        gid = str(s.get("game_id"))
        game = schedule.get(gid)
        if game is None:
            raise IngestError(f"shot in game {gid} absent from the game list")
        # The source's own identity of a shot is its event_id within a game. Two real shots can share player,
        # minute, position and xG (a quick rebound), so only this id tells a repeated shot from a second one.
        event = s.get("event_id")
        if event is None or str(event) == "":
            raise IngestError(f"shot in game {gid} without an event_id")
        if (gid, str(event)) in seen_events:
            raise IngestError(f"event_id repeated in game {gid}: the response holds a shot twice")
        seen_events.add((gid, str(event)))
        team = store_name_from_api(str(s.get("team")))
        if team == game["home"]:
            is_home, conceding = True, game["away"]
        elif team == game["away"]:
            is_home, conceding = False, game["home"]
        else:
            raise IngestError(f"shot team {team!r} is neither side of game {gid}")
        outcome = s.get("outcome")
        if outcome not in RESULT_MAP:
            raise IngestError(f"unknown shot outcome {outcome!r}")
        body = s.get("body_part")
        if body not in SHOT_TYPE_MAP:
            raise IngestError(f"unknown body_part {body!r}")
        penalty = s.get("penalty")
        if not isinstance(penalty, bool):
            raise IngestError("shot without a boolean penalty flag")
        x_api, y_api = s.get("x"), s.get("y")
        if not isinstance(x_api, (int, float)) or not isinstance(y_api, (int, float)):
            raise IngestError("shot without numeric coordinates")
        x, y = api_to_store_xy(float(x_api), float(y_api))
        rows.append({
            "season": season,
            "match_id": int(gid),
            "date": game["date"],
            "shooting_team": team,
            "conceding_team": conceding,
            "player": html.unescape(str(s.get("player"))),
            "is_home_shot": is_home,
            "minute": int(s["minute"]),
            "x": x,
            "y": y,
            "xg": float(s["xg"]),
            "situation": PENALTY_SITUATION if penalty else None,
            "shot_type": SHOT_TYPE_MAP[body],
            "result": RESULT_MAP[outcome],
        })
    return pd.DataFrame(rows, columns=SHOT_COLUMNS)


def raw_side_counts(shot_lists: Iterable[Iterable[dict]], schedule: dict[str, dict]) -> dict[str, tuple[int, int]]:
    """``{game_id: (home shots, away shots)}`` counted on the RAW responses, before they become rows.

    The counts the stored rows must reproduce: counting them on the frame being checked would agree with itself.
    """
    out: dict[str, list[int]] = {}
    for shots in shot_lists:
        for s in shots:
            gid = str(s.get("game_id"))
            game = schedule.get(gid)
            if game is None:
                continue  # normalize_shots refuses it
            counts = out.setdefault(gid, [0, 0])
            counts[0 if store_name_from_api(str(s.get("team"))) == game["home"] else 1] += 1
    return {g: (c[0], c[1]) for g, c in out.items()}


def _store_frame(df: pd.DataFrame) -> pd.DataFrame:
    out = df[SHOT_COLUMNS].copy()
    for col in ("situation", "shot_type"):
        out[col] = out[col].astype(object).where(out[col].notna(), None)
    return out


# ---------------------------------------------------------------------------
# FPL fixtures (free) -- decide what is due and carry the scores
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class FplFixture:
    fpl_id: int
    gameweek: int | None
    home: str
    away: str
    kickoff: datetime
    finished: bool
    home_score: int | None
    away_score: int | None
    own_goals_for_home: int = 0  # own goals by away players, credited to home
    own_goals_for_away: int = 0

    @property
    def due_at(self) -> datetime:
        return self.kickoff + FULL_TIME_AFTER_KICKOFF + SETTLE_AFTER_FULL_TIME


def _fpl_get(url: str) -> object:
    req = urllib.request.Request(url, headers={"User-Agent": "python-client"})
    with urllib.request.urlopen(req, timeout=60) as resp:  # noqa: S310 - fixed https host
        return json.loads(resp.read().decode("utf-8"))


def fetch_fpl_fixtures(get: Callable[[str], object] = _fpl_get) -> list[FplFixture]:
    base = "https://fantasy.premierleague.com/api/"
    boot = get(base + "bootstrap-static/")
    short = {t["id"]: t["short_name"] for t in boot["teams"]}  # type: ignore[index]
    out: list[FplFixture] = []
    for f in get(base + "fixtures/"):  # type: ignore[union-attr]
        if not f.get("kickoff_time"):
            continue
        own_h = own_a = 0
        for stat in f.get("stats") or []:
            if stat.get("identifier") == "own_goals":
                # side "h" lists own goals by HOME players: goals for the away side
                own_a += sum(int(v["value"]) for v in stat.get("h") or [])
                own_h += sum(int(v["value"]) for v in stat.get("a") or [])
        out.append(FplFixture(
            fpl_id=int(f["id"]),
            gameweek=f.get("event"),
            home=store_name_from_fpl(short[f["team_h"]]),
            away=store_name_from_fpl(short[f["team_a"]]),
            kickoff=datetime.fromisoformat(f["kickoff_time"].replace("Z", "+00:00")),
            # ``finished`` is the final result. FPL sets ``finished_provisional`` at full time and LEAVES it
            # true afterwards, so it says nothing about whether the result is still provisional.
            finished=bool(f.get("finished")),
            home_score=f.get("team_h_score"),
            away_score=f.get("team_a_score"),
            own_goals_for_home=own_h,
            own_goals_for_away=own_a,
        ))
    return out


def _match_pair(g: pd.DataFrame) -> tuple[str, str]:
    r = g.iloc[0]
    if r["is_home_shot"]:
        return r["shooting_team"], r["conceding_team"]
    return r["conceding_team"], r["shooting_team"]


def stored_pairs(df: pd.DataFrame | None) -> set[tuple[str, str]]:
    """(home, away) of every match already stored."""
    if df is None or not len(df):
        return set()
    return {_match_pair(g) for _, g in df.groupby("match_id")}


def due_fixtures(fixtures: list[FplFixture], stored: pd.DataFrame | None, now: datetime) -> list[FplFixture]:
    have = stored_pairs(stored)
    return sorted(
        (f for f in fixtures if f.finished and f.due_at <= now and (f.home, f.away) not in have),
        key=lambda f: f.kickoff,
    )


# ---------------------------------------------------------------------------
# Validation (fail closed)
# ---------------------------------------------------------------------------

def validate_store(df: pd.DataFrame, fixtures: list[FplFixture], now: datetime,
                   fetched_final: Iterable[tuple[str, str]] = (),
                   expected_counts: dict[int, tuple[int, int]] | None = None) -> list[str]:
    """Problems that block publishing. Empty list = all checks passed.

    A side with no shots (or a match with no rows at all) is accepted only when two things hold: the source's
    own game record says the match is final and it was fetched in this store (*fetched_final*, pairs of store
    names), and every FPL goal of that side is an own goal by the other club (zero goals included). Then the side
    is a confirmed zero in the manifest. Anything else is still a missing match or "no shots for one side".

    Something to check at all (shots, and at least one due match: with neither,
    every check below would pass by saying nothing); every due finished match
    present; both teams have shots; goals per match = FPL's score, own goals taken from FPL's own_goals stat; coordinates in
    range; and, when *expected_counts* is given (``{match_id: (home, away)}`` counted on the source's raw
    responses, or taken from the manifest), every listed match holds exactly those rows per side, so a match
    stored twice or a shot lost fails. A shot is never judged a duplicate by its fields: two real shots can share
    all of them, and the source's ``event_id`` is checked on the raw shots (``normalize_shots``).

    An FPL score correction after a match was stored changes the expected
    score, so the next run reports a goals mismatch for that match and
    publishes nothing until a human decides; there is no automatic refetch.
    """
    problems: list[str] = []
    due = [f for f in fixtures if f.finished and f.due_at <= now]
    by_pair = {_match_pair(g): g for _, g in df.groupby("match_id")}
    if not len(df):
        problems.append("the load holds no shots")
    if not due:
        problems.append("nothing to check the shots against: no FPL match is finished and due")
    fetched_final = set(fetched_final)

    def zero_side_ok(f: FplFixture, home: bool) -> bool:
        if (f.home, f.away) not in fetched_final or f.home_score is None or f.away_score is None:
            return False
        goals, own = (f.home_score, f.own_goals_for_home) if home else (f.away_score, f.own_goals_for_away)
        return goals == own

    absent = sum((f.home, f.away) not in by_pair and not (zero_side_ok(f, True) and zero_side_ok(f, False))
                 for f in due)
    if absent:
        problems.append(f"incomplete load: {absent} of {len(due)} due matches are missing")
    for f in due:
        g = by_pair.get((f.home, f.away))
        label = f"{f.home}-{f.away} (GW{f.gameweek})"
        if g is None:
            if not (zero_side_ok(f, True) and zero_side_ok(f, False)):
                problems.append(f"missing match {label}")
            continue
        h, a = g[g["is_home_shot"]], g[~g["is_home_shot"]]
        if (not len(h) and not zero_side_ok(f, True)) or (not len(a) and not zero_side_ok(f, False)):
            problems.append(f"match {label} has no shots for one side")
        if f.home_score is None or f.away_score is None:
            problems.append(f"match {label} has no FPL score to check")
            continue
        goals_h = int((h["result"] == "Goal").sum()) + f.own_goals_for_home
        goals_a = int((a["result"] == "Goal").sum()) + f.own_goals_for_away
        if (goals_h, goals_a) != (f.home_score, f.away_score):
            problems.append(
                f"goals differ from FPL in {label}: store {goals_h}-{goals_a}, FPL {f.home_score}-{f.away_score}"
            )
    if ((df["x"] < 0) | (df["x"] > 1) | (df["y"] < 0) | (df["y"] > 1)).any():
        problems.append("coordinates outside 0-1")
    if expected_counts:
        problems += _count_problems(df, expected_counts)
    return problems


def _count_problems(df: pd.DataFrame, expected: dict[int, tuple[int, int]]) -> list[str]:
    home = df[df["is_home_shot"].astype(bool)].groupby("match_id").size()
    away = df[~df["is_home_shot"].astype(bool)].groupby("match_id").size()
    out = []
    for mid in sorted(expected):
        have = (int(home.get(mid, 0)), int(away.get(mid, 0)))
        if have != tuple(expected[mid]):
            out.append(f"match {mid} holds {have[0]}-{have[1]} shots (home-away), the source's responses "
                       f"had {expected[mid][0]}-{expected[mid][1]}")
    return out


# ---------------------------------------------------------------------------
# One season = one source
# ---------------------------------------------------------------------------
# The two sources have different xG models (per-shot correlation 0.71), so rows
# of both, or of two seasons, must never meet in one store or one comparison.

def check_backup(backup: pd.DataFrame, season: str) -> None:
    """The first-load reference must be the OTHER source's rows of THIS season.

    ``compare_with_backup`` pairs matches by (home, away) with no date: another
    season's rows would "overlap" and compare different matches. A file of this
    source's own rows would agree with itself; it is told apart by having no
    known situation outside penalties. Raises before any credit is spent.
    """
    seasons = sorted({str(s) for s in backup["season"].unique()})
    if seasons != [season]:
        raise IngestError(f"backup rows are of season(s) {seasons}, expected only {season}")
    open_rows = backup[backup["situation"] != PENALTY_SITUATION]
    if not len(open_rows) or open_rows["situation"].isna().all():
        raise IngestError("backup rows carry no situation: they are not the other source's store")


def _check_working_store(df: pd.DataFrame, pointer: dict | None, season: str) -> None:
    """Refuse to append to a working store of another source or season."""
    source = (pointer or {}).get("source")
    if source != SOURCE_STRIKERAPI:
        raise IngestError(f"working store source is {source!r}: one season is one source, nothing appended")
    seasons = sorted({str(s) for s in df["season"].unique()} | {str((pointer or {}).get("season"))})
    if seasons != [season]:
        raise IngestError(f"working store holds season(s) {seasons}, expected only {season}")


# ---------------------------------------------------------------------------
# Canaries (mismatch fails closed; too little data says "not_checked")
# ---------------------------------------------------------------------------

def _norm(name: str) -> str:
    s = unicodedata.normalize("NFKD", name)
    s = "".join(c for c in s if not unicodedata.combining(c))
    return re.sub(r"[^a-z]+", " ", s.lower()).strip()


def _pair_key(df: pd.DataFrame) -> pd.Series:
    home = df["shooting_team"].where(df["is_home_shot"], df["conceding_team"])
    away = df["conceding_team"].where(df["is_home_shot"], df["shooting_team"])
    return home + "|" + away


def compare_with_backup(new: pd.DataFrame, backup: pd.DataFrame) -> dict:
    """First-load canary: our overlap with the other source's rows for the same matches.

    Shots are paired one-to-one inside (match, shooting team) by minute (+-1)
    then nearest position. ``status`` is ``ok`` / ``mismatch`` / ``not_checked``.
    """
    n = new[new["situation"] != PENALTY_SITUATION].assign(_pair=lambda d: _pair_key(d))
    b = backup[backup["situation"] != PENALTY_SITUATION].assign(_pair=lambda d: _pair_key(d))
    overlap = sorted(set(n["_pair"]) & set(b["_pair"]))
    n, b = n[n["_pair"].isin(overlap)], b[b["_pair"].isin(overlap)]

    matched = agree = opposite = 0
    for (pair, team), gn in n.groupby(["_pair", "shooting_team"]):
        gb = b[(b["_pair"] == pair) & (b["shooting_team"] == team)]
        used: set = set()
        for _, row in gn.iterrows():
            best, best_d = None, 1e9
            for idx, cand in gb.iterrows():
                # Pair on minute and depth (x is never mirrored); y is what is
                # being checked, so it must not decide who pairs with whom.
                if (idx in used or abs(int(cand["minute"]) - int(row["minute"])) > 1
                        or abs(cand["x"] - row["x"]) > 0.08):
                    continue
                d = (cand["x"] - row["x"]) ** 2 + (cand["y"] - row["y"]) ** 2
                if d < best_d:
                    best, best_d = idx, d
            if best is None:
                continue
            used.add(best)
            matched += 1
            zn = flank_zone(row["x"], row["y"])
            zb = flank_zone(gb.loc[best, "x"], gb.loc[best, "y"])
            agree += zn == zb
            fn, fb = _flank(zn), _flank(zb)
            opposite += bool(fn and fb and fn != fb)

    result: dict = {"kind": "backup_overlap", "overlap_matches": len(overlap), "matched_shots": matched}
    if len(overlap) < CANARY_MIN_MATCHES or matched < CANARY_MIN_MATCHED_SHOTS:
        return {**result, "status": "not_checked",
                "reason": f"sample too small ({len(overlap)} matches, {matched} matched shots)"}
    result["zone_agreement"] = round(agree / matched, 4)
    result["opposite_flank"] = round(opposite / matched, 4)
    result["shots_per_match_ratio"] = round(len(n) / len(b), 4)
    ok = (
        result["zone_agreement"] >= CANARY_ZONE_AGREE_MIN
        and result["opposite_flank"] <= CANARY_OPPOSITE_FLANK_MAX
        and abs(result["shots_per_match_ratio"] - 1.0) <= CANARY_SHOTS_PER_MATCH_TOL
    )
    return {**result, "status": "ok" if ok else "mismatch"}


def pick_flank_players(trusted: pd.DataFrame) -> dict[str, list[str]]:
    """Players with a strongly one-sided record in the TRUSTED (other-source) rows.

    The side is measured, never hand-written: at least FLANK_PLAYER_MIN_SHOTS
    left/right edge-or-box shots with FLANK_PLAYER_PURITY of them on one side.
    Names are returned normalized, highest volume first.
    """
    t = trusted[trusted["situation"] != PENALTY_SITUATION]
    cands: list[tuple[int, str, str]] = []
    for player, g in t.groupby("player"):
        sides = [_flank(flank_zone(x, y)) for x, y in zip(g["x"], g["y"])]
        left, right = sides.count("left"), sides.count("right")
        tot = left + right
        if tot < FLANK_PLAYER_MIN_SHOTS:
            continue
        if left / tot >= FLANK_PLAYER_PURITY:
            cands.append((tot, _norm(str(player)), "left"))
        elif right / tot >= FLANK_PLAYER_PURITY:
            cands.append((tot, _norm(str(player)), "right"))
    cands.sort(reverse=True)
    out: dict[str, list[str]] = {"left": [], "right": []}
    for _, name, side in cands:
        if len(out[side]) < FLANK_CANARY_MAX_PLAYERS and name not in out[side]:
            out[side].append(name)
    return out


def flank_canary(df: pd.DataFrame, players: dict[str, list[str]]) -> dict:
    """Pooled known-flank check on stored data; ``not_checked`` when the sample is small."""
    d = df[df["situation"] != PENALTY_SITUATION]
    names = d["player"].map(lambda s: _norm(str(s)))
    same = opp = 0
    for side, other in (("left", "right"), ("right", "left")):
        sub = d[names.isin(players.get(side, []))]
        for x, y in zip(sub["x"], sub["y"]):
            f = _flank(flank_zone(x, y))
            same += f == side
            opp += f == other
    pooled = same + opp
    result: dict = {"kind": "known_flank", "pooled_shots": pooled}
    if pooled < FLANK_CANARY_MIN_POOLED:
        return {**result, "status": "not_checked",
                "reason": f"pooled sample {pooled} < {FLANK_CANARY_MIN_POOLED}"}
    result["same_flank"] = round(same / pooled, 4)
    result["opposite_flank"] = round(opp / pooled, 4)
    ok = result["opposite_flank"] <= FLANK_CANARY_OPPOSITE_MAX
    return {**result, "status": "ok" if ok else "mismatch"}


# ---------------------------------------------------------------------------
# The StrikerAPI working store (never the serving path)
# ---------------------------------------------------------------------------

def read_working_store(season: str) -> tuple[pd.DataFrame | None, dict | None]:
    sp = source_shots_path(season, SOURCE_STRIKERAPI)
    pp = source_pointer_path(season, SOURCE_STRIKERAPI)
    df = pd.read_parquet(sp) if sp.exists() else None
    ptr = json.loads(pp.read_text(encoding="utf-8")) if pp.exists() else None
    return df, ptr


def write_working_store(df: pd.DataFrame, pointer: dict, season: str) -> None:
    store._write_parquet_atomic(_store_frame(df), source_shots_path(season, SOURCE_STRIKERAPI))
    dest = source_pointer_path(season, SOURCE_STRIKERAPI)
    tmp = dest.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(pointer, indent=2), encoding="utf-8")
    os.replace(str(tmp), str(dest))


def _api_season(season: str) -> int:
    return int(season[:4])


def _build_pointer(df: pd.DataFrame, season: str, canaries: dict, fixtures: list[FplFixture],
                   now: datetime, flank_players: dict | None,
                   flank_pending: Iterable[int] = (), manifest: list[dict] | None = None) -> dict:
    gw_by_pair = {(f.home, f.away): f.gameweek for f in fixtures if f.finished}
    gws = [gw_by_pair.get(p) for p in stored_pairs(df)]
    gws = [g for g in gws if g is not None]
    ptr = {
        "season": season,
        "ingested_at": now.strftime("%Y-%m-%dT%H:%M:%SZ"),
        "source": SOURCE_STRIKERAPI,
        "source_version": "strikerapi v1",
        "n_matches": int(df["match_id"].nunique()),
        "n_shots": int(len(df)),
        "newest_shot_date": str(df["date"].max()),
        "data_through_gw": max(gws) if gws else None,
        "situation": "unknown",
        "validation": {"status": "ok", "checked_at": now.strftime("%Y-%m-%dT%H:%M:%SZ")},
        "canaries": canaries,
        # matches stored since the last known-flank verdict
        "flank_pending_matches": sorted(int(m) for m in flank_pending),
    }
    if flank_players:
        ptr["flank_players"] = flank_players
    if manifest is not None:
        ptr["matches"] = manifest      # strikerapi_manifest: coverage per match (confirmed zero vs missing)
    return ptr


# ---------------------------------------------------------------------------
# Kept responses first: a match with a raw file is never fetched again
# ---------------------------------------------------------------------------

def _keep_responses(client: StrikerApiClient, cache: RawCache, now: datetime) -> None:
    client.on_response = lambda tool, request, text: cache.put(tool, request, text, now)


def _kept_games(cache: RawCache) -> list[dict] | None:
    """The kept ``list_games`` pages, or None when the chain is incomplete."""
    games: list[dict] = []
    offset = 0
    for _ in range(10):
        kept = cache.get(f"list_games_{offset}")
        if kept is None:
            return None
        page, nxt = games_page(parse_data("list_games", kept["body"]))
        games.extend(page)
        if not nxt:
            return games
        offset = int(nxt)  # type: ignore[arg-type]
    return None


def _final_pairs(sched: dict[str, dict]) -> dict[tuple[str, str], str]:
    return {(g["home"], g["away"]): gid for gid, g in sched.items() if g["final"]}


def _kept_schedule(cache: RawCache) -> dict[str, dict]:
    return schedule_from_games(_kept_games(cache) or [])


def _shots_for_game(client: StrikerApiClient, cache: RawCache, gid: str) -> list[dict]:
    kept = cache.get(gid)
    if kept is not None:
        return shots_of(parse_data("get_shot_map", kept["body"]))
    return client.shot_map_for_game(gid)


# ---------------------------------------------------------------------------
# Catch-up by team (the sync's own files: ``teamsync_<CODE>_<n>``)
# ---------------------------------------------------------------------------
# A team response holds only that team's own shots, so a match bought this way needs BOTH clubs' files. The
# first load's ``team_<CODE>`` files are never read or written here. A club's newest ``teamsync`` file serves a
# match only when it was fetched at or after the match was due AND shows that match; otherwise the match is
# paid by game id (once: that response is then kept like any other).

_TEAMSYNC_PROBE_MAX = 500


def _teamsync_name(code: str, n: int) -> str:
    return f"teamsync_{code}_{n}"


@dataclass(frozen=True)
class TeamFile:
    n: int
    fetched_at: datetime
    shots: list[dict]  # that club's own shots only

    @property
    def games(self) -> set[str]:
        return {str(s.get("game_id")) for s in self.shots}


def _latest_team_file(cache: RawCache, code: str) -> TeamFile | None:
    """The newest kept ``teamsync`` file of a club: probes n = 1, 2, ... until a miss (the cache has no listing)."""
    latest: tuple[int, dict] | None = None
    for n in range(1, _TEAMSYNC_PROBE_MAX):
        kept = cache.get(_teamsync_name(code, n))
        if kept is None:
            break
        latest = (n, kept)
    if latest is None:
        return None
    fetched_at, shots = _team_file(latest[1], code)
    return TeamFile(latest[0], fetched_at, shots)


def _team_files(cache: RawCache, due: Iterable[FplFixture], code_of: dict[str, str]) -> dict[str, TeamFile | None]:
    clubs = {c for f in due for c in (f.home, f.away)}
    return {code_of[c]: _latest_team_file(cache, code_of[c]) for c in sorted(clubs)}


@dataclass
class CatchUpPlan:
    unpaid: list[FplFixture]       # due matches nothing kept can serve
    free: int                      # due matches already served by kept files
    clubs: list[str]               # codes whose team file must be bought (team route)
    stuck: int                     # unpaid matches no new team file can fix: paid by game id on either route
    match_cost: int                # by match: 10 per unpaid match
    team_cost: int                 # by team: 10 per club to buy, plus the stuck matches by game id

    @property
    def route(self) -> str:
        if not self.unpaid:
            return "none"
        return "team" if self.team_cost < self.match_cost else "match"

    @property
    def cost(self) -> int:
        return {"none": 0, "match": self.match_cost, "team": self.team_cost}[self.route]

    @property
    def other_cost(self) -> int:
        return {"none": 0, "match": self.team_cost, "team": self.match_cost}[self.route]


def _plan_catch_up(due: list[FplFixture], by_pair: dict[tuple[str, str], str], cache: RawCache,
                   files: dict[str, TeamFile | None], code_of: dict[str, str]) -> CatchUpPlan:
    unpaid: list[FplFixture] = []
    clubs: set[str] = set()
    free = stuck = 0
    for f in due:
        gid = by_pair.get((f.home, f.away))
        if gid is not None and cache.get(gid) is not None:
            free += 1
            continue
        codes = (code_of[f.home], code_of[f.away])
        fresh = [files.get(c) is not None and files[c].fetched_at >= f.due_at for c in codes]  # type: ignore[union-attr]
        if gid is not None and all(fresh) and all(gid in files[c].games for c in codes):  # type: ignore[union-attr]
            free += 1
            continue
        unpaid.append(f)
        stale = [c for c, ok in zip(codes, fresh) if not ok]
        if stale:
            clubs.update(stale)
        else:
            stuck += 1
    return CatchUpPlan(unpaid=unpaid, free=free, clubs=sorted(clubs), stuck=stuck,
                       match_cost=COST_SHOT_MAP * len(unpaid),
                       team_cost=COST_SHOT_MAP * (len(clubs) + stuck))


def _buy_team_files(client: StrikerApiClient, cache: RawCache, now: datetime, codes: list[str],
                    season: str) -> None:
    """One call per club, each kept under the next free ``teamsync_<CODE>_<n>`` before it is read."""
    default = client.on_response
    try:
        for code in codes:
            latest = _latest_team_file(cache, code)
            name = _teamsync_name(code, (latest.n if latest else 0) + 1)
            client.on_response = lambda tool, request, text, name=name: cache.put(tool, request, text, now, name=name)
            client.shot_map_for_team(code, _api_season(season))
    finally:
        client.on_response = default


def _game_shots(client: StrikerApiClient, cache: RawCache, files: dict[str, TeamFile | None], gid: str,
                home: str, away: str, due_at: datetime) -> tuple[list[dict], datetime | None]:
    """A due game's shots, and the team files' fetch time when they served it.

    A kept per-game response first (both sides in one). Else both clubs' files, each side from its own club.
    A file serves a game only if fetched at or after the game was due and it shows the game; a game one club's
    file does not cover is never half used: it is paid by game id.
    """
    kept = cache.get(gid)
    if kept is not None:
        return shots_of(parse_data("get_shot_map", kept["body"])), None
    pair = [files.get(home), files.get(away)]
    if all(t is not None and t.fetched_at >= due_at and gid in t.games for t in pair):
        shots = [s for t in pair for s in t.shots if str(s.get("game_id")) == gid]  # type: ignore[union-attr]
        return shots, max(t.fetched_at for t in pair)  # type: ignore[union-attr]
    return client.shot_map_for_game(gid), None


# ---------------------------------------------------------------------------
# Commands
# ---------------------------------------------------------------------------

@dataclass
class SyncReport:
    action: str  # "nothing_due" | "synced"
    due: int = 0
    fetched: int = 0
    credits_estimated: int = 0
    credits_spent: int = 0
    credits_remaining: int | None = None
    missing_alerts: list[str] = field(default_factory=list)
    canaries: dict = field(default_factory=dict)
    route: str = "none"  # "match" | "team" | "none"


def _refusal(plan: CatchUpPlan, total: int, max_credits: int) -> SyncRefused:
    other = "match" if plan.route == "team" else "team"
    return SyncRefused(
        f"{len(plan.unpaid)} matches to pay: route {plan.route} needs {total} credits "
        f"(route {other}: {plan.other_cost + (total - plan.cost)}), over the ceiling of {max_credits}; "
        f"raise --max-credits on purpose"
    )


def _code_of() -> dict[str, str]:
    return {v: k for k, v in API_CODE_TO_STORE.items()}


@dataclass
class SyncDryRun:
    dry_run: bool
    due: int
    due_per_gameweek: dict[str, int]
    kept: int                  # due matches already served by kept files
    to_pay: int
    route: str
    credits_estimated: int
    list_games_credits: int
    by_match_credits: int
    by_team_credits: int
    clubs_to_buy: list[str]


def sync_dry_run(season: str, fixtures: list[FplFixture], cache: RawCache,
                 now: datetime | None = None) -> SyncDryRun:
    """What ``sync`` would pay, from the working store, FPL fixtures and kept responses. No source client exists
    here, and nothing is written (the cache must be read-only)."""
    now = now or datetime.now(tz=timezone.utc)
    current, prior = read_working_store(season)
    if current is None:
        raise SyncRefused("no StrikerAPI store yet: run strikerapi-load first (explicit, 202 credits)")
    _check_working_store(current, prior, season)
    due = due_fixtures(fixtures, current, now)
    per_gw: dict[str, int] = {}
    for f in due:
        key = str(f.gameweek)
        per_gw[key] = per_gw.get(key, 0) + 1
    if not due:
        return SyncDryRun(True, 0, {}, 0, 0, "none", 0, 0, 0, 0, [])
    code_of = _code_of()
    by_pair = _final_pairs(_kept_schedule(cache))
    plan = _plan_catch_up(due, by_pair, cache, _team_files(cache, due, code_of), code_of)
    list_cost = COST_LIST_GAMES if any((f.home, f.away) not in by_pair for f in due) else 0
    return SyncDryRun(dry_run=True, due=len(due), due_per_gameweek=dict(sorted(per_gw.items(), key=lambda kv: (not kv[0].isdigit(), int(kv[0]) if kv[0].isdigit() else 0))),
                      kept=plan.free, to_pay=len(plan.unpaid), route=plan.route,
                      credits_estimated=(list_cost + plan.cost) if plan.unpaid else list_cost,
                      list_games_credits=list_cost, by_match_credits=plan.match_cost,
                      by_team_credits=plan.team_cost, clubs_to_buy=plan.clubs)


def sync(
    season: str,
    client: StrikerApiClient,
    fixtures: list[FplFixture],
    now: datetime | None = None,
    max_credits: int = DEFAULT_MAX_CREDITS,
    cache: RawCache | None = None,
) -> SyncReport:
    """Daily job: store finished matches that are >= 36 h past full time and not stored.

    Nothing due -> no API call, zero credits. A match whose response is already
    kept costs nothing, whatever an earlier validation said of it; so a run that
    failed a check re-validates from the kept files for free. ``list_games`` (2)
    is asked only when a due match is not in the kept list. Only what must be
    paid counts against *max_credits* and the source's remaining credits. A
    stored match is never refetched.

    The matches still to pay are bought all one way, whichever is cheaper (a tie goes to by match): one
    ``get_shot_map`` per match (10 each), or one per club involved (10 each, both clubs of every match), kept
    as ``teamsync_<CODE>_<n>``. A club's file serves a match only if fetched at or after the match was due and
    it shows the match; a match a file does not show is paid by game id, within the same ceiling and credits.
    """
    now = now or datetime.now(tz=timezone.utc)
    cache = cache or RawCache(season)
    current, prior = read_working_store(season)
    if current is None:
        raise SyncRefused("no StrikerAPI store yet: run strikerapi-load first (explicit, 202 credits)")
    _check_working_store(current, prior, season)
    due = due_fixtures(fixtures, current, now)
    if not due:
        return SyncReport(action="nothing_due")

    code_of = _code_of()
    sched = _kept_schedule(cache)
    by_pair = _final_pairs(sched)
    need_list = any((f.home, f.away) not in by_pair for f in due)
    files = _team_files(cache, due, code_of)
    plan = _plan_catch_up(due, by_pair, cache, files, code_of)
    estimate = (COST_LIST_GAMES if need_list else 0) + plan.cost
    if not within_ceiling(0, estimate, max_credits):
        raise _refusal(plan, estimate, max_credits)
    if estimate:
        cache.check_writable()
        _keep_responses(client, cache, now)

    if need_list:
        sched = schedule_from_games(client.list_games(_api_season(season)))
        by_pair = _final_pairs(sched)
    alerts: list[str] = []
    todo: list[str] = []
    listed: list[FplFixture] = []
    for f in due:
        gid = by_pair.get((f.home, f.away))
        if gid is None:
            if now - f.due_at >= MISSING_ALERT_AFTER:
                alerts.append(
                    f"{f.home}-{f.away} (GW{f.gameweek}) due since {f.due_at:%Y-%m-%d} but absent from the source"
                )
            continue
        todo.append(gid)
        listed.append(f)
    plan = _plan_catch_up(listed, by_pair, cache, files, code_of)
    total = client.credits_spent + plan.cost
    if not within_ceiling(client.credits_spent, plan.cost, max_credits):
        raise _refusal(plan, total, max_credits)
    if not affordable(plan.cost, client.credits_remaining):
        raise SyncRefused(
            f"the matches to fetch need {plan.cost} credits by route {plan.route}, "
            f"the source reports {client.credits_remaining} remaining"
        )
    base = dict(due=len(due), credits_estimated=estimate, missing_alerts=alerts, route=plan.route)
    if not todo:
        return SyncReport(action="nothing_due", credits_spent=client.credits_spent,
                          credits_remaining=client.credits_remaining, **base)

    if plan.route == "team" and plan.clubs:
        _buy_team_files(client, cache, now, plan.clubs, season)
        files = _team_files(cache, due, code_of)
        # A fresh file may still lack a match (the source can be late): that match is paid by game id.
        left = _plan_catch_up(listed, by_pair, cache, files, code_of)
        extra = left.match_cost
        if not within_ceiling(client.credits_spent, extra, max_credits) or not affordable(
                extra, client.credits_remaining):
            raise SyncRefused(
                f"{len(left.unpaid)} matches are not in the clubs' files and need {extra} more credits by game id "
                f"(spent {client.credits_spent}, ceiling {max_credits}, source reports "
                f"{client.credits_remaining}); raise --max-credits on purpose"
            )

    frames, when, raw = [], {}, []
    for gid, f in zip(todo, listed):
        shots, team_when = _game_shots(client, cache, files, gid, code_of[sched[gid]["home"]],
                                       code_of[sched[gid]["away"]], f.due_at)
        frames.append(normalize_shots(shots, sched, season))
        raw.append(shots)
        when[gid] = team_when or ingested_at_of(cache, gid, now)
    counts = raw_side_counts(raw, sched)
    # An empty answer has untyped columns: leave it out. validate_store accepts its sides as confirmed zeros only
    # when the source's game record is final and FPL's goals agree; else it reports the match as missing.
    merged = pd.concat([_store_frame(current)] + [f for f in frames if len(f)], ignore_index=True)
    prior_matches = list((prior or {}).get("matches") or [])
    fetched_final = {(sched[g]["home"], sched[g]["away"]) for g in todo if sched[g]["final"]}
    fetched_final |= {(e["home"], e["away"]) for e in prior_matches if e.get("final")}
    # What every stored match must hold: the raw counts of this run's matches, the manifest's for the rest.
    expected = {int(e["match_id"]): (int(e["shots_home"]), int(e["shots_away"])) for e in prior_matches}
    expected.update({int(g): c for g, c in counts.items()})
    problems = validate_store(merged, fixtures, now, fetched_final, expected)
    problems += [f"match {g} is already in the store" for g in todo if int(g) in set(current["match_id"])]
    players = (prior or {}).get("flank_players")
    pending = {int(m) for m in (prior or {}).get("flank_pending_matches") or []}
    pending |= {int(m) for frame in frames for m in frame["match_id"].unique()}
    if players:
        flank = flank_canary(merged[merged["match_id"].isin(pending)], players)
        flank["pooled_matches"] = len(pending)
        if flank["status"] == "ok":
            pending = set()
        if flank["status"] == "mismatch":
            problems.append(f"flank canary mismatch: {flank}")
    else:
        flank = {"kind": "known_flank", "status": "not_checked", "reason": "no flank players recorded"}
    if problems:
        raise ValidationFailed(problems)
    canaries = {**(prior or {}).get("canaries", {}), "known_flank": flank}
    # A manifest covers every stored match or none: a store from before the manifest gets it from the backfill.
    manifest = (build_manifest(merged, sched, todo, fixtures, when, prior_matches, counts)
                if "matches" in (prior or {}) else None)
    write_working_store(merged, _build_pointer(merged, season, canaries, fixtures, now, players, pending, manifest),
                        season)
    return SyncReport(action="synced", fetched=len(todo), credits_spent=client.credits_spent,
                      credits_remaining=client.credits_remaining, canaries=canaries, **base)


def _team_file(kept: dict, code: str) -> tuple[datetime, list[dict]]:
    """When a kept team response was fetched, and that team's shots in it.

    A match is in both teams' calls: each call contributes only the asked team's shots, so a shot can never be
    taken twice. (The captures hold one side only; a missing side fails validate_store.)
    """
    shots = shots_of(parse_data("get_shot_map", kept["body"]))
    return datetime.fromisoformat(kept["fetched_at"]), [s for s in shots if s.get("team") == code]


def _split_due(due: list[FplFixture], sched: dict[str, dict],
               team_fetched: dict[str, datetime]) -> tuple[set[str], list[str]]:
    """The due games the team files cover, and those that became due only after a team file was fetched."""
    pair_ids = _final_pairs(sched)
    from_teams: set[str] = set()
    later: list[str] = []
    for f in due:
        gid = pair_ids.get((f.home, f.away))
        if gid is None:
            continue  # validate_store reports it as missing
        if f.due_at <= min(team_fetched[f.home], team_fetched[f.away]):
            from_teams.add(gid)
        else:
            later.append(gid)
    return from_teams, later


def _load_frame(team_shots: dict[str, list[dict]], from_teams: set[str], later_shots: list[list[dict]],
                sched: dict[str, dict], season: str) -> pd.DataFrame:
    frames = [normalize_shots([s for s in team_shots[n] if str(s.get("game_id")) in from_teams], sched, season)
              for n in sorted(team_shots)]
    frames += [normalize_shots(shots, sched, season) for shots in later_shots]
    return pd.concat([f for f in frames if len(f)] or frames[:1], ignore_index=True)


def _load_counts(team_shots: dict[str, list[dict]], from_teams: set[str], later_shots: list[list[dict]],
                 sched: dict[str, dict]) -> dict[int, tuple[int, int]]:
    raw = [[x for x in team_shots[n] if str(x.get("game_id")) in from_teams] for n in sorted(team_shots)]
    return {int(g): c for g, c in raw_side_counts(raw + list(later_shots), sched).items()}


def _check_load(df: pd.DataFrame, fixtures: list[FplFixture], now: datetime,
                backup: pd.DataFrame, fetched_final: Iterable[tuple[str, str]] = (),
                expected_counts: dict[int, tuple[int, int]] | None = None) -> tuple[list[str], dict, dict]:
    """Every first-load check: what blocks publishing, the canaries, and the flank players to record."""
    problems = validate_store(df, fixtures, now, fetched_final, expected_counts)
    overlap = compare_with_backup(df, backup)
    if overlap["status"] != "ok":
        problems.append(f"backup canary {overlap['status']}: {overlap}")
    flank_players = pick_flank_players(backup)
    flank = flank_canary(df, flank_players)
    if flank["status"] == "mismatch":
        problems.append(f"flank canary mismatch: {flank}")
    return problems, {"backup_overlap": overlap, "known_flank": flank}, flank_players


@dataclass
class DryRunReport:
    schedule: str                 # where the game list came from
    due_matches: int
    matches: int
    shots: int
    validation_problems: list[str]
    canaries: dict


def _derived_schedule(team_shots: dict[str, list[dict]], fixtures: list[FplFixture]) -> dict[str, dict]:
    """A stand-in for ``list_games`` while none is kept (dry run only, never stored): each game id whose shots
    name two clubs, matched to the FPL fixture of those clubs within a day of the shots' date. Home and away
    come from FPL here, so they are NOT checked against the source."""
    seen: dict[str, tuple[set[str], str]] = {}
    for name, shots in team_shots.items():
        for s in shots:
            seen.setdefault(str(s.get("game_id")), (set(), str(s.get("date"))))[0].add(name)
    out: dict[str, dict] = {}
    for gid, (clubs, date) in seen.items():
        try:
            day = datetime.strptime(date[:10], "%Y-%m-%d").date()
        except ValueError:
            raise IngestError(f"shot date {date!r} of game {gid} is not readable") from None
        for f in fixtures:
            if {f.home, f.away} == clubs and abs((f.kickoff.date() - day).days) <= 1:
                out[gid] = {"date": f.kickoff.strftime("%Y-%m-%dT%H:%M:%S"), "kickoff": f.kickoff,
                            "home": f.home, "away": f.away, "final": True}
    return out


def dry_run_first_load(
    season: str,
    fixtures: list[FplFixture],
    backup: pd.DataFrame,
    cache: RawCache,
    now: datetime | None = None,
    derive_schedule: bool = False,
) -> DryRunReport:
    """The first load's checks on KEPT responses only. There is no source client here, and nothing is written.

    Refuses, naming them, when any response the load would read is not kept.
    """
    now = now or datetime.now(tz=timezone.utc)
    check_backup(backup, season)
    names = sorted({f.home for f in fixtures} | {f.away for f in fixtures})
    code_of = {v: k for k, v in API_CODE_TO_STORE.items()}
    due = due_fixtures(fixtures, None, now)
    if not due:
        raise SyncRefused("no FPL match is finished and due: nothing to check")

    missing: list[str] = []
    team_shots: dict[str, list[dict]] = {}
    team_fetched: dict[str, datetime] = {}
    for name in names:
        kept = cache.get(f"team_{code_of[name]}")
        if kept is None:
            missing.append(f"team_{code_of[name]}")
        else:
            team_fetched[name], team_shots[name] = _team_file(kept, code_of[name])

    sched = _kept_schedule(cache)
    origin = "kept list_games"
    uncovered = {(f.home, f.away) for f in due} - set(_final_pairs(sched))
    if uncovered and derive_schedule:
        sched = _derived_schedule(team_shots, fixtures)
        origin = "DERIVED from the kept team files and FPL fixtures (no usable list_games is kept); " \
                 "home and away are FPL's, not checked against the source"
    elif uncovered:
        missing.append(f"list_games (the kept list lacks {len(uncovered)} of {len(due)} due matches)")

    later_shots: list[list[dict]] = []
    from_teams: set[str] = set()
    if not missing:
        from_teams, later = _split_due(due, sched, team_fetched)
        for gid in later:
            kept = cache.get(gid)
            if kept is None:
                missing.append(f"{gid} (became due after the team files were fetched)")
            else:
                later_shots.append(shots_of(parse_data("get_shot_map", kept["body"])))
    if missing:
        raise SyncRefused("dry run needs responses that are not kept: " + ", ".join(missing))

    df = _load_frame(team_shots, from_teams, later_shots, sched, season)
    problems, canaries, _ = _check_load(df, fixtures, now, backup,
                                        expected_counts=_load_counts(team_shots, from_teams, later_shots, sched))
    return DryRunReport(schedule=origin, due_matches=len(due), matches=int(df["match_id"].nunique()),
                        shots=int(len(df)), validation_problems=problems, canaries=canaries)


def load_by_team(
    season: str,
    client: StrikerApiClient,
    fixtures: list[FplFixture],
    backup: pd.DataFrame,
    now: datetime | None = None,
    max_credits: int = FIRST_LOAD_MAX_CREDITS,
    cache: RawCache | None = None,
) -> SyncReport:
    """One-time whole-season load: list_games + one get_shot_map per team (202 credits).

    Keeps only matches that are due (>= 36 h past full time) so nothing loaded
    here is later revised. *backup* is the other source's rows for the same
    season: the first-load canary must say ``ok`` (``not_checked`` also
    refuses) before anything is written. Replaces the whole working store.

    Every response is kept, so running it again after a failed check costs
    nothing. A team file only counts for the matches that were due when it was
    fetched; a match that became due later is fetched on its own (10, once).
    """
    now = now or datetime.now(tz=timezone.utc)
    cache = cache or RawCache(season)
    check_backup(backup, season)
    names = sorted({f.home for f in fixtures} | {f.away for f in fixtures})
    code_of = {v: k for k, v in API_CODE_TO_STORE.items()}
    due = due_fixtures(fixtures, None, now)
    due_pairs = {(f.home, f.away) for f in due}
    if not due:   # before any paid request: with nothing due, no response bought here could be checked
        raise SyncRefused("no FPL match is finished and due: nothing was fetched")

    sched = _kept_schedule(cache)
    need_list = not due_pairs <= set(_final_pairs(sched))
    unpaid_teams = [n for n in names if cache.get(f"team_{code_of[n]}") is None]
    cost = (COST_LIST_GAMES if need_list else 0) + COST_SHOT_MAP * len(unpaid_teams)
    if cost > max_credits:
        raise SyncRefused(f"first load needs {cost} credits, over {max_credits}")
    cache.check_writable()
    _keep_responses(client, cache, now)
    if need_list:
        sched = schedule_from_games(client.list_games(_api_season(season)))
    need = COST_SHOT_MAP * len(unpaid_teams)
    if not affordable(need, client.credits_remaining):
        raise SyncRefused(
            f"first load needs {need} more credits, the source reports {client.credits_remaining}"
        )

    team_shots: dict[str, list[dict]] = {}
    team_fetched: dict[str, datetime] = {}
    for name in names:
        code = code_of[name]
        key = f"team_{code}"
        kept = cache.get(key)
        if kept is None:
            client.shot_map_for_team(code, _api_season(season))
            kept = cache.get(key)
        team_fetched[name], team_shots[name] = _team_file(kept, code)

    from_teams, later = _split_due(due, sched, team_fetched)
    extra = COST_SHOT_MAP * sum(cache.get(gid) is None for gid in later)
    if not within_ceiling(client.credits_spent, extra, max_credits) or not affordable(
            extra, client.credits_remaining):
        raise SyncRefused(
            f"{len(later)} matches became due after the team files were fetched and need {extra} more credits; "
            f"raise --max-credits on purpose"
        )
    later_shots = [_shots_for_game(client, cache, gid) for gid in later]
    df = _load_frame(team_shots, from_teams, later_shots, sched, season)
    counts = _load_counts(team_shots, from_teams, later_shots, sched)
    stored = sorted(from_teams | set(later), key=int)
    fetched_final = {(sched[g]["home"], sched[g]["away"]) for g in stored if sched[g]["final"]}
    problems, canaries, flank_players = _check_load(df, fixtures, now, backup, fetched_final, counts)
    if problems:
        raise ValidationFailed(problems)
    # A team file vouches for a match once both clubs' files were fetched after it was due: the later file.
    when = {g: max(team_fetched[sched[g]["home"]], team_fetched[sched[g]["away"]]) for g in from_teams}
    when.update({g: ingested_at_of(cache, g, now) for g in later})
    manifest = build_manifest(df, sched, stored, fixtures, when, counts={str(g): c for g, c in counts.items()})
    write_working_store(df, _build_pointer(df, season, canaries, fixtures, now, flank_players, manifest=manifest),
                        season)
    return SyncReport(action="synced", due=len(due_pairs), fetched=len(unpaid_teams) + len(later),
                      credits_estimated=cost + extra, credits_spent=client.credits_spent,
                      credits_remaining=client.credits_remaining, canaries=canaries)
