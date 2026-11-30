"""The StrikerAPI match manifest, the fixture join, the zero-shot rule and the backfill (composable answers, PR 2).

Synthetic data only, in the real response shape (the ingest tests' builders). No network, no key, no R2: the
backfill reads a local raw cache in a temp folder.
"""

from __future__ import annotations

import json
from datetime import timedelta

import pandas as pd
import pytest

from fpl_tactical import publish
from fpl_tactical import strikerapi_ingest as si
from fpl_tactical import strikerapi_manifest as sm
from fpl_tactical.strikerapi_raw import RawCache
from .test_strikerapi_ingest import (G1, KICKOFF, NOW, SEASON, FakeApi, client_for, fixture, frame, game,
                                    sched_for, shot, two_sided)


def fx(home, away, hs, as_, fpl_id, kickoff=KICKOFF, **kw):
    f = fixture(home, away, hs, as_, kickoff=kickoff, **kw)
    return si.FplFixture(**{**f.__dict__, "fpl_id": fpl_id})


ARS_MCI = fx("Arsenal", "Manchester City", 1, 0, 101)


# ------------------------------------------------------------------------------------------------- the join

def test_a_game_joins_the_fixture_of_the_same_clubs_within_a_day():
    sched = sched_for(game(1, "ARS", "MNC", kickoff=KICKOFF + timedelta(hours=20)))
    assert sm.join_fixtures(sched, [ARS_MCI]) == {"1": 101}


def test_a_rescheduled_fixture_is_never_guessed_and_is_named():
    moved = fx("Arsenal", "Manchester City", 1, 0, 101, kickoff=KICKOFF + timedelta(days=3))
    sched = sched_for(G1)
    assert sm.join_fixtures(sched, [moved]) == {"1": None}
    manifest = sm.build_manifest(two_sided(1, 0), sched, ["1"], [moved], {"1": NOW})
    assert manifest[0]["fixture_id"] is None
    assert sm.unmapped(manifest) == ["Arsenal-Manchester City (2026-10-03)"]


def test_two_candidates_or_a_fixture_claimed_twice_join_nothing():
    twice = [ARS_MCI, fx("Arsenal", "Manchester City", 1, 0, 102, kickoff=KICKOFF + timedelta(hours=12))]
    assert sm.join_fixtures(sched_for(G1), twice) == {"1": None}
    two_games = sched_for(G1, game(9, "ARS", "MNC", kickoff=KICKOFF + timedelta(hours=6)))
    assert sm.join_fixtures(two_games, [ARS_MCI]) == {"1": None, "9": None}


# ------------------------------------------------------------------------------------------- the zero rule

def test_a_zero_zero_with_shots_is_an_ordinary_covered_match():
    df = frame([shot(1, "ARS", minute=10), shot(1, "MNC", minute=20)], [G1])
    nil = fx("Arsenal", "Manchester City", 0, 0, 101)
    assert si.validate_store(df, [nil], NOW) == []
    entry = sm.build_manifest(df, sched_for(G1), ["1"], [nil], {"1": NOW})[0]
    assert (entry["shots_home"], entry["shots_away"]) == (1, 1)


def test_an_own_goal_with_no_shot_is_a_confirmed_zero_only_on_a_final_fetched_match():
    df = frame([shot(1, "ARS", minute=10)], [G1])                  # City took no shot
    own_goal = fx("Arsenal", "Manchester City", 0, 1, 101, own_a=1)  # an Arsenal player put it in his own net
    pair = {("Arsenal", "Manchester City")}
    assert si.validate_store(df, [own_goal], NOW, pair) == []
    assert any("no shots for one side" in p for p in si.validate_store(df, [own_goal], NOW))     # not vouched
    real_goal = fx("Arsenal", "Manchester City", 0, 1, 101)          # a City goal needs a City shot
    assert any("no shots for one side" in p for p in si.validate_store(df, [real_goal], NOW, pair))


def test_a_match_with_no_shots_at_all_needs_the_final_record_and_no_fpl_goal():
    empty = frame([shot(1, "ARS", minute=10)], [G1]).iloc[0:0]
    nil = fx("Arsenal", "Manchester City", 0, 0, 101)
    df = pd.concat([empty, frame([shot(2, "LIV", minute=5), shot(2, "EVE", minute=6)], [game(2, "LIV", "EVE")])])
    liv = fx("Liverpool", "Everton", 0, 0, 102)
    assert si.validate_store(df, [nil, liv], NOW, {("Arsenal", "Manchester City")}) == []
    assert any("missing match" in p for p in si.validate_store(df, [nil, liv], NOW))


def test_the_zero_rule_is_stated_in_the_validator():
    doc = si.validate_store.__doc__
    assert "final" in doc and "own goal" in doc and "zero goals included" in doc


# ---------------------------------------------------------------------------------------------- the ingest

def seed_manifest_store():
    first = frame([shot(1, "ARS", outcome="goal"), shot(1, "ARS", minute=70), shot(1, "MNC", minute=71)], [G1])
    manifest = sm.build_manifest(first, sched_for(G1), ["1"], [ARS_MCI], {"1": NOW})
    si.write_working_store(first, si._build_pointer(first, SEASON, {}, [], NOW, None, manifest=manifest), SEASON)


