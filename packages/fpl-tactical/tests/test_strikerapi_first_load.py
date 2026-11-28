"""The first load against the shapes the real services send: FPL's fixture flags, per-team raw bodies, list_games
pages and a pyarrow-typed backup parquet. All names are real club codes; every figure is invented. No network."""
from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone

import pandas as pd
import pyarrow as pa
import pytest

from fpl_tactical import cli, strikerapi_ingest as si
from fpl_tactical.strikerapi_raw import RawCache

from .test_strikerapi_ingest import SEASON, FakeApi, client_for, game, shot
from .test_strikerapi_raw import BASE, FakeBucket

START = datetime(2026, 8, 22, 14, 0, tzinfo=timezone.utc)
NOW = START + timedelta(days=60)
CODES = ["ARS", "MNC", "LIV", "EVE", "CHE", "FUL"]
FPL_SHORT = {"MNC": "MCI"}
#: A double round robin: 30 matches, every ordered pair once.
PAIRS = [(h, a) for h in CODES for a in CODES if h != a]
YS = (0.1, 0.3, 0.5, 0.7, 0.9)


def league():
    """(games as list_games sends them, shots by game id). Each side: 5 shots, the first a goal."""
    games, shots = [], {}
    for n, (home, away) in enumerate(PAIRS, start=1):
        kickoff = START + timedelta(days=n)
        games.append(game(n, home, away, kickoff=kickoff))
        # Player names end in letters: the flank canary drops digits from names.
        shots[str(n)] = [
            shot(n, code, player=f"{code} Player {'ABCDE'[k]}", minute=3 + 2 * k + (side * 20), x=0.14, y=YS[k],
                 outcome="goal" if k == 0 else "saved")
            for side, code in enumerate((home, away)) for k in range(5)
        ]
        for row in shots[str(n)]:
            row["date"] = kickoff.strftime("%Y-%m-%d")
    return games, shots


def fpl_json():
    """bootstrap-static and fixtures as FPL serves them once a result is final: BOTH finished flags true."""
    ids = {code: i for i, code in enumerate(CODES, start=1)}
    boot = {"teams": [{"id": ids[c], "short_name": FPL_SHORT.get(c, c)} for c in CODES]}
    fixtures = [{
        "id": n, "event": 1 + n // 3, "team_h": ids[h], "team_a": ids[a],
        "kickoff_time": (START + timedelta(days=n)).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "finished": True, "finished_provisional": True, "team_h_score": 1, "team_a_score": 1, "stats": [],
    } for n, (h, a) in enumerate(PAIRS, start=1)]
    return boot, fixtures


def real_fixtures():
    boot, fixtures = fpl_json()
    return si.fetch_fpl_fixtures(lambda url: boot if url.endswith("bootstrap-static/") else fixtures)


def backup_parquet(tmp_path):
    """The other source's rows, written and read back with the pyarrow types the real file has."""
    games, shots = league()
    df = si.normalize_shots([s for rows in shots.values() for s in rows], si.schedule_from_games(games), SEASON)
    df = df.assign(situation="Open Play", match_id=df["match_id"] + 9000)
    df = df.astype({"is_home_shot": pd.ArrowDtype(pa.bool_()), "situation": pd.ArrowDtype(pa.string()),
                    "shooting_team": pd.ArrowDtype(pa.string()), "conceding_team": pd.ArrowDtype(pa.string())})
    path = tmp_path / "understat_shots.parquet"
    df.to_parquet(path, index=False)
    back = pd.read_parquet(path)
    assert str(back["is_home_shot"].dtype) == "bool[pyarrow]"
    return path


def envelope(tool, request, data, at=NOW):
    return json.dumps({"fetched_at": at.isoformat(), "tool": tool, "request": request,
                       "body": json.dumps({"data": data})}).encode()


def r2_after_the_failed_run(games_page: bool = False) -> FakeBucket:
    """The 20-team shape of the real run, here 6: each team file holds that team's shots only."""
    _, shots = league()
    bucket = FakeBucket()
    for code in CODES:
        mine = [s for rows in shots.values() for s in rows if s["team"] == code]
        bucket.objects[f"{BASE}team_{code}.json"] = envelope(
            "get_shot_map", {"team": code, "season": 2026}, {"shots": mine})
    if games_page:
        bucket.objects[f"{BASE}list_games_0.json"] = envelope(
            "list_games", {"season": 2026, "status": "final", "limit": 200},
            {"games": league()[0], "count": 30, "next_offset": None})
    return bucket


