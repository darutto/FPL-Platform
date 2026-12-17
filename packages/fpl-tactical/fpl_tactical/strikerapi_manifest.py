"""
fpl_tactical.strikerapi_manifest
================================
The StrikerAPI store's match manifest and its join to FPL fixtures (composable answers, PR 2).

The manifest is the list ``matches`` inside the working store's pointer (``_tactical_latest.json``), one entry per
ingested match::

    {match_id, fixture_id | null, home, away, date, ingested_at, final, shots_home, shots_away}

It travels wherever the pointer does (publish, the server's sync, the pair check), so no new file or R2 key exists.
Coverage is read from it, never from shot rows: a match in the manifest with 0 shots on a side is a *confirmed
zero*; a match not in it (or with no fixture id) is *missing*. Shot counts in it sum to the pointer's ``n_shots``.

The join (:func:`join_fixtures`): a source game maps to the FPL fixture of the same two clubs whose kickoff is
within one day of the game's, one-to-one. No candidate, several candidates, or a fixture two games claim -> no
fixture id, and the match is named as unmapped. A rescheduled match is never guessed.

The backfill (:func:`backfill_manifest`) builds the manifest for an existing store from the KEPT responses only:
a read-only local raw cache (no R2 client, no StrikerAPI call, no credit). What the local cache lacks is reported
as missing, never fetched.
"""

from __future__ import annotations

import json
import os
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Iterable, Mapping

import pandas as pd

JOIN_DAYS = 1


def join_fixtures(games: Mapping[str, Mapping], fixtures: Iterable) -> dict[str, int | None]:
    """``{game_id: fpl fixture id | None}`` for each source game (store names, ``kickoff`` datetimes)."""
    fixtures = list(fixtures)
    candidates: dict[str, list[int]] = {}
    for gid, g in games.items():
        day = g["kickoff"].date()
        candidates[gid] = [int(f.fpl_id) for f in fixtures
                           if {f.home, f.away} == {g["home"], g["away"]}
                           and abs((f.kickoff.date() - day).days) <= JOIN_DAYS]
    claimed: dict[int, int] = {}
    for found in candidates.values():
        if len(found) == 1:
            claimed[found[0]] = claimed.get(found[0], 0) + 1
    return {gid: (found[0] if len(found) == 1 and claimed[found[0]] == 1 else None)
            for gid, found in candidates.items()}


def _counts(df: pd.DataFrame | None, match_id: int) -> tuple[int, int]:
    if df is None or not len(df):
        return 0, 0
    rows = df[df["match_id"] == match_id]
    home = int(rows["is_home_shot"].astype(bool).sum())
    return home, int(len(rows)) - home


def _stamp(when: datetime) -> str:
    return when.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def build_manifest(df: pd.DataFrame | None, sched: Mapping[str, Mapping], game_ids: Iterable[str],
                   fixtures: Iterable, fetched_at: Mapping[str, datetime],
                   prior: Iterable[Mapping] = (), counts: Mapping[str, tuple[int, int]] | None = None) -> list[dict]:
    """The manifest after storing *game_ids*: their entries (counts from the stored rows, ``final`` from the
    source's game record, the fixture join), merged over *prior* by ``match_id``. *counts* are the shots per
    side counted on the raw responses; without them the stored rows are counted."""
    game_ids = [str(g) for g in game_ids]
    joined = join_fixtures({g: sched[g] for g in game_ids}, fixtures)
    out = {int(e["match_id"]): dict(e) for e in prior}
    for gid in game_ids:
        g = sched[gid]
        home, away = (counts or {}).get(gid) or _counts(df, int(gid))
        out[int(gid)] = {
            "match_id": int(gid), "fixture_id": joined[gid], "home": g["home"], "away": g["away"],
            "date": g["date"], "ingested_at": _stamp(fetched_at[gid]), "final": bool(g["final"]),
            "shots_home": home, "shots_away": away,
        }
    return [out[m] for m in sorted(out)]


def manifest_problems(manifest: Iterable[Mapping], n_shots: int) -> list[str]:
    """What makes a manifest unusable: counts that do not add up to the store, or a duplicated match."""
    entries = list(manifest)
    problems = []
    ids = [int(e["match_id"]) for e in entries]
    if len(set(ids)) < len(ids):
        problems.append("manifest lists a match twice")
    total = sum(int(e["shots_home"]) + int(e["shots_away"]) for e in entries)
    if total != n_shots:
        problems.append(f"manifest counts {total} shots, the store holds {n_shots}")
    claimed = [e["fixture_id"] for e in entries if e.get("fixture_id") is not None]
    if len(set(claimed)) < len(claimed):
        problems.append("manifest maps two matches to one fixture")
    return problems


