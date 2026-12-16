"""The shot sync's catch-up by team: the cheaper route, never paying twice, the dry run.

Synthetic clubs, scores and shots only; a fake transport, no network, no key.
"""

from __future__ import annotations

import json
import os
from datetime import timedelta

import pandas as pd
import pytest

from fpl_tactical import cli, strikerapi_client, strikerapi_ingest as si
from fpl_tactical.strikerapi_client import StrikerApiError
from fpl_tactical.strikerapi_raw import RawCache
from fpl_tactical.teams import API_CODE_TO_STORE

from .r2_fake import FakeR2
from .test_strikerapi_ingest import G1, KICKOFF, SEASON, FakeApi, client_for, fixture, game, seed_store, shot

CODES = sorted(API_CODE_TO_STORE)
NOW = KICKOFF + timedelta(days=10)
DAY = timedelta(days=1)


def league(pairs, first_gid=100, gw=12):
    """[(home code, away code)] -> (games, shots by game id, fixtures); every match ends 1-0."""
    games, shots, fixtures = [], {}, []
    for m, (h, a) in enumerate(pairs):
        gid, kick = first_gid + m, KICKOFF + timedelta(hours=m)
        games.append(game(gid, h, a, kickoff=kick))
        shots[str(gid)] = [shot(gid, h, outcome="goal", minute=10), shot(gid, a, minute=20)]
        fixtures.append(fixture(API_CODE_TO_STORE[h], API_CODE_TO_STORE[a], 1, 0, kickoff=kick, gw=gw + m // 10))
    return games, shots, fixtures


def forty():
    return league([(CODES[i], CODES[(i + 1) % 20]) for i in range(20)]
                  + [(CODES[i], CODES[(i + 2) % 20]) for i in range(20)])


def round_robin(clubs, reverse=False):
    pairs = [(a, b) for i, a in enumerate(clubs) for b in clubs[i + 1:]]
    return [(b, a) for a, b in pairs] if reverse else pairs


FOUR = ["AVL", "BHA", "BOU", "BRE"]


def make_api(games, shots, **kw):
    return FakeApi([G1] + games, shots, **kw)


class DyingApi(FakeApi):
    """Answers *after* team calls, then the transport fails: the process died mid-way."""

    def __init__(self, *a, after, **kw):
        super().__init__(*a, **kw)
        self.after = after

    def __call__(self, url, headers, body):
        if "team" in json.loads(body) and sum("team" in r for _, r in self.calls) >= self.after:
            raise StrikerApiError("the connection died")
        return super().__call__(url, headers, body)


class LateApi(FakeApi):
    """A source that is late: team responses leave out the *hidden* games (by game id they answer fully)."""

    def __init__(self, *a, hidden=(), **kw):
        super().__init__(*a, **kw)
        self.hidden = set(hidden)

    def __call__(self, url, headers, body):
        status, hdr, text = super().__call__(url, headers, body)
        if "team" in json.loads(body):
            data = json.loads(text)["data"]
            data["shots"] = [s for s in data["shots"] if s["game_id"] not in self.hidden]
            text = json.dumps({"data": data})
        return status, hdr, text


def keep_old_team_files(cache, fetched_at):
    for code in CODES:
        cache.put("get_shot_map", {"team": code, "season": 2026}, json.dumps({"data": {"shots": []}}), fetched_at)


def team_calls(api):
    return [r for t, r in api.calls if t == "get_shot_map" and "team" in r]


def game_calls(api):
    return [r for t, r in api.calls if t == "get_shot_map" and "game_id" in r]


def sorted_rows(df):
    return df.sort_values(["match_id", "shooting_team", "minute"]).reset_index(drop=True)


def raw_files(root):
    return {str(p.relative_to(root)): p.read_bytes() for p in sorted(root.rglob("*")) if p.is_file()}


# ---------------------------------------------------------------- the route


def test_forty_due_matches_go_by_team_for_202(tmp_tactical_root):
    seed_store(tmp_tactical_root)
    games, shots, fixtures = forty()
    dry = si.sync_dry_run(SEASON, fixtures, RawCache(SEASON, readonly=True), now=NOW)
    assert (dry.route, dry.credits_estimated, dry.by_match_credits, dry.by_team_credits) == ("team", 202, 400, 200)
    api = make_api(games, shots)
    rep = si.sync(SEASON, client_for(api), fixtures, now=NOW, max_credits=202)
    assert rep.action == "synced" and rep.route == "team" and rep.fetched == 40 and rep.credits_spent == 202
    assert len(team_calls(api)) == 20 and game_calls(api) == []
    assert si.read_working_store(SEASON)[0]["match_id"].nunique() == 41


def test_ten_due_matches_go_by_match_for_102(tmp_tactical_root):
    seed_store(tmp_tactical_root)
    games, shots, fixtures = league([(CODES[2 * i], CODES[2 * i + 1]) for i in range(10)])
    dry = si.sync_dry_run(SEASON, fixtures, RawCache(SEASON, readonly=True), now=NOW)
    assert (dry.route, dry.credits_estimated, dry.by_team_credits) == ("match", 102, 200)
    api = make_api(games, shots)
    rep = si.sync(SEASON, client_for(api), fixtures, now=NOW)
    assert rep.route == "match" and rep.credits_spent == 102 and team_calls(api) == []


def test_a_tie_goes_by_match(tmp_tactical_root):
    seed_store(tmp_tactical_root)
    games, shots, fixtures = league([("AVL", "BHA"), ("BHA", "BOU"), ("BOU", "AVL")])  # 3 matches, 3 clubs
    dry = si.sync_dry_run(SEASON, fixtures, RawCache(SEASON, readonly=True), now=NOW)
    assert dry.by_match_credits == dry.by_team_credits == 30 and dry.route == "match"
    api = make_api(games, shots)
    assert si.sync(SEASON, client_for(api), fixtures, now=NOW).route == "match" and team_calls(api) == []


def test_both_routes_store_the_same_rows(tmp_tactical_root, tmp_path_factory, monkeypatch):
    games, shots, fixtures = league(round_robin(FOUR))
    seed_store(tmp_tactical_root)
    by_team = make_api(games, shots)
    si.sync(SEASON, client_for(by_team), fixtures, now=NOW)
    assert team_calls(by_team) and not game_calls(by_team)
    team_rows = si.read_working_store(SEASON)[0]

    monkeypatch.setenv("FPL_TACTICAL_ROOT", str(tmp_path_factory.mktemp("by_match")))
    monkeypatch.setattr(si.CatchUpPlan, "route", property(lambda self: "match" if self.unpaid else "none"))
    seed_store(None)
    by_match = make_api(games, shots)
    si.sync(SEASON, client_for(by_match), fixtures, now=NOW)
    assert game_calls(by_match) and not team_calls(by_match)
    pd.testing.assert_frame_equal(sorted_rows(si.read_working_store(SEASON)[0]), sorted_rows(team_rows))


def test_stored_rows_stay_byte_for_byte_when_the_team_responses_carry_them_again(tmp_tactical_root):
    seed_store(tmp_tactical_root)
    before = si.read_working_store(SEASON)[0]
    games, shots, fixtures = league(round_robin(FOUR))
    shots["1"] = [shot(1, "AVL", minute=m, x=0.5) for m in range(3)]  # the stored match, as the teams see it
    si.sync(SEASON, client_for(make_api(games, shots)), fixtures, now=NOW)
    after = si.read_working_store(SEASON)[0]
    assert after.iloc[:len(before)].to_json() == before.to_json()
    assert len(after) == len(before) + 12


# ---------------------------------------------------------------- never pay twice


def test_an_old_first_load_team_file_is_not_used_and_keeps_its_bytes(tmp_tactical_root):
    seed_store(tmp_tactical_root)
    games, shots, fixtures = league(round_robin(FOUR))
    cache = RawCache(SEASON)
    keep_old_team_files(cache, KICKOFF - 20 * DAY)
    old = {k: v for k, v in raw_files(cache.dir).items() if k.startswith("team_")}
    api = make_api(games, shots)
    si.sync(SEASON, client_for(api), fixtures, now=NOW)
    assert sorted(r["team"] for r in team_calls(api)) == FOUR  # paid, though a file of every club was kept
    after = raw_files(cache.dir)
    assert all(after[k] == v for k, v in old.items())
    assert {k for k in after if k.startswith("teamsync_")} == {f"teamsync_{c}_1.json" for c in FOUR}


def test_a_failed_check_costs_nothing_on_the_next_day(tmp_tactical_root):
    seed_store(tmp_tactical_root)
    games, shots, fixtures = league(round_robin(FOUR))
    wrong = [fixtures[0].__class__(**{**fixtures[0].__dict__, "home_score": 5})] + fixtures[1:]
    before = si.read_working_store(SEASON)[0].copy()
    with pytest.raises(si.ValidationFailed, match="goals differ"):
        si.sync(SEASON, client_for(make_api(games, shots)), wrong, now=NOW)
    pd.testing.assert_frame_equal(si.read_working_store(SEASON)[0], before)
    api = make_api(games, shots)
    rep = si.sync(SEASON, client_for(api), fixtures, now=NOW + DAY)
    assert rep.action == "synced" and api.calls == [] and rep.credits_spent == 0


def test_a_process_that_died_after_seven_clubs_pays_the_other_thirteen(tmp_tactical_root):
    seed_store(tmp_tactical_root)
    games, shots, fixtures = forty()
    with pytest.raises(StrikerApiError):
        si.sync(SEASON, client_for(DyingApi([G1] + games, shots, after=7)), fixtures, now=NOW, max_credits=202)
    assert si.read_working_store(SEASON)[0]["match_id"].nunique() == 1  # nothing published
    api = make_api(games, shots)
    rep = si.sync(SEASON, client_for(api), fixtures, now=NOW + DAY, max_credits=202)
    assert len(team_calls(api)) == 13 and [t for t, _ in api.calls].count("list_games") == 0
    assert rep.credits_spent == 130 and rep.action == "synced"


def test_a_match_one_club_file_cannot_show_is_never_half_used():
    games, shots, _ = league([("AVL", "BHA")])
    api = make_api(games, shots)
    client = client_for(api)
    cache_less = type("C", (), {"get": staticmethod(lambda name: None)})()
    home = si.TeamFile(1, KICKOFF, [s for s in shots["100"] if s["team"] == "AVL"])
    got, when = si._game_shots(client, cache_less, {"AVL": home, "BHA": None}, "100", "AVL", "BHA", KICKOFF)
    assert len(got) == 2 and when is None and game_calls(api) == [{"game_id": "100"}]


def test_a_match_that_becomes_due_between_two_runs_is_never_half_covered(tmp_tactical_root):
    seed_store(tmp_tactical_root)
    games, shots, fixtures = league(round_robin(FOUR))
    cache = RawCache(SEASON)
    first_now = fixtures[-1].due_at + timedelta(hours=1)
    # a seventh match, due only after the first run
    late_games, late_shots, late_fix = league([("BHA", "AVL")], first_gid=200)
    late_kick = first_now + timedelta(days=2)
    late_games = [game(200, "BHA", "AVL", kickoff=late_kick)]
    late_fix = [fixture("Brighton", "Aston Villa", 1, 0, kickoff=late_kick, gw=14)]
    api = make_api(games + late_games, {**shots, **late_shots})
    si.sync(SEASON, client_for(api), fixtures, now=first_now)
    old = raw_files(cache.dir)
    api2 = make_api(games + late_games, {**shots, **late_shots})
    si.sync(SEASON, client_for(api2), fixtures + late_fix, now=late_fix[0].due_at + timedelta(hours=1))
    assert team_calls(api2) == [] and game_calls(api2) == [{"game_id": "200"}]
    df = si.read_working_store(SEASON)[0]
    assert sorted(df[df["match_id"] == 200]["shooting_team"]) == ["Aston Villa", "Brighton"]
    assert all(raw_files(cache.dir)[k] == v for k, v in old.items() if k.startswith("teamsync_"))


def test_a_second_catch_up_writes_the_next_file_and_leaves_the_first_alone(tmp_tactical_root):
    seed_store(tmp_tactical_root)
    games, shots, fixtures = league(round_robin(FOUR))
    cache = RawCache(SEASON)
    si.sync(SEASON, client_for(make_api(games, shots)), fixtures, now=NOW)
    first = {k: v for k, v in raw_files(cache.dir).items() if k.startswith("teamsync_")}
    back = [(b, a) for a, b in round_robin(FOUR)]
    g2, s2, f2 = league(back, first_gid=300, gw=20)
    later = NOW + 20 * DAY
    f2 = [fixture(f.home, f.away, 1, 0, kickoff=NOW + timedelta(days=3, hours=i), gw=20) for i, f in enumerate(f2)]
    g2 = [game(300 + i, *back[i], kickoff=NOW + timedelta(days=3, hours=i)) for i in range(6)]
    api = make_api(games + g2, {**shots, **s2})
    si.sync(SEASON, client_for(api), fixtures + f2, now=later)
    files = raw_files(cache.dir)
    assert all(files[k] == v for k, v in first.items())
    assert {f"teamsync_{c}_2.json" for c in FOUR} <= set(files)
    assert sorted(r["team"] for r in team_calls(api)) == FOUR


# ---------------------------------------------------------------- the source is late


def late_setup():
    games, shots, fixtures = league(round_robin(FOUR))
    return games, shots, fixtures


def test_a_match_the_fresh_team_files_lack_is_paid_by_game_id_once(tmp_tactical_root):
    seed_store(tmp_tactical_root)
    games, shots, fixtures = late_setup()
    api = LateApi([G1] + games, shots, hidden={"103"})
    rep = si.sync(SEASON, client_for(api), fixtures, now=NOW)
    assert rep.action == "synced" and rep.credits_spent == 2 + 40 + 10 and game_calls(api) == [{"game_id": "103"}]
    again = LateApi([G1] + games, shots, hidden={"103"})
    assert si.sync(SEASON, client_for(again), fixtures, now=NOW + DAY).action == "nothing_due"
    assert again.calls == []


def test_the_late_match_by_game_id_obeys_the_ceiling(tmp_tactical_root):
    seed_store(tmp_tactical_root)
    games, shots, fixtures = late_setup()
    before = si.read_working_store(SEASON)[0].copy()
    with pytest.raises(si.SyncRefused, match="by game id"):
        si.sync(SEASON, client_for(LateApi([G1] + games, shots, hidden={"103"})), fixtures, now=NOW,
                max_credits=50)
    pd.testing.assert_frame_equal(si.read_working_store(SEASON)[0], before)
    # the paid team files are kept: a run with room pays only the missing match
    ok = LateApi([G1] + games, shots, hidden={"103"})
    rep = si.sync(SEASON, client_for(ok), fixtures, now=NOW + DAY)
    assert rep.credits_spent == 10 and team_calls(ok) == [] and game_calls(ok) == [{"game_id": "103"}]


def test_the_late_match_by_game_id_obeys_the_credits_the_source_reports(tmp_tactical_root):
    seed_store(tmp_tactical_root)
    games, shots, fixtures = late_setup()
    api = LateApi([G1] + games, shots, hidden={"103"}, credits=48)  # 6 left after the list and four clubs
    with pytest.raises(si.SyncRefused, match="by game id"):
        si.sync(SEASON, client_for(api), fixtures, now=NOW, max_credits=100)
    assert game_calls(api) == [] and len(team_calls(api)) == 4


def test_a_side_with_no_shots_ends_as_a_confirmed_zero(tmp_tactical_root):
    seed_store(tmp_tactical_root)
    games, shots, fixtures = late_setup()
    shots["103"] = [s for s in shots["103"] if s["team"] == games[3]["home"]["abbrev"]]  # that away side has none
    api = make_api(games, shots)
    rep = si.sync(SEASON, client_for(api), fixtures, now=NOW)
    assert rep.action == "synced" and game_calls(api) == [{"game_id": "103"}]
    df = si.read_working_store(SEASON)[0]
    assert set(df[df["match_id"] == 103]["is_home_shot"]) == {True}


# ---------------------------------------------------------------- ceilings


def test_the_default_ceiling_refuses_202_before_any_call_and_names_both_routes(tmp_tactical_root):
    seed_store(tmp_tactical_root)
    games, shots, fixtures = forty()
    api = make_api(games, shots)
    with pytest.raises(si.SyncRefused) as exc:
        si.sync(SEASON, client_for(api), fixtures, now=NOW)
    assert api.calls == []
    assert all(w in str(exc.value) for w in ("route team", "202", "route match", "402", "130"))


def test_too_few_reported_credits_refuse_before_the_first_team_call(tmp_tactical_root):
    seed_store(tmp_tactical_root)
    games, shots, fixtures = forty()
    api = make_api(games, shots, credits=100)
    with pytest.raises(si.SyncRefused, match="remaining"):
        si.sync(SEASON, client_for(api), fixtures, now=NOW, max_credits=202)
    assert [t for t, _ in api.calls] == ["list_games"]


# ---------------------------------------------------------------- the dry run


class Boom:
    def __call__(self, *a, **k):
        raise AssertionError("a dry run must not call the shot source")


def test_the_dry_run_counts_per_gameweek_asks_nothing_and_writes_nothing(
        tmp_tactical_root, monkeypatch, capsys):
    seed_store(tmp_tactical_root)
    games, shots, fixtures = forty()
    monkeypatch.setattr(strikerapi_client.StrikerApiClient, "call", Boom())
    monkeypatch.setattr(si, "fetch_fpl_fixtures", lambda *a, **k: fixtures)
    monkeypatch.setattr(cli, "_dry_run_now", lambda: NOW)
    bucket = FakeR2()
    monkeypatch.setattr(cli, "_raw_cache", lambda season, require_r2, readonly=False: RawCache(
        season, bucket, "b", "base/", readonly))
    before_files, before_objects = raw_files(tmp_tactical_root), dict(bucket.objects)
    assert cli.main(["strikerapi-sync", "--season", SEASON, "--dry-run"]) == 0
    out = json.loads(capsys.readouterr().out)
    assert out["dry_run"] is True and out["due"] == 40 and out["route"] == "team"
    assert out["due_per_gameweek"] == {"12": 10, "13": 10, "14": 10, "15": 10}
    assert out["credits_estimated"] == 202 and out["kept"] == 0 and len(out["clubs_to_buy"]) == 20
    assert raw_files(tmp_tactical_root) == before_files and bucket.objects == before_objects


def test_the_dry_run_reads_r2_without_leaving_a_local_copy(tmp_tactical_root):
    seed_store(tmp_tactical_root)
    games, shots, fixtures = league(round_robin(FOUR))
    si.sync(SEASON, client_for(make_api(games, shots)), fixtures, now=NOW)
    bucket = FakeR2({f"base/{k}": v for k, v in raw_files(RawCache(SEASON).dir).items() if k != "_writable.json"})
    for p in RawCache(SEASON).dir.glob("*"):
        p.unlink()
    # a later match on the same clubs: 4 clubs' files exist on R2 only
    late = fixture("Brighton", "Aston Villa", 1, 0, kickoff=NOW + DAY, gw=14)
    dry = si.sync_dry_run(SEASON, fixtures + [late], RawCache(SEASON, bucket, "b", "base/", True),
                          now=late.due_at + timedelta(hours=1))
    assert dry.due == 1 and dry.kept == 0 and not list(RawCache(SEASON).dir.glob("*"))


def test_the_dry_run_lists_gameweeks_in_number_order(tmp_tactical_root):
    seed_store(tmp_tactical_root)
    _, _, fixtures = league([(CODES[i], CODES[(i + 1) % 20]) for i in range(12)], gw=9)
    dry = si.sync_dry_run(SEASON, fixtures, RawCache(SEASON, readonly=True), now=NOW)
    assert list(dry.due_per_gameweek) == ["9", "10"]
