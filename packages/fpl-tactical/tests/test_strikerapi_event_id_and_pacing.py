"""A shot is told from a repeat by the source's event_id (never by its fields), and the client keeps to the
source's rate limits. Synthetic data only; an injected clock and sleep, no network, no key."""

from __future__ import annotations

import json

import pandas as pd
import pytest

from fpl_tactical import cli, publish, strikerapi_client as sc, strikerapi_ingest as si
from fpl_tactical import strikerapi_manifest as sm
from fpl_tactical.paths import SOURCE_STRIKERAPI, source_pointer_path, source_shots_path
from fpl_tactical.strikerapi_client import StrikerApiClient, StrikerApiError
from fpl_tactical.strikerapi_raw import RawCache

from .test_strikerapi_catch_up import FOUR, league, make_api, round_robin, team_calls
from .test_strikerapi_ingest import (FIXTURES, G1, G2, NOW, SEASON, FakeApi, client_for, fixture, frame, game,
                                     sched_for, shot, two_sided)

G3 = game(3, "CHE", "FUL")


def seed_with_manifest():
    first = two_sided(1, 0)
    manifest = sm.build_manifest(first, sched_for(G1), ["1"], FIXTURES[:1], {"1": NOW})
    si.write_working_store(first, si._build_pointer(first, SEASON, {}, [], NOW, None, manifest=manifest), SEASON)


def rebound_pair(gid, team):
    """Two real shots equal in every stored field: same player, minute, spot and xG, two event ids."""
    return [shot(gid, team, player="Same Player", minute=40, x=0.12, y=0.8, xg=0.31) for _ in range(2)]


# ---------------------------------------------------------------- identity


def test_two_real_shots_equal_in_every_stored_field_pass_the_first_run_and_a_later_sync(tmp_tactical_root):
    seed_with_manifest()
    fix = FIXTURES + [fixture("Chelsea", "Fulham", 1, 0, gw=10)]
    shots2 = [shot(2, "LIV", outcome="goal")] + rebound_pair(2, "LIV") + [shot(2, "EVE", minute=41)]
    si.sync(SEASON, client_for(FakeApi([G1, G2, G3], {"2": shots2})), fix[:2], now=NOW)
    df = si.read_working_store(SEASON)[0]
    assert df.duplicated(["match_id", "shooting_team", "player", "minute", "x", "y"]).sum() == 1  # equal rows are stored
    shots3 = [shot(3, "CHE", outcome="goal"), shot(3, "FUL", minute=30)]
    si.sync(SEASON, client_for(FakeApi([G1, G2, G3], {"2": shots2, "3": shots3})), fix, now=NOW)  # re-validates all
    assert si.read_working_store(SEASON)[0]["match_id"].nunique() == 3


def test_a_repeated_event_id_in_a_game_fails_closed():
    shots = [shot(1, "ARS"), shot(1, "MNC", minute=20)]
    shots[1]["event_id"] = shots[0]["event_id"]
    with pytest.raises(si.IngestError, match="event_id repeated"):
        frame(shots, [G1])


def test_the_same_event_id_in_two_games_is_two_shots():
    a, b = shot(1, "ARS"), shot(2, "LIV")
    b["event_id"] = a["event_id"]
    assert len(frame([a, b], [G1, G2])) == 2


@pytest.mark.parametrize("missing", [None, ""])
def test_a_shot_without_an_event_id_fails_closed(missing):
    bad = shot(1, "ARS")
    bad["event_id"] = missing
    with pytest.raises(si.IngestError, match="event_id"):
        frame([bad], [G1])
    nokey = shot(1, "ARS")
    del nokey["event_id"]
    with pytest.raises(si.IngestError, match="event_id"):
        frame([nokey], [G1])


def test_a_repeated_event_id_in_a_sync_publishes_nothing(tmp_tactical_root):
    seed_with_manifest()
    before = si.read_working_store(SEASON)[0].copy()
    shots = [shot(2, "LIV", outcome="goal"), shot(2, "EVE", minute=41)]
    shots[1]["event_id"] = shots[0]["event_id"]
    with pytest.raises(si.IngestError):
        si.sync(SEASON, client_for(FakeApi([G1, G2], {"2": shots})), FIXTURES, now=NOW)
    pd.testing.assert_frame_equal(si.read_working_store(SEASON)[0], before)


