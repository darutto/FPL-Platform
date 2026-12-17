"""The /fixtures bundle is FPL's own difficulty (FDR) on both axes, and says so.

Policy (Leo, 2026-12-16): every band on the calendar is FPL's FDR, attack and
defence, for every team and gameweek. These tests pin that the claim is
MEASURED from the output (`fdr_mismatches`), that a bundle with any other band
cannot ship (exit 1), and the generation block the card stamps itself from.
"""
from __future__ import annotations

import importlib.util
import json
import os

import pandas as pd
import pytest

_SCRIPT = os.path.join(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
    "scripts",
    "export_real_season_fixture_outlook.py",
)


def _load_module():
    spec = importlib.util.spec_from_file_location("export_fixture_outlook", _SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


exporter = _load_module()


#: The bundle ships one full-season bucket per axis; these fixtures mirror that.
_HORIZON = 38
_SERIES = [{"gameweek": gw} for gw in range(1, _HORIZON + 1)]


def _bucket(bands: dict[str, float]) -> dict:
    return {
        "horizon": _HORIZON,
        "teams": [
            {"team_short": s, "avg_band": b, "series": _SERIES}
            for s, b in bands.items()
        ],
    }


def _out(attack: dict[str, float], defence: dict[str, float]) -> dict:
    return {
        "attack": {str(_HORIZON): _bucket(attack)},
        "defence": {str(_HORIZON): _bucket(defence)},
    }


class TestSeasonPaths:
    def test_season_label_shortens_the_key(self):
        assert exporter.season_label("2025-2026") == "2025-26"
        assert exporter.season_label("2026-2027") == "2026-27"

    def test_output_filename_derives_from_the_season(self):
        assert exporter.out_path_for("2026-2027").endswith("fixture-outlook-2026-27.json")
        assert exporter.out_path_for("2025-2026").endswith("fixture-outlook-2025-26.json")

    def test_the_export_targets_the_live_season_file(self):
        assert exporter._OUT_PATH_NEW == exporter.out_path_for("2026-2027")


class TestGameweeksPlayed:
    def test_counts_only_finished_fully_scored_gameweeks(self):
        fixtures = pd.DataFrame(
            [
                {"event_id": 1, "team_h_score": 2, "team_a_score": 1, "finished": True},
                {"event_id": 2, "team_h_score": 0, "team_a_score": 0, "finished": True},
                # live, half-played: a checkpoint must not depend on when we looked
                {"event_id": 3, "team_h_score": 1, "team_a_score": 0, "finished": False},
                {"event_id": 4, "team_h_score": None, "team_a_score": None, "finished": False},
            ]
        )
        assert exporter.gameweeks_played(fixtures) == 2

    def test_distinct_gameweeks_not_fixtures(self):
        fixtures = pd.DataFrame(
            [{"event_id": 1, "team_h_score": 1, "team_a_score": 0, "finished": True}] * 10
        )
        assert exporter.gameweeks_played(fixtures) == 1

    def test_a_schedule_with_no_results_reports_zero_not_a_crash(self):
        fixtures = pd.DataFrame(
            [
                {"event_id": 1, "team_h_score": None, "team_a_score": None, "finished": False},
                {"event_id": 2, "team_h_score": None, "team_a_score": None, "finished": False},
            ]
        )
        assert exporter.gameweeks_played(fixtures) == 0

    def test_missing_score_columns_report_zero_rather_than_guessing(self):
        assert exporter.gameweeks_played(pd.DataFrame([{"event_id": 1}])) == 0


def _frames():
    teams = pd.DataFrame([
        {"team_id": 1, "short_name": "ARS", "name": "Arsenal"},
        {"team_id": 2, "short_name": "MCI", "name": "Man City"},
    ])
    fixtures = pd.DataFrame([
        {"event_id": 1, "team_h": 1, "team_a": 2, "team_h_difficulty": 4, "team_a_difficulty": 2,
         "team_h_score": 1, "team_a_score": 0, "finished": True},
    ])
    return teams, fixtures


def _cell_out(ars_band: int, mci_band: int, defence_ars_band: int | None = None) -> dict:
    def bucket(a, m):
        return {"horizon": 1, "teams": [
            {"team_short": "ARS", "series": [{"gameweek": 1, "fixtures": [
                {"opponent_short": "MCI", "is_home": True, "band": a}]}]},
            {"team_short": "MCI", "series": [{"gameweek": 1, "fixtures": [
                {"opponent_short": "ARS", "is_home": False, "band": m}]}]},
        ]}
    return {"attack": {"1": bucket(ars_band, mci_band)},
            "defence": {"1": bucket(defence_ars_band or ars_band, mci_band)}}


class TestFdrMismatches:
    def test_a_bundle_equal_to_fdr_on_both_axes_has_none(self):
        teams, fixtures = _frames()
        assert exporter.fdr_mismatches(_cell_out(4, 2), teams, fixtures) == 0

    def test_one_wrong_attack_band_is_counted(self):
        teams, fixtures = _frames()
        assert exporter.fdr_mismatches(_cell_out(3, 2), teams, fixtures) == 2  # attack + defence copy

    def test_a_defence_band_that_is_not_fdr_is_counted(self):
        # The old form blend: attack = FDR but defence moved. Must be caught.
        teams, fixtures = _frames()
        assert exporter.fdr_mismatches(_cell_out(4, 2, defence_ars_band=5), teams, fixtures) == 1

    def test_both_sides_of_the_match_are_checked(self):
        teams, fixtures = _frames()
        assert exporter.fdr_mismatches(_cell_out(4, 5), teams, fixtures) == 2

    def test_the_flag_is_measured_not_claimed(self):
        out = _out({"ARS": 2.4}, {"ARS": 2.4})
        meta = exporter.build_generation_meta(
            out, season="2026-2027", source="fpl_fdr", played=3, mismatches=2
        )
        assert meta["bands_equal_fdr"] is False and meta["fdr_mismatches"] == 2
        meta = exporter.build_generation_meta(
            out, season="2026-2027", source="fpl_fdr", played=3, mismatches=0
        )
        assert meta["bands_equal_fdr"] is True
        assert "axes_separated" not in meta and "axis_separation_by_horizon" not in meta
        assert meta["season_label"] == "2026-27" and meta["gameweeks_played"] == 3

    def test_generated_at_is_an_instant_not_a_placeholder(self):
        meta = exporter.build_generation_meta(
            _out({"ARS": 2.4}, {"ARS": 2.4}), season="2026-2027", source="fpl_fdr",
            played=0, mismatches=0,
        )
        assert meta["generated_at"].endswith("Z") and len(meta["generated_at"]) == 20


def test_the_engine_bands_both_axes_from_fdr_alone():
    """End to end through the real engine: build_fdr_bootstraps -> bands."""
    teams, fixtures = _frames()
    boots = exporter.build_fdr_bootstraps(teams, fixtures)
    out = {}
    for axis in exporter.AXES:
        out[axis] = {"1": exporter.fixture_outlook.get_all_team_outlooks(
            boots[0], axis=axis, horizon=1, _max_horizon=1)}
    assert exporter.fdr_mismatches(out, teams, fixtures) == 0


def _parse(argv, monkeypatch):
    monkeypatch.setattr("sys.argv", ["export_real_season_fixture_outlook.py", *argv])
    return exporter.parse_args()


def test_only_the_live_season_is_accepted(monkeypatch):
    # The live API serves the current season only; another key would stamp one
    # season's name onto another season's data.
    with pytest.raises(SystemExit):
        _parse(["--season", "2025-2026"], monkeypatch)
    assert _parse(["--season", "2026-2027"], monkeypatch).season == "2026-2027"
    assert not hasattr(_parse([], monkeypatch), "require_separated_axes")


def _stub_export(monkeypatch, tmp_path, *, bad_band=False, argv=(), horizon=_HORIZON):
    """Drive main() with the live read and the engine stubbed, so the exit path
    is the subject. Metadata assembly, the FDR measurement and the exit
    decision are the real code."""
    teams = pd.DataFrame([{"team_id": 1, "short_name": "ARS", "name": "Arsenal"},
                          {"team_id": 2, "short_name": "MCI", "name": "Man City"}])
    fixtures_df = pd.DataFrame(
        [{"event_id": 1, "team_h": 1, "team_a": 2, "team_h_difficulty": 3, "team_a_difficulty": 3,
          "team_h_score": 1, "team_a_score": 0, "finished": True}]
    )
    monkeypatch.setattr(exporter, "_load_live_frames", lambda: (teams, fixtures_df))
    monkeypatch.setattr(exporter, "full_season_horizon", lambda f: horizon)

    def outlooks(boot, axis, horizon, _max_horizon=None):
        series = [{"gameweek": gw, "fixtures": []} for gw in range(1, horizon + 1)]
        series[0]["fixtures"] = [{"opponent_short": "MCI", "is_home": True,
                                  "band": 5 if (bad_band and axis == "defence") else 3}]
        return {"horizon": horizon, "teams": [{"team_short": "ARS", "avg_band": 3.0, "series": series}]}

    monkeypatch.setattr(exporter.fixture_outlook, "get_all_team_outlooks", outlooks)
    out_path = tmp_path / "bundle.json"
    monkeypatch.setattr(
        "sys.argv", ["export_real_season_fixture_outlook.py", "--out", str(out_path), *argv]
    )
    return out_path


def test_a_bundle_with_a_band_that_is_not_fdr_exits_nonzero(monkeypatch, tmp_path):
    """The output-side gate, always on. Written anyway: you cannot diagnose a
    bundle you cannot open."""
    out_path = _stub_export(monkeypatch, tmp_path, bad_band=True)
    with pytest.raises(SystemExit) as excinfo:
        exporter.main()
    assert excinfo.value.code == 1
    assert json.loads(out_path.read_text(encoding="utf-8"))["generation"]["bands_equal_fdr"] is False


def test_a_bundle_equal_to_fdr_builds(monkeypatch, tmp_path):
    out_path = _stub_export(monkeypatch, tmp_path)
    exporter.main()  # must not raise
    gen = json.loads(out_path.read_text(encoding="utf-8"))["generation"]
    assert gen["bands_equal_fdr"] is True and gen["source"] == "fpl_fdr"

# ---------------------------------------------------------------------------
# Coverage: the bundle must span the season, not a window measured from the
# day it was built.
# ---------------------------------------------------------------------------


class TestFullSeasonHorizon:
    def test_derived_from_the_schedule_not_pinned(self):
        """A 38-gameweek season and a shortened one both work with no edit."""
        for n in (38, 26, 12):
            df = pd.DataFrame({"event_id": list(range(1, n + 1)) * 10})
            assert exporter.full_season_horizon(df) == n

    def test_counts_distinct_gameweeks_not_fixtures(self):
        # 380 fixtures across 38 gameweeks is 38, not 380. Getting this wrong
        # would ask the engine for a horizon ten times the season.
        df = pd.DataFrame({"event_id": [gw for gw in range(1, 39) for _ in range(10)]})
        assert len(df) == 380
        assert exporter.full_season_horizon(df) == 38


class TestCoverageMetadata:
    def test_coverage_is_read_off_the_series_not_the_requested_horizon(self):
        """The number asked for and the number shipped are different questions.

        The engine drops blank gameweeks and stops early on a partial schedule,
        so a bundle can request 38 and carry 15. Copying the request into the
        metadata would produce a file that CLAIMS whole-season coverage while
        the screen still runs out of columns -- the exact failure this guards.
        """
        out = _out({"ARS": 2.0}, {"ARS": 3.0})
        short = [{"gameweek": gw} for gw in (1, 2, 3)]
        for axis in ("attack", "defence"):
            for team in out[axis][str(_HORIZON)]["teams"]:
                team["series"] = short

        meta = exporter.build_generation_meta(
            out, season="2026-2027", source="fpl_fdr", played=3, mismatches=0
        )
        assert meta["source_horizon"] == _HORIZON      # what was asked for
        assert meta["covers_gameweeks"] == [1, 3]      # what actually shipped
        assert meta["gameweek_columns"] == 3

    def test_a_single_bucket_is_required(self):
        """The old three-bucket shape must be a loud error, not a silent pick."""
        out = _out({"ARS": 2.0}, {"ARS": 3.0})
        out["attack"]["10"] = out["attack"][str(_HORIZON)]
        with pytest.raises(AssertionError, match="exactly one exported bucket"):
            exporter.build_generation_meta(
                out, season="2026-2027", source="fpl_fdr", played=3, mismatches=0
            )


class TestEngineHorizonOptIn:
    """The rail that bounds live chat input must stay where it is."""

    def test_the_shared_rail_still_caps_callers_that_do_not_opt_in(self):
        from fpl_grounded_assistant import fixture_outlook as fo

        boot = _linear_bootstrap(gameweeks=30)
        result = fo.get_all_team_outlooks(boot, axis="attack", horizon=30)
        # No _max_horizon: chat callers stay bounded by _MAX_HORIZON (15).
        assert result["horizon"] == fo._MAX_HORIZON
        assert len(result["teams"][0]["series"]) <= fo._MAX_HORIZON

    def test_the_export_can_opt_past_it_explicitly(self):
        from fpl_grounded_assistant import fixture_outlook as fo

        boot = _linear_bootstrap(gameweeks=30)
        result = fo.get_all_team_outlooks(
            boot, axis="attack", horizon=30, _max_horizon=30
        )
        assert result["horizon"] == 30
        assert len(result["teams"][0]["series"]) == 30


def _linear_bootstrap(*, gameweeks: int) -> dict:
    """Two teams playing each other every gameweek — enough for a horizon walk."""
    teams = [
        {"id": 1, "short_name": "AAA", "name": "Team A"},
        {"id": 2, "short_name": "BBB", "name": "Team B"},
    ]
    team_fixtures = {
        1: [
            {"gameweek": gw, "opponent_team": 2, "is_home": gw % 2 == 0, "difficulty": 3}
            for gw in range(1, gameweeks + 1)
        ],
        2: [
            {"gameweek": gw, "opponent_team": 1, "is_home": gw % 2 == 1, "difficulty": 3}
            for gw in range(1, gameweeks + 1)
        ],
    }
    return {"teams": teams, "team_fixtures": team_fixtures, "events": []}

def test_a_bundle_too_short_for_the_largest_selector_is_refused(monkeypatch, tmp_path):
    """The floor against a truncated schedule.

    Caught by mutation testing: removing this check left every other test
    green, which is precisely the profile of the bug it exists to stop -- a
    structurally perfect file that runs out of columns on screen.
    """
    out_path = _stub_export(
        monkeypatch, tmp_path, horizon=exporter.MIN_EXPORTED_GAMEWEEKS - 1,
    )
    with pytest.raises(SystemExit) as excinfo:
        exporter.main()
    assert excinfo.value.code == 1
    # Written anyway, on purpose: you cannot diagnose a bundle you cannot open.
    assert out_path.exists()


def test_a_bundle_that_clears_the_floor_builds(monkeypatch, tmp_path):
    out_path = _stub_export(
        monkeypatch, tmp_path, horizon=exporter.MIN_EXPORTED_GAMEWEEKS,
    )
    exporter.main()  # must not raise
    meta = json.loads(out_path.read_text(encoding="utf-8"))["generation"]
    assert meta["gameweek_columns"] == exporter.MIN_EXPORTED_GAMEWEEKS