@pytest.fixture(autouse=True)
def _six_club_league(monkeypatch):
    monkeypatch.setattr(si, "API_CODE_TO_STORE", {c: si.API_CODE_TO_STORE[c] for c in CODES})
    monkeypatch.setattr(si, "CANARY_MIN_MATCHES", 20)
    monkeypatch.setattr(si, "CANARY_MIN_MATCHED_SHOTS", 200)


# ---------------------------------------------------------------------------------------------- the root cause


def test_a_final_result_is_finished_though_fpl_keeps_the_provisional_flag():
    fixtures = real_fixtures()
    assert len(fixtures) == 30 and all(f.finished for f in fixtures)


@pytest.mark.parametrize("finished,provisional", [(False, True), (False, False)])
def test_a_result_that_is_not_final_yet_is_not_finished(finished, provisional):
    boot, rows = fpl_json()
    rows[0].update(finished=finished, finished_provisional=provisional)
    out = si.fetch_fpl_fixtures(lambda url: boot if url.endswith("bootstrap-static/") else rows)
    assert not out[0].finished


def test_the_rerun_buys_only_the_game_list_keeps_it_and_passes_the_canary(tmp_tactical_root, tmp_path):
    games, shots = league()
    bucket = r2_after_the_failed_run()
    api = FakeApi(games, shots)
    backup = pd.read_parquet(backup_parquet(tmp_path))
    report = si.load_by_team(SEASON, client_for(api), real_fixtures(), backup, now=NOW,
                             cache=RawCache(SEASON, bucket, "b", BASE))
    assert [t for t, _ in api.calls] == ["list_games"] and api.spent == 2
    overlap = report.canaries["backup_overlap"]
    assert overlap["status"] == "ok" and overlap["overlap_matches"] == 30 and overlap["matched_shots"] == 300
    assert f"{BASE}list_games_0.json" in bucket.objects


def test_a_second_run_pays_nothing(tmp_tactical_root, tmp_path):
    games, shots = league()
    bucket = r2_after_the_failed_run(games_page=True)
    api = FakeApi(games, shots)
    si.load_by_team(SEASON, client_for(api), real_fixtures(), pd.read_parquet(backup_parquet(tmp_path)),
                    now=NOW, cache=RawCache(SEASON, bucket, "b", BASE))
    assert api.calls == []


def test_a_game_list_that_cannot_be_parsed_is_still_kept(tmp_tactical_root, tmp_path):
    bucket = r2_after_the_failed_run()
    client = client_for(lambda url, headers, body: (200, {}, '{"data": {"unexpected": 1}}'))
    with pytest.raises(Exception, match="games list"):
        si.load_by_team(SEASON, client, real_fixtures(), pd.read_parquet(backup_parquet(tmp_path)), now=NOW,
                        cache=RawCache(SEASON, bucket, "b", BASE))
    assert f"{BASE}list_games_0.json" in bucket.objects


# ------------------------------------------------------------------------------- empty and partial fail loudly


def test_a_first_load_with_nothing_due_refuses_before_spending(tmp_tactical_root, tmp_path):
    games, shots = league()
    api = FakeApi(games, shots)
    nothing = [si.FplFixture(**{**f.__dict__, "finished": False}) for f in real_fixtures()]
    with pytest.raises(si.SyncRefused, match="no FPL match is finished and due"):
        si.load_by_team(SEASON, client_for(api), nothing, pd.read_parquet(backup_parquet(tmp_path)), now=NOW)
    assert api.calls == []


def test_an_empty_frame_never_passes_validation():
    empty = pd.DataFrame(columns=si.SHOT_COLUMNS).astype({"is_home_shot": bool, "x": float, "y": float})
    assert any("no FPL match is finished and due" in p for p in si.validate_store(empty, [], NOW))
    problems = si.validate_store(empty, real_fixtures(), NOW)
    assert problems[0] == "the load holds no shots"
    assert problems[1] == "incomplete load: 30 of 30 due matches are missing"


def test_a_partial_load_says_how_much_is_missing():
    games, shots = league()
    df = si.normalize_shots(shots["1"] + shots["2"], si.schedule_from_games(games), SEASON)
    assert si.validate_store(df, real_fixtures(), NOW)[0] == "incomplete load: 28 of 30 due matches are missing"


# ----------------------------------------------------------------------------------------------------- dry run