def unmapped(manifest: Iterable[Mapping]) -> list[str]:
    """The matches the join left without a fixture id, named."""
    return [f"{e['home']}-{e['away']} ({str(e['date'])[:10]})" for e in manifest if e.get("fixture_id") is None]


# ---------------------------------------------------------------------------------------------------- backfill

@dataclass
class BackfillReport:
    manifest: list[dict]
    missing: list[str] = field(default_factory=list)      # stored matches the local raw cache cannot vouch for
    unmapped: list[str] = field(default_factory=list)
    problems: list[str] = field(default_factory=list)
    wrote: bool = False


def _team_fetched(cache, code_of: Mapping[str, str], club: str) -> datetime | None:
    kept = cache.get(f"team_{code_of[club]}") if club in code_of else None
    return datetime.fromisoformat(kept["fetched_at"]) if kept else None


def backfill_manifest(season: str, fixtures: Iterable, cache=None, apply: bool = False) -> BackfillReport:
    """The manifest of the stored matches, from the kept responses only.

    *cache* defaults to the LOCAL raw cache, read-only (``RawCache(season, r2=None, readonly=True)``): this path
    never builds an R2 client, never calls the source and never spends a credit. A stored match whose game record
    or response is not kept locally is reported in ``missing`` (it may exist on R2 only; fetching it needs Leo's
    OK). With ``apply`` and no problem, only the local working pointer is rewritten (shots untouched).
    """
    from fpl_tactical import strikerapi_ingest as si  # noqa: PLC0415
    from fpl_tactical.strikerapi_raw import RawCache  # noqa: PLC0415
    from fpl_tactical.teams import API_CODE_TO_STORE  # noqa: PLC0415

    cache = cache if cache is not None else RawCache(season, r2=None, readonly=True)
    df, pointer = si.read_working_store(season)
    if df is None or pointer is None:
        return BackfillReport([], problems=["no StrikerAPI working store"])
    sched = si._kept_schedule(cache)
    code_of = {v: k for k, v in API_CODE_TO_STORE.items()}
    fetched: dict[str, datetime] = {}
    missing: list[str] = []
    for match_id in sorted(int(m) for m in df["match_id"].unique()):
        gid = str(match_id)
        game = sched.get(gid)
        if game is None:
            missing.append(f"{gid}: not in the kept list_games")
            continue
        kept = cache.get(gid)
        if kept is not None:
            fetched[gid] = datetime.fromisoformat(kept["fetched_at"])
            continue
        teams = [_team_fetched(cache, code_of, c) for c in (game["home"], game["away"])]
        if all(teams):
            fetched[gid] = max(teams)  # the later team file is when the match was complete
        else:
            missing.append(f"{gid}: no kept response ({game['home']}-{game['away']})")
    manifest = build_manifest(df, sched, sorted(fetched, key=int), fixtures, fetched)
    report = BackfillReport(manifest, missing, unmapped(manifest))
    if missing:
        report.problems.append(f"{len(missing)} stored matches lack a kept response locally")
    else:
        report.problems += manifest_problems(manifest, int(len(df)))
    if apply and not report.problems:
        _write_pointer(si, season, {**pointer, "matches": manifest})
        report.wrote = True
    return report


def _write_pointer(si, season: str, pointer: dict) -> None:
    from fpl_tactical.paths import SOURCE_STRIKERAPI, source_pointer_path  # noqa: PLC0415

    dest = source_pointer_path(season, SOURCE_STRIKERAPI)
    tmp = dest.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(pointer, indent=2), encoding="utf-8")
    os.replace(str(tmp), str(dest))


def ingested_at_of(cache, gid: str, default: datetime) -> datetime:
    kept = cache.get(gid) if cache is not None else None
    return datetime.fromisoformat(kept["fetched_at"]) if kept else default


__all__ = ["JOIN_DAYS", "BackfillReport", "backfill_manifest", "build_manifest", "join_fixtures",
           "manifest_problems", "unmapped", "ingested_at_of"]
