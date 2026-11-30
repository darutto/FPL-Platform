"""Coverage gate (composable answers, PR 3): how many classified questions execute to a non-refusal card.

Free: no model, no network. Runs the hand-written gold specs (``tests/fixtures/coverage_gate_gold.json``) on the
synthetic league (``tests/query_golden/world.json``):

    spec    a v1 spec through the v1 engine: ``complete``, ``data_unavailable`` (it runs but this data cannot back
            it, e.g. a double gameweek it will not split), ``clarify``, or ``refused`` (unsupported / invalid)
    v2      a v2 spec: its selection through ``select_matches`` (the card itself is the composer's, PR 4)
    not_spec  not a spec by design (a tool, the solver, a prediction, no data): counted apart, with its reason

    python scripts/coverage_gate.py              # FPL_COMPOSER as set
    python scripts/coverage_gate.py --both       # off and on
"""
from __future__ import annotations

import copy
import json
import os
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

HERE = Path(__file__).resolve().parents[1]
GOLD = HERE / "tests" / "fixtures" / "coverage_gate_gold.json"
WORLD = HERE / "tests" / "query_golden" / "world.json"


@dataclass
class _Gw:
    gameweek: int
    status: str
    revision: str
    fixtures: list
    rows: dict
    fixture_minutes: dict


@dataclass
class _Batch:
    gameweeks: dict
    unavailable: dict = field(default_factory=dict)
    bad_metrics: frozenset = frozenset()
    invariant: str = "passed"


def world() -> tuple[dict[str, Any], _Batch]:
    raw = json.loads(WORLD.read_text(encoding="utf-8"))
    gameweeks = {int(gw): _Gw(
        int(gw), d["status"], d["revision"], d["fixtures"], {int(p): r for p, r in d["rows"].items()},
        {int(p): {int(f): m for f, m in per.items()} for p, per in d["fixture_minutes"].items()})
        for gw, d in raw["gameweeks"].items()}
    return raw["bootstrap"], _Batch(gameweeks)


def _one(entry: dict[str, Any]) -> tuple[str, str]:
    """(outcome, detail): complete | data_unavailable | clarify | refused | v2_selected | v2_not_executable |
    not_spec."""
    from fpl_grounded_assistant.match_selection import BatchMinutes, Context, calendar_from_batch, select_matches
    from fpl_grounded_assistant.query_engine import UNSUPPORTED, run_query
    from fpl_grounded_assistant.query_spec import QuerySpecError, parse_spec
    from fpl_grounded_assistant.query_spec_v2 import not_executable, parse_spec_v2

    if "not_spec" in entry:
        return "not_spec", entry["not_spec"]
    bootstrap, batch = world()
    if "spec" in entry:
        try:
            out = run_query(parse_spec(copy.deepcopy(entry["spec"])), bootstrap, batch)
        except QuerySpecError as exc:
            return "refused", f"invalid:{exc.code}"
        if out.state == UNSUPPORTED:
            return "refused", ",".join(out.unsupported or (out.reason,))
        outcome = {"complete": "complete", "data_unavailable": "data_unavailable"}.get(out.state, "clarify")
        return outcome, out.reason or ""
    spec = parse_spec_v2(copy.deepcopy(entry["v2"]))
    blocked = not_executable(spec)
    if blocked:
        return "v2_not_executable", ",".join(blocked)
    selected = select_matches(spec.selection, Context(bootstrap, calendar_from_batch(batch), BatchMinutes(batch)))
    return ("v2_selected", f"{len(selected.matches)} matches") if selected.matches else ("refused", "no matches")


def run_gate(composer: bool) -> dict[str, Any]:
    before = os.environ.get("FPL_COMPOSER")
    os.environ["FPL_COMPOSER"] = "true" if composer else ""
    try:
        gold = json.loads(GOLD.read_text(encoding="utf-8"))
        rows = [(group, e["id"], e["label"], *_one(e)) for group in ("questions", "leo") for e in gold[group]]
    finally:
        if before is None:
            os.environ.pop("FPL_COMPOSER", None)
        else:
            os.environ["FPL_COMPOSER"] = before
    counts: dict[str, dict[str, int]] = {}
    for group, _, _, outcome, _ in rows:
        counts.setdefault(group, {}).setdefault(outcome, 0)
        counts[group][outcome] += 1
    return {"composer": composer, "counts": counts, "rows": rows}


def _print(report: dict[str, Any]) -> None:
    print(f"FPL_COMPOSER {'on' if report['composer'] else 'off'}")
    for group, counts in report["counts"].items():
        print(f"  {group}: " + ", ".join(f"{k} {v}" for k, v in sorted(counts.items())))
    for group, qid, label, outcome, detail in report["rows"]:
        print(f"    {qid:<4} {outcome:<18} {detail:<40} {label}")


if __name__ == "__main__":
    sys.path.insert(0, str(HERE))
    for composer in ((False, True) if "--both" in sys.argv else (bool(os.environ.get("FPL_COMPOSER")),)):
        _print(run_gate(composer))