def test_the_by_team_route_checks_event_ids_too(tmp_tactical_root):
    seed_with_manifest()
    games, shots, fixtures = league(round_robin(FOUR))
    shots["100"][1]["event_id"] = shots["100"][0]["event_id"]  # one match, two shots, one id
    with pytest.raises(si.IngestError, match="event_id"):
        si.sync(SEASON, client_for(make_api(games, shots)), fixtures, now=NOW)


# ---------------------------------------------------------------- a match stored twice, a shot lost


def test_a_match_stored_twice_or_a_shot_lost_fails_against_the_raw_counts():
    df = two_sided(1, 0)
    fx = [fixture("Arsenal", "Manchester City", 1, 0)]
    expected = {1: (2, 1)}
    assert si.validate_store(df, fx, NOW, expected_counts={1: (len(df[df["is_home_shot"]]),
                                                               len(df[~df["is_home_shot"]]))}) == []
    twice = pd.concat([df, df], ignore_index=True)
    assert any("match 1 holds" in p for p in si.validate_store(twice, fx, NOW, expected_counts=expected))
    assert any("match 1 holds" in p for p in si.validate_store(df.iloc[1:], fx, NOW, expected_counts=expected))


def test_a_match_already_in_the_store_is_refused_by_the_sync(tmp_tactical_root, monkeypatch):
    seed_with_manifest()
    several_fixtures = FIXTURES[:1]
    monkeypatch.setattr(si, "due_fixtures", lambda fixtures, stored, now: [FIXTURES[0]])  # ignores the store
    with pytest.raises(si.ValidationFailed, match="already in the store|match 1 holds"):
        si.sync(SEASON, client_for(FakeApi([G1], {"1": [shot(1, "ARS", outcome="goal"), shot(1, "MNC", minute=20)]})),
                several_fixtures, now=NOW)


def test_the_publish_gate_checks_each_match_against_the_manifest_not_only_the_total(tmp_tactical_root):
    first = two_sided(1, 0)
    second = frame([shot(2, "LIV", outcome="goal"), shot(2, "LIV", minute=9), shot(2, "EVE", minute=41)], [G2])
    both = pd.concat([first, second], ignore_index=True)
    manifest = sm.build_manifest(both, sched_for(G1, G2), ["1", "2"], FIXTURES, {"1": NOW, "2": NOW})
    # one row moves from match 2 to match 1: the total still adds up
    moved = both.copy()
    moved.loc[moved.index[-1], "match_id"] = 1
    si.write_working_store(moved, si._build_pointer(both, SEASON, {}, [], NOW, None, manifest=manifest), SEASON)
    with pytest.raises(RuntimeError, match="match 1 holds|match 2 holds"):
        publish._check_strikerapi_pair(source_pointer_path(SEASON, SOURCE_STRIKERAPI),
                                       source_shots_path(SEASON, SOURCE_STRIKERAPI))
    si.write_working_store(both, si._build_pointer(both, SEASON, {}, [], NOW, None, manifest=manifest), SEASON)
    publish._check_strikerapi_pair(source_pointer_path(SEASON, SOURCE_STRIKERAPI),
                                   source_shots_path(SEASON, SOURCE_STRIKERAPI))


# ---------------------------------------------------------------- pacing and 429


class Clock:
    def __init__(self):
        self.now, self.slept = 1000.0, []

    def __call__(self):
        return self.now

    def sleep(self, seconds):
        self.slept.append(seconds)
        self.now += seconds


def scripted(replies):
    """A transport answering from *replies*: (status, remaining credits)."""
    seen = []

    def transport(url, headers, body):
        status, remaining = replies[len(seen)]
        seen.append(status)
        hdr = {"x-credits-remaining": str(remaining), "x-credits-used": "10" if status == 200 else "0"}
        return status, hdr, json.dumps({"data": {"games": [], "next_offset": None}})

    return transport, seen


def paced_client(replies):
    clock = Clock()
    transport, seen = scripted(replies)
    return StrikerApiClient(api_key="k", transport=transport, sleep=clock.sleep, clock=clock), clock, seen


