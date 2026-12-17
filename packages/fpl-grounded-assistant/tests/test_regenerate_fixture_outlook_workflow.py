"""
Regression guard: the weekly /fixtures regeneration must DELIVER its bundle.

Until 2026-10-28 regenerate-fixture-outlook.yml ended at upload-artifact. Every
run succeeded, the regenerated bundle expired as an artifact, and prod kept
serving the 2026-09-10 file (gameweeks_played=3) while the league was at GW8.
These assertions pin the delivery path so it cannot silently be dropped again.
"""
from __future__ import annotations

import os
import re

_REPO = os.path.abspath(os.path.join(os.path.dirname(__file__), *[".."] * 3))
_WORKFLOW = os.path.join(_REPO, ".github", "workflows", "regenerate-fixture-outlook.yml")


def _text() -> str:
    with open(_WORKFLOW, encoding="utf-8") as fh:
        return fh.read()


def test_workflow_can_write_contents_and_open_prs():
    text = _text()
    assert re.search(r"^permissions:\n(?:  .*\n)*?  contents: write", text, re.M)
    assert re.search(r"^permissions:\n(?:  .*\n)*?  pull-requests: write", text, re.M)


def test_bundle_is_pushed_to_a_bot_branch_and_pr_opened():
    text = _text()
    assert "BUNDLE_BRANCH: bot/fixture-outlook" in text
    assert 'git push --force origin "${BUNDLE_BRANCH}"' in text
    assert "gh pr create" in text


def test_delivery_is_gated_on_a_real_diff():
    text = _text()
    assert "steps.bundle.outputs.changed == 'true'" in text
    assert "git diff --quiet -- 'packages/fpl-ui/lib/data/fixture-outlook-*.json'" in text


def test_never_pushes_to_main_never_stages_everything():
    text = _text()
    assert "HEAD:main" not in text
    assert not re.search(r"git add (-A|--all|\.)(\s|$)", text)


def test_auto_merge_is_enabled_only_behind_the_diff_guard():
    # Leo approved auto-merge for the bundle PR on 2026-12-15 (it replaced a
    # "never auto-merges" rule). The policy now: one enabling call, gated on the
    # diff guard, never --admin.
    text = _text()
    merges = re.findall(r"gh pr merge[^\n]*", text)
    enabling = [m for m in merges if "--disable-auto" not in m]
    assert len(enabling) == 1 and "--auto --squash" in enabling[0]
    assert "--admin" not in text
    guard_at = text.index("id: guard")
    step_at = text.index("name: Enable auto-merge")
    assert guard_at < step_at
    step = text[step_at:text.index("- name:", step_at + 1)]
    assert "steps.guard.outputs.ok == 'true'" in step
    # A failed guard switches auto-merge off, in case an earlier run enabled it.
    guard_step = text[guard_at:step_at]
    assert 'else' in guard_step and "--disable-auto" in guard_step


def test_only_the_bundle_files_are_staged():
    text = _text()
    assert "git add -- packages/fpl-ui/lib/data/fixture-outlook-*.json" in text


def test_the_bundle_is_built_from_fpl_alone_no_store_no_r2_no_preflight():
    """G2: every band is FPL's FDR, so the build needs nothing the owned store
    provides. A step that syncs R2 or checks store freshness would reintroduce a
    prerequisite the board no longer has."""
    text = _text()
    for forbidden in ("owned_store_sync", "OWNED_STORE_R2", "FPL_HISTORICAL_ROOT",
                      "preflight_fixture_outlook", "--require-separated-axes"):
        assert forbidden not in text, forbidden
    assert "export_real_season_fixture_outlook.py" in text


def test_the_export_gate_is_the_fdr_policy_not_axis_separation():
    script = os.path.join(os.path.dirname(__file__), "..", "scripts",
                          "export_real_season_fixture_outlook.py")
    src = open(script, encoding="utf-8").read()
    assert "fdr_mismatches" in src and "bands_equal_fdr" in src
    for forbidden in ("axes_separated", "axis_separation", "compute_rolling_strength",
                      "_defence_overlay_bands", "fpl_historical", "FPL_HISTORICAL_ROOT"):
        assert forbidden not in src, forbidden