def files(tmp_path):
    boot, fixtures = fpl_json()
    (tmp_path / "bootstrap-static.json").write_text(json.dumps(boot), encoding="utf-8")
    (tmp_path / "fixtures.json").write_text(json.dumps(fixtures), encoding="utf-8")
    return ["strikerapi-load", "--season", SEASON, "--dry-run", "--fpl-dir", str(tmp_path),
            "--backup-parquet", str(backup_parquet(tmp_path))]


@pytest.fixture
def no_network(monkeypatch):
    """Every way out is closed: the source, FPL."""
    from fpl_tactical import strikerapi_client

    def boom(*a, **k):
        raise AssertionError("a dry run must not reach the network")

    monkeypatch.setattr(strikerapi_client.StrikerApiClient, "call", boom)
    monkeypatch.setattr(si, "_fpl_get", boom)
    monkeypatch.setattr(si.urllib.request, "urlopen", boom)
    monkeypatch.setattr(cli, "_dry_run_now", lambda: NOW)


def use_bucket(monkeypatch, bucket):
    monkeypatch.setattr(cli, "_raw_cache",
                        lambda season, require_r2, readonly=False: RawCache(season, bucket, "b", BASE, readonly))


def test_dry_run_prints_the_canary_and_validation_and_changes_nothing(
        tmp_tactical_root, tmp_path, monkeypatch, capsys, no_network):
    bucket = r2_after_the_failed_run(games_page=True)
    use_bucket(monkeypatch, bucket)
    before = dict(bucket.objects)
    assert cli.main(files(tmp_path)) == 0
    out = json.loads(capsys.readouterr().out)
    assert out["validation_problems"] == [] and out["canaries"]["backup_overlap"]["status"] == "ok"
    assert out["schedule"] == "kept list_games" and out["due_matches"] == 30 and out["shots"] == 300
    assert bucket.objects == before and si.read_working_store(SEASON) == (None, None)


def test_dry_run_refuses_and_names_what_is_missing(tmp_tactical_root, tmp_path, monkeypatch, capsys, no_network):
    bucket = r2_after_the_failed_run()
    del bucket.objects[f"{BASE}team_CHE.json"]
    use_bucket(monkeypatch, bucket)
    assert cli.main(files(tmp_path)) == 3
    err = capsys.readouterr().err
    assert "team_CHE" in err and "list_games" in err


def test_dry_run_can_derive_the_schedule_while_no_game_list_is_kept(
        tmp_tactical_root, tmp_path, monkeypatch, capsys, no_network):
    use_bucket(monkeypatch, r2_after_the_failed_run())
    assert cli.main(files(tmp_path) + ["--derive-schedule"]) == 0
    out = json.loads(capsys.readouterr().out)
    assert out["schedule"].startswith("DERIVED") and out["canaries"]["backup_overlap"]["overlap_matches"] == 30


def test_dry_run_exits_1_when_a_check_fails(tmp_tactical_root, tmp_path, monkeypatch, capsys, no_network):
    use_bucket(monkeypatch, r2_after_the_failed_run(games_page=True))
    args = files(tmp_path)
    rows = json.loads((tmp_path / "fixtures.json").read_text(encoding="utf-8"))
    rows[0]["team_h_score"] = 4
    (tmp_path / "fixtures.json").write_text(json.dumps(rows), encoding="utf-8")
    assert cli.main(args) == 1
    assert "goals differ" in json.loads(capsys.readouterr().out)["validation_problems"][0]


def test_dry_run_needs_the_fpl_files(tmp_tactical_root, tmp_path, capsys, no_network):
    args = ["strikerapi-load", "--season", SEASON, "--dry-run", "--backup-parquet", str(backup_parquet(tmp_path))]
    assert cli.main(args) == 3
    assert "--fpl-dir" in capsys.readouterr().err


def test_a_paid_load_still_needs_the_explicit_flag(tmp_tactical_root, tmp_path, capsys, no_network):
    args = ["strikerapi-load", "--season", SEASON, "--backup-parquet", str(backup_parquet(tmp_path))]
    assert cli.main(args) == 3
    assert "--yes-spend-credits" in capsys.readouterr().err


def test_a_read_only_cache_never_uploads(tmp_tactical_root):
    bucket = r2_after_the_failed_run()
    reader = RawCache(SEASON, bucket, "b", BASE, True)
    assert reader.get("team_ARS") is not None
    bucket.upload_fails = True
    assert reader.get("team_ARS") is not None   # the local copy is not pushed back
    with pytest.raises(Exception, match="read-only"):
        reader.put("get_shot_map", {"team": "ARS"}, "{}", NOW)