def test_calls_are_not_paced_above_100_credits_and_are_once_the_balance_falls_under_it():
    client, clock, _ = paced_client([(200, 120), (200, 105), (200, 95), (200, 85), (200, 75)])
    for _ in range(5):
        client.call("list_games", {})
    # the 3rd call left 95: the 4th and 5th wait for the 7 s spacing; none before it
    assert clock.slept == [sc.PACE_SECONDS, sc.PACE_SECONDS]


def test_a_slow_call_needs_no_extra_wait():
    client, clock, _ = paced_client([(200, 95), (200, 85)])
    client.call("list_games", {})
    clock.now += 20
    client.call("list_games", {})
    assert clock.slept == []


def test_a_429_waits_and_retries_then_succeeds():
    client, clock, seen = paced_client([(429, 300), (200, 290)])
    assert client.call("list_games", {}) == {"games": [], "next_offset": None}
    assert seen == [429, 200] and clock.slept == [sc.RETRY_429_WAIT] and client.credits_spent == 10


def test_a_429_that_keeps_coming_stops_after_a_fixed_number_of_waits():
    client, clock, seen = paced_client([(429, 300)] * 10)
    with pytest.raises(StrikerApiError, match="429"):
        client.call("list_games", {})
    assert len(seen) == sc.RETRY_429_MAX + 1 and clock.slept == [sc.RETRY_429_WAIT] * sc.RETRY_429_MAX


def test_retry_after_is_honoured_within_a_cap():
    clock, calls = Clock(), []

    def transport(url, headers, body):
        calls.append(1)
        if len(calls) == 1:
            return 429, {"Retry-After": "9999"}, "{}"
        return 200, {}, json.dumps({"data": {}})

    StrikerApiClient(api_key="k", transport=transport, sleep=clock.sleep, clock=clock).call("t", {})
    assert clock.slept == [sc.RETRY_429_WAIT_CAP]


def test_402_says_the_credits_are_exhausted():
    client, _, _ = paced_client([(402, 0)])
    with pytest.raises(StrikerApiError, match="402.*exhausted"):
        client.call("list_games", {})


def test_a_429_in_the_middle_of_the_clubs_stops_and_keeps_what_was_paid(tmp_tactical_root):
    seed_with_manifest()
    games, shots, fixtures = league(round_robin(FOUR))
    api = make_api(games, shots)
    clock, answered = Clock(), []

    def transport(url, headers, body):
        if "team" in json.loads(body) and len(answered) >= 3:
            return 429, {}, "{}"
        answered.append(1) if "team" in json.loads(body) else None
        return api(url, headers, body)

    client = StrikerApiClient(api_key="k", transport=transport, sleep=clock.sleep, clock=clock)
    before = si.read_working_store(SEASON)[0].copy()
    with pytest.raises(StrikerApiError, match="429"):
        si.sync(SEASON, client, fixtures, now=NOW)
    pd.testing.assert_frame_equal(si.read_working_store(SEASON)[0], before)
    kept = sorted(p.name for p in RawCache(SEASON).dir.glob("teamsync_*"))
    assert len(kept) == 3 and len(clock.slept) == sc.RETRY_429_MAX
    rerun = make_api(games, shots)
    si.sync(SEASON, client_for(rerun), fixtures, now=NOW)
    assert len(team_calls(rerun)) == 1  # only the club that was missing


def test_a_failed_run_prints_what_it_spent_and_what_is_left(monkeypatch, capsys):
    class Stub:
        credits_spent, credits_remaining = 40, 95

    monkeypatch.setattr(sc, "StrikerApiClient", Stub)
    monkeypatch.setattr(si, "fetch_fpl_fixtures", lambda *a, **k: [])
    monkeypatch.setattr(cli, "_raw_cache", lambda *a, **k: None)

    def boom(*a, **k):
        raise StrikerApiError("list_games answered HTTP 429")

    monkeypatch.setattr(si, "sync", boom)
    assert cli.main(["strikerapi-sync", "--season", SEASON]) == 1
    err = capsys.readouterr().err
    assert "FAILED" in err and "credits spent this run: 40" in err and "95 remaining" in err
