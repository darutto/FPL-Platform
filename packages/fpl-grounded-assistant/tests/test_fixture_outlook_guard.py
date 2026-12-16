"""scripts/fixture_outlook_guard.py: the bundle-PR diff guard and staleness alert (synthetic inputs only)."""
from __future__ import annotations

import importlib.util
from datetime import datetime, timedelta, timezone
from pathlib import Path

_PATH = Path(__file__).resolve().parents[3] / "scripts" / "fixture_outlook_guard.py"
_spec = importlib.util.spec_from_file_location("fixture_outlook_guard", _PATH)
guard = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(guard)

NOW = datetime(2026, 12, 16, 12, 0, tzinfo=timezone.utc)
BUNDLE = "packages/fpl-ui/lib/data/fixture-outlook-2026-27.json"


def test_bundle_only_diff_is_allowed():
    assert guard.disallowed_files([BUNDLE, "packages/fpl-ui/lib/data/fixture-outlook-2025-26.json"]) == []


def test_any_other_file_blocks_auto_merge():
    assert guard.disallowed_files([BUNDLE, "packages/fpl-ui/lib/types.ts"]) == ["packages/fpl-ui/lib/types.ts"]


def test_nested_or_lookalike_paths_do_not_pass():
    assert guard.disallowed_files(["packages/fpl-ui/lib/data/sub/fixture-outlook-x.json"])
    assert guard.disallowed_files(["packages/other/lib/data/fixture-outlook-x.json"])
    assert guard.disallowed_files(["packages/fpl-ui/lib/data/fixture-outlook-x.json.bak"])


def test_empty_diff_is_not_a_bundle_pr():
    assert guard.disallowed_files([]) == ["(no files)"]


def _find(**kw):
    base = dict(pr_opened_at=None, bundle_played=15, live_finished=15, now=NOW)
    return guard.staleness_findings(**{**base, **kw})


def test_fresh_is_silent():
    assert _find() == []


def test_one_gameweek_behind_is_silent_two_is_not():
    assert _find(live_finished=16) == []
    assert len(_find(live_finished=17)) == 1


def test_pr_open_47h_silent_48h_alerts():
    assert _find(pr_opened_at=(NOW - timedelta(hours=47)).isoformat()) == []
    assert len(_find(pr_opened_at=(NOW - timedelta(hours=48)).isoformat().replace("+00:00", "Z"))) == 1


def test_both_problems_report_both():
    out = _find(pr_opened_at=(NOW - timedelta(days=40)).isoformat(), bundle_played=8, live_finished=15)
    assert len(out) == 2


def test_unreadable_comparison_alerts_instead_of_staying_silent():
    assert len(_find(bundle_played=None)) == 1
    assert len(_find(live_finished=None)) == 1


def test_checker_failure_exits_nonzero_so_the_workflow_cannot_read_it_as_fresh():
    import subprocess, sys
    bad = subprocess.run([sys.executable, str(_PATH), "staleness"], capture_output=True)  # missing --bundle
    assert bad.returncode != 0
    missing = subprocess.run(
        [sys.executable, str(_PATH), "staleness", "--bundle", "no/such/file.json", "--live-finished", "15"],
        capture_output=True, text=True,
    )
    # An unreadable bundle is a finding, never silence.
    assert missing.returncode == 0 and missing.stdout.strip()
