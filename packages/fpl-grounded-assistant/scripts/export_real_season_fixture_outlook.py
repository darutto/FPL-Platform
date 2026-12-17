#!/usr/bin/env python3
"""Export the real-season FixtureOutlookMeta bundle for the /fixtures UI.

Track D interim surface (off-season, before the new FPL season's fixtures are
live): renders the real, finished 2025-26 fixtures through the same run/verdict
machinery the live tool uses, feeding lib/data/fixture-outlook-2025-26.json →
lib/fixture-outlook-real.ts → FixturesBoard.

Difficulty signal: FPL's own FDR, for BOTH axes, for every team and
gameweek (Leo, 2026-12-16: the whole calendar uses FPL's official difficulty).
No form model, no weekly model, no adjustment by results, and no owned store:
the schedule and FDR come straight from the public FPL fixtures endpoint.

The engine is reused wholesale (runs / verdicts / DGW handling / sorting):
fixture_outlook._fixture_band falls back to a fixture's `difficulty` field when
strength thresholds are absent, so we strip strength and inject FDR as
`difficulty`.

Every bundle carries a `generation` block whose `bands_equal_fdr` is MEASURED
from the rendered output (each band of each axis compared with the FDR of the
input fixture). The run exits non-zero when it is not true, so a bundle that
is not FPL's difficulty cannot ship.

Usage:
    python export_real_season_fixture_outlook.py            # live season
    python export_real_season_fixture_outlook.py --out x.json
"""
from __future__ import annotations

import argparse
import importlib.util as _ilu
import json
import os
import sys
from datetime import datetime, timezone

import pandas as pd

_HERE = os.path.dirname(os.path.abspath(__file__))
_PACKAGES = os.path.dirname(os.path.dirname(_HERE))

# Load fixture_outlook.py directly from its file, bypassing
# fpl_grounded_assistant/__init__.py (heavy dispatcher/harness import chain).
_ENGINE_PATH = os.path.join(
    _PACKAGES, "fpl-grounded-assistant", "fpl_grounded_assistant", "fixture_outlook.py"
)
_spec = _ilu.spec_from_file_location("fixture_outlook", _ENGINE_PATH)
fixture_outlook = _ilu.module_from_spec(_spec)
_spec.loader.exec_module(fixture_outlook)

# fpl-api-client is a sibling package (not pip-installed) -- the live source.
sys.path.insert(0, os.path.join(_PACKAGES, "fpl-api-client"))

# Intentionally NOT read from fpl_data_core.season_registry.CURRENT_SEASON:
# this constant must NOT follow the rollover — that would silently repoint
# this script at another season's data mid-run. Excluded from the Task 1
# single-source consolidation for that reason.
#
# It is the DEFAULT for --season, not a hard target. To regenerate another
# season's bundle, pass --season <key>: the input parquet dir and the output
# filename both derive from it (out_path_for), so the pin stays put and the
# default behaviour is unchanged.
SEASON = "2025-2026"
NEW_SEASON = "2026-2027"


def season_label(season: str) -> str:
    """Season key -> the short display/filename form ('2025-2026' -> '2025-26')."""
    start, end = season.split("-")
    return f"{start}-{end[-2:]}"


def out_path_for(season: str) -> str:
    """The shipped /fixtures bundle for a season."""
    return os.path.join(
        _PACKAGES, "fpl-ui", "lib", "data", f"fixture-outlook-{season_label(season)}.json"
    )


_OUT_PATH = out_path_for(SEASON)
# The export writes here (live schedule), keeping the finished 2025-26 bundle untouched.
_OUT_PATH_NEW = out_path_for(NEW_SEASON)

# The bundle ships ONE bucket per axis, covering every scheduled gameweek.
#
# It used to ship three (5, 8, 10) and the UI read only the largest, windowing
# it down for whichever selector was active. Two problems with that. The 5 and
# 8 buckets were prefixes of the 10 -- stored twice, read never. And because
# every bucket started at gameweek 1 and ran for `horizon`, coverage was
# measured from the START of the season while the screen's window advances with
# the CURRENT gameweek. The two drift apart at one gameweek per week: at GW4 the
# "10" selector could only show 7 columns, and from GW10 the board froze on a
# single column of GW10 -- a match already played -- for the rest of the season.
#
# Full-season coverage removes the dependency on when the file was built. The
# horizon is derived from the schedule itself rather than pinned, so a season
# with a different number of gameweeks needs no edit here.
AXES = ("attack", "defence")

#: Refuse to emit a bundle covering fewer than this many gameweeks past the
#: first one. Sized off the UI's largest selector (10) plus slack; this is only
#: a floor against a truncated schedule.
MIN_EXPORTED_GAMEWEEKS = 12


def full_season_horizon(fixtures_df: pd.DataFrame) -> int:
    """How many gameweeks the schedule actually spans.

    Derived, never pinned: read off the fixture rows so the export follows a
    38-gameweek season, a shortened one, or a partially-published launch-day
    schedule without an edit here.
    """
    return int(fixtures_df["event_id"].nunique())


