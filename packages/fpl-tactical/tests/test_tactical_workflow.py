"""The workflow's go-live gate: the schedule does nothing until the repository variable is set."""

from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path

import pytest
import yaml

WORKFLOW = Path(__file__).resolve().parents[3] / ".github" / "workflows" / "tactical-store-refresh.yml"
GATE = "github.event_name == 'workflow_dispatch' || vars.TACTICAL_SHOTS_SOURCE == 'strikerapi'"


def load():
    doc = yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))
    return doc, doc.get("on", doc.get(True))  # YAML 1.1 reads the key `on` as True


def runs(job) -> str:
    return " ".join(step.get("run", "") for step in job["steps"])


def test_the_job_that_calls_the_source_or_opens_the_issue_is_gated():
    doc, _ = load()
    assert doc["jobs"]["refresh"]["if"] == GATE


def test_before_go_live_the_schedule_only_leaves_a_notice():
    doc, _ = load()
    waiting = doc["jobs"]["waiting"]
    assert waiting["if"] == f"!({GATE})"
    assert "::notice" in runs(waiting)
    assert not any(w in str(waiting) for w in ("strikerapi-", "open_source_issue", "STRIKERAPI_KEY", "secrets."))


def test_the_first_load_is_a_manual_mode_and_never_the_default():
    doc, on = load()
    mode = on["workflow_dispatch"]["inputs"]["mode"]
    assert mode["default"] == "sync" and mode["options"] == ["sync", "first-load"]
    steps = {s.get("name"): s for s in doc["jobs"]["refresh"]["steps"]}
    first = steps["First load (202 credits, manual)"]
    assert first["if"] == "env.MODE == 'first-load'" and "strikerapi-load" in first["run"]
    assert doc["jobs"]["refresh"]["env"]["MODE"] == "${{ github.event.inputs.mode || 'sync' }}"
    for name in ("Restore the working store from R2", "Sync what is due"):
        assert steps[name]["if"] == "env.MODE == 'sync'"


def test_every_command_that_spends_keeps_its_responses_on_r2():
    doc, _ = load()
    commands = [s["run"] for s in doc["jobs"]["refresh"]["steps"]
                if "cli strikerapi-" in s.get("run", "")]
    assert len(commands) == 2 and all("--require-r2" in c for c in commands)


def test_the_manual_dry_run_option_reaches_the_sync_command_and_defaults_off():
    doc, on = load()
    option = on["workflow_dispatch"]["inputs"]["dry_run"]
    assert option["type"] == "boolean" and option["default"] is False
    sync = {s.get("name"): s for s in doc["jobs"]["refresh"]["steps"]}["Sync what is due"]
    assert doc["jobs"]["refresh"]["env"]["DRY_RUN"] == "${{ github.event.inputs.dry_run || 'false' }}"
    assert '[ "$DRY_RUN" = "true" ]' in sync["run"] and "--dry-run" in sync["run"]
    assert "strikerapi-load" not in sync["run"]


def test_dry_run_with_first_load_stops_before_any_step_that_can_spend():
    doc, _ = load()
    steps = doc["jobs"]["refresh"]["steps"]
    guard = steps[0]
    assert guard["if"] == "env.MODE == 'first-load' && env.DRY_RUN == 'true'"
    assert "exit 1" in guard["run"] and "dry_run" in guard["run"]
    assert not any("STRIKERAPI_KEY" in str(guard) or "cli " in guard["run"] for _ in [0])


# ---------------------------------------------------------------- restart and check after a publish

PUBLISHED = "steps.sync.outputs.synced == 'true' || steps.load.outputs.synced == 'true'"


def step(name):
    doc, _ = load()
    return {s.get("name"): s for s in doc["jobs"]["refresh"]["steps"]}[name]


def test_redeploy_only_follows_a_publish_of_the_current_season():
    doc, _ = load()
    names = [s.get("name") for s in doc["jobs"]["refresh"]["steps"]]
    assert names.index("Publish to R2") < names.index("Redeploy Railway service") < names.index(
        "Verify production serves the new shots") < names.index("Open or refresh the issue")
    assert step("Publish to R2")["if"] == PUBLISHED
    redeploy = step("Redeploy Railway service")
    # no status function in the condition, so GitHub adds success(): a failed publish skips it
    assert redeploy["if"] == f"({PUBLISHED}) && env.IS_CURRENT_SEASON == 'true'"
    assert "railway_redeploy.py" in redeploy["run"]
    assert set(redeploy["env"]) == {"RAILWAY_API_TOKEN", "RAILWAY_SERVICE_ID", "RAILWAY_ENVIRONMENT_ID"}
    assert "IS_CURRENT_SEASON=false" in step("Resolve season")["run"]
    assert "requests" in step("Install dependencies")["run"]


def test_the_served_check_runs_after_a_publish_even_if_the_redeploy_call_failed():
    served = step("Verify production serves the new shots")
    assert served["if"] == "always() && steps.publish.outcome == 'success' && env.IS_CURRENT_SEASON == 'true'"
    assert step("Publish to R2")["id"] == "publish"
    run = served["run"]
    assert "verify_served_shots.py" in run and "RAILWAY_HEALTHZ_URL" in run
    assert "--timeout 900" in run and "--interval 30" in run


def test_exit_4_publishes_then_restarts_and_still_opens_the_issue():
    sync = step("Sync what is due")["run"]
    assert '"$code" -ne 4' in sync and "synced=true" in sync
    assert "code" not in step("Redeploy Railway service")["if"]
    assert step("Open or refresh the issue")["if"] == "failure() || steps.sync.outputs.code == '4'"


@pytest.mark.parametrize("outcomes, expected, absent", [
    (("success", "success", "failure", "0"), "published to R2, but production does not serve them", "missing"),
    (("success", "failure", "failure", "0"), "published to R2, but production does not serve them", "missing"),
    (("success", "failure", "success", "0"), "production serves them, but the redeploy call", "does not serve"),
    (("success", "success", "failure", "4"), "also missing from the source", "refresh failed"),
    (("success", "success", "success", "4"), "finished match is missing", "published to R2"),
    (("skipped", "skipped", "skipped", ""), "daily shot refresh failed", "published"),
])
def test_the_issue_text_says_what_happened(outcomes, expected, absent, tmp_path):
    bash = _bash()
    script = step("Open or refresh the issue")["run"].replace(
        "python packages/fpl-tactical/scripts/open_source_issue.py --detail", "printf %s")
    env = dict(os.environ, **dict(zip(
        ("PUBLISH_OUTCOME", "REDEPLOY_OUTCOME", "SERVED_OUTCOME", "SYNC_CODE"), outcomes)))
    out = subprocess.run([bash, "-e", "-c", script], env=env, capture_output=True, text=True, check=True).stdout
    assert expected in out and absent not in out


def _bash() -> str:
    """Git's bash on Windows: `bash` on PATH there can be the WSL launcher."""
    if os.name == "nt":
        git = shutil.which("git")
        above = Path(git).resolve().parents if git else ()
        found = next((d / "bin" / "bash.exe" for d in list(above)[1:3] if (d / "bin" / "bash.exe").exists()), None)
        if found is None:
            pytest.skip("no Git bash")
        return str(found)
    return "bash"