def test_sync_writes_a_confirmed_zero_side_and_the_manifest_adds_up(tmp_tactical_root):
    seed_manifest_store()
    g2 = game(2, "LIV", "EVE")
    liv = fx("Liverpool", "Everton", 1, 0, 202, gw=9)
    api = FakeApi([G1, g2], {"2": [shot(2, "LIV", outcome="goal"), shot(2, "LIV", minute=40)]})   # Everton: none
    rep = si.sync(SEASON, client_for(api), [ARS_MCI, liv], now=NOW)
    assert rep.action == "synced"
    df, ptr = si.read_working_store(SEASON)
    entries = {e["match_id"]: e for e in ptr["matches"]}
    assert (entries[2]["fixture_id"], entries[2]["final"], entries[2]["shots_away"]) == (202, True, 0)
    assert entries[1]["fixture_id"] == 101                          # the earlier entry is carried
    assert sm.manifest_problems(ptr["matches"], len(df)) == []


def test_a_store_from_before_the_manifest_keeps_none_until_the_backfill(tmp_tactical_root):
    first = two_sided(1, 0)
    si.write_working_store(first, si._build_pointer(first, SEASON, {}, [], NOW, None), SEASON)
    g2 = game(2, "LIV", "EVE")
    api = FakeApi([G1, g2], {"2": [shot(2, "LIV", outcome="goal"), shot(2, "EVE", minute=4)]})
    si.sync(SEASON, client_for(api), [ARS_MCI, fx("Liverpool", "Everton", 1, 0, 202)], now=NOW)
    assert "matches" not in si.read_working_store(SEASON)[1]       # never a partial manifest


def test_the_pair_check_refuses_a_manifest_that_does_not_add_up(tmp_tactical_root):
    seed_manifest_store()
    df, ptr = si.read_working_store(SEASON)
    ptr["matches"][0]["shots_home"] += 1
    si.write_working_store(df, ptr, SEASON)
    from fpl_tactical.paths import SOURCE_STRIKERAPI, source_pointer_path, source_shots_path
    with pytest.raises(RuntimeError, match="manifest counts"):
        publish._check_strikerapi_pair(source_pointer_path(SEASON, SOURCE_STRIKERAPI),
                                       source_shots_path(SEASON, SOURCE_STRIKERAPI))


# ---------------------------------------------------------------------------------------------- the backfill

def keep(cache, tool, request, data, when):
    cache.put(tool, request, json.dumps({"data": data}), when)


def legacy_store_with_kept_raw(tmp_tactical_root, keep_game_2=True):
    g2 = game(2, "LIV", "EVE")
    df = pd.concat([two_sided(1, 0), frame([shot(2, "LIV", outcome="goal"), shot(2, "EVE", minute=4)], [g2])],
                   ignore_index=True)
    si.write_working_store(df, si._build_pointer(df, SEASON, {}, [], NOW, None), SEASON)
    cache = RawCache(SEASON)
    keep(cache, "list_games", {"offset": 0}, {"games": [G1, g2], "next_offset": None}, NOW)
    keep(cache, "get_shot_map", {"game_id": "1"}, {"shots": []}, NOW - timedelta(hours=1))
    if keep_game_2:
        keep(cache, "get_shot_map", {"game_id": "2"}, {"shots": []}, NOW)
    return [ARS_MCI, fx("Liverpool", "Everton", 1, 0, 202)]


def no_r2(monkeypatch):
    def boom():
        raise AssertionError("the backfill must not build an R2 client")
    monkeypatch.setattr(publish, "_make_r2_client", boom)


def test_the_backfill_builds_the_manifest_from_kept_responses_only(tmp_tactical_root, monkeypatch):
    no_r2(monkeypatch)
    fixtures = legacy_store_with_kept_raw(tmp_tactical_root)
    report = sm.backfill_manifest(SEASON, fixtures)
    assert report.problems == [] and report.missing == [] and not report.wrote
    assert [(e["match_id"], e["fixture_id"]) for e in report.manifest] == [(1, 101), (2, 202)]
    assert report.manifest[0]["ingested_at"] == (NOW - timedelta(hours=1)).strftime("%Y-%m-%dT%H:%M:%SZ")
    assert "matches" not in si.read_working_store(SEASON)[1]       # nothing written without apply


def test_applied_it_rewrites_only_the_local_pointer(tmp_tactical_root, monkeypatch):
    no_r2(monkeypatch)
    fixtures = legacy_store_with_kept_raw(tmp_tactical_root)
    before = si.read_working_store(SEASON)[0]
    report = sm.backfill_manifest(SEASON, fixtures, apply=True)
    df, ptr = si.read_working_store(SEASON)
    assert report.wrote and ptr["matches"] == report.manifest
    pd.testing.assert_frame_equal(df, before)


def test_a_match_only_r2_holds_is_reported_missing_never_fetched(tmp_tactical_root, monkeypatch):
    no_r2(monkeypatch)
    fixtures = legacy_store_with_kept_raw(tmp_tactical_root, keep_game_2=False)
    report = sm.backfill_manifest(SEASON, fixtures, apply=True)
    assert report.missing == ["2: no kept response (Liverpool-Everton)"]
    assert report.problems and not report.wrote
    assert "matches" not in si.read_working_store(SEASON)[1]