def _load_live_frames() -> tuple[pd.DataFrame, pd.DataFrame]:
    """teams_df + fixtures_df pulled from the LIVE FPL API (new season).

    Team ids are re-assigned every season (promotions/relegations), so both the
    team roster and the fixture schedule must come from the live bootstrap /
    fixtures endpoints — never reuse last season's parquet. Fixtures whose
    ``event`` is null (season tail not yet scheduled at launch) are dropped.
    """
    from fpl_api_client.fpl_client import get_bootstrap, get_all_fixtures  # noqa: E402

    boot = get_bootstrap()
    teams_df = pd.DataFrame(
        [
            {"team_id": int(t["id"]), "short_name": t["short_name"], "name": t["name"]}
            for t in boot["teams"]
        ]
    )

    rows = []
    for f in get_all_fixtures():
        ev = f.get("event")
        if ev is None:
            continue  # unscheduled tail — no GW assigned yet
        rows.append(
            {
                "event_id": int(ev),
                "team_h": int(f["team_h"]),
                "team_a": int(f["team_a"]),
                "team_h_difficulty": int(f["team_h_difficulty"]),
                "team_a_difficulty": int(f["team_a_difficulty"]),
                # Carried purely so gameweeks_played (below) is measured from
                # the same frame on every path -- a season-start run must be
                # able to say "0 played" as a fact, not as an assumption.
                "team_h_score": f.get("team_h_score"),
                "team_a_score": f.get("team_a_score"),
                "finished": bool(f.get("finished")),
            }
        )
    fixtures_df = pd.DataFrame(rows)
    return teams_df, fixtures_df


def _teams_min(teams_df: pd.DataFrame) -> list[dict]:
    """Teams WITHOUT strength fields — this forces the engine's thresholds to
    None so _fixture_band reads each fixture's injected `difficulty` band."""
    return [
        {"id": int(r["team_id"]), "short_name": r["short_name"], "name": r["name"]}
        for _, r in teams_df.iterrows()
    ]


def _base_team_fixtures(fixtures_df: pd.DataFrame) -> dict[int, list[dict]]:
    """Per-team fixture list with `difficulty` = FPL FDR."""
    tf: dict[int, list[dict]] = {}
    for _, row in fixtures_df.sort_values("event_id").iterrows():
        gw = int(row["event_id"])
        home_id, away_id = int(row["team_h"]), int(row["team_a"])
        tf.setdefault(home_id, []).append({
            "gameweek": gw, "opponent_team": away_id, "is_home": True,
            "difficulty": int(row["team_h_difficulty"]),
        })
        tf.setdefault(away_id, []).append({
            "gameweek": gw, "opponent_team": home_id, "is_home": False,
            "difficulty": int(row["team_a_difficulty"]),
        })
    return tf


def build_fdr_bootstraps(
    teams_df: pd.DataFrame, fixtures_df: pd.DataFrame
) -> tuple[dict, dict]:
    """(attack_boot, defence_boot): strength stripped, `difficulty` = FPL FDR
    on both, so the engine bands every fixture from FDR alone."""
    boot = {
        "teams": _teams_min(teams_df),
        "team_fixtures": _base_team_fixtures(fixtures_df),
        "events": [],
    }
    return boot, boot


def gameweeks_played(fixtures_df: pd.DataFrame) -> int:
    """How many gameweeks have at least one finished, fully-scored fixture.

    Read off the same frame the bands were built from, using the same "final
    results only" rule -- so the number stamped on
    the bundle describes the data that actually shaped it.
    """
    columns = set(fixtures_df.columns)
    if not {"event_id", "team_h_score", "team_a_score"} <= columns:
        return 0
    scored = fixtures_df["team_h_score"].notna() & fixtures_df["team_a_score"].notna()
    if "finished" in columns:
        scored &= fixtures_df["finished"].fillna(False).astype(bool)
    if not scored.any():
        return 0
    return int(fixtures_df.loc[scored, "event_id"].nunique())


def fdr_mismatches(out: dict, teams_df: pd.DataFrame, fixtures_df: pd.DataFrame) -> int:
    """How many rendered cells (both axes, every team and gameweek) show a band
    that is NOT FPL's FDR for that fixture. 0 = the bundle is FPL's difficulty.

    Measured from the OUTPUT against the input fixtures, never inferred from
    which code path ran.
    """
    short = {int(r["team_id"]): r["short_name"] for _, r in teams_df.iterrows()}
    fdr: dict[tuple[str, int, str, bool], int] = {}
    for _, r in fixtures_df.iterrows():
        gw, h, a = int(r["event_id"]), short[int(r["team_h"])], short[int(r["team_a"])]
        fdr[(h, gw, a, True)] = int(r["team_h_difficulty"])
        fdr[(a, gw, h, False)] = int(r["team_a_difficulty"])
    bad = 0
    for axis in AXES:
        for bucket in out[axis].values():
            for team in bucket["teams"]:
                for cell in team["series"]:
                    for fx in cell.get("fixtures", []):
                        key = (team["team_short"], cell["gameweek"], fx["opponent_short"], fx["is_home"])
                        if fdr.get(key) != fx["band"]:
                            bad += 1
    return bad


def build_generation_meta(out: dict, *, season: str, source: str, played: int, mismatches: int) -> dict:
    """The provenance block the /fixtures card stamps itself from.

    ``bands_equal_fdr`` is computed from the rendered output (see
    fdr_mismatches), not from ``source``.
    """
    # Shape first: a stale multi-bucket bundle must fail by name here, not with
    # a KeyError from whichever measurement happens to touch it first.
    bucket = out["attack"][_bucket_key(out)]
    gameweeks = [cell["gameweek"] for cell in bucket["teams"][0]["series"]]
    return {
        "generated_at": datetime.now(tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "season": season,
        "season_label": season_label(season),
        "source": source,
        "gameweeks_played": played,
        "bands_equal_fdr": mismatches == 0,
        "fdr_mismatches": mismatches,
        "teams": len(bucket["teams"]),
        # Coverage is READ BACK OFF the emitted series, not copied from the
        # horizon we asked for. The engine clamps, drops gameweeks with no
        # fixtures, and stops early on a partial schedule -- so the number we
        # requested and the number we shipped are different questions, and only
        # the second one protects the screen.
        "source_horizon": int(bucket["horizon"]),
        "covers_gameweeks": [min(gameweeks), max(gameweeks)] if gameweeks else [],
        "gameweek_columns": len(gameweeks),
    }


def _bucket_key(out: dict) -> str:
    """The single exported bucket's key."""
    keys = list(out["attack"])
    if len(keys) != 1:
        raise AssertionError(f"expected exactly one exported bucket, got {keys}")
    return keys[0]


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--out", type=str, default=None,
        help="Output path. Defaults to the committed /fixtures path.",
    )
    parser.add_argument(
        "--season", type=str, default=None,
        help=f"Season key. Only {NEW_SEASON} (the live season) is accepted: the "
             "public FPL API serves the current season only, so any other key "
             "would stamp one season's name onto another season's data.",
    )
    args = parser.parse_args()
    if args.season is not None and args.season != NEW_SEASON:
        parser.error(f"--season must be {NEW_SEASON} (the live season); got {args.season}")
    return args


def main() -> None:
    args = parse_args()
    season, source = NEW_SEASON, "fpl_fdr"
    out_path = args.out or _OUT_PATH_NEW
    teams_df, fixtures_df = _load_live_frames()
    attack_boot, defence_boot = build_fdr_bootstraps(teams_df, fixtures_df)
    boots = {"attack": attack_boot, "defence": defence_boot}

    horizon = full_season_horizon(fixtures_df)
    out: dict = {}
    for axis in AXES:
        # _max_horizon is the engine's explicit opt-in past the rail that
        # bounds live chat input (fixture_outlook._MAX_HORIZON = 15). A static
        # file read for months is not user input, and 15 gameweeks of coverage
        # would put the same cliff four months out instead of six weeks out.
        out[axis] = {
            str(horizon): fixture_outlook.get_all_team_outlooks(
                boots[axis], axis=axis, horizon=horizon, _max_horizon=horizon
            )
        }

    out["generation"] = build_generation_meta(
        out, season=season, source=source, played=gameweeks_played(fixtures_df),
        mismatches=fdr_mismatches(out, teams_df, fixtures_df),
    )

    os.makedirs(os.path.dirname(out_path) or ".", exist_ok=True)
    with open(out_path, "w", encoding="utf-8") as f:
        json.dump(out, f, ensure_ascii=False, separators=(",", ":"))

    meta = out["generation"]
    covers = meta["covers_gameweeks"]
    if meta["gameweek_columns"] < MIN_EXPORTED_GAMEWEEKS:
        print(
            f"\nREFUSING TO SHIP: the bundle covers only {meta['gameweek_columns']} "
            f"gameweek(s) (J{covers[0]}-J{covers[-1]}). The screen's largest "
            "selector asks for 10, so this would start truncating immediately. "
            "Check the schedule the FPL API returned.",
            file=sys.stderr,
        )
        sys.exit(1)

    size_kb = os.path.getsize(out_path) / 1024
    print(f"wrote {out_path} ({size_kb:.1f} KB)")
    print(f"  covers J{covers[0]}-J{covers[-1]} "
          f"({meta['gameweek_columns']} gameweek columns)")
    print(f"  season={meta['season']} source={meta['source']} "
          f"gameweeks_played={meta['gameweeks_played']}")
    print(f"  bands_equal_fdr={meta['bands_equal_fdr']} (cells that differ from FPL's FDR: "
          f"{meta['fdr_mismatches']})")

    if not meta["bands_equal_fdr"]:
        # Always on: this is the policy, not an option. The file is written for
        # inspection but must not be shipped.
        print(
            f"\nFAILED: {meta['fdr_mismatches']} cell(s) differ from FPL's FDR. "
            f"The bundle was written to {out_path} for inspection but must not be shipped.",
            file=sys.stderr,
        )
        sys.exit(1)


if __name__ == "__main__":
    main()
