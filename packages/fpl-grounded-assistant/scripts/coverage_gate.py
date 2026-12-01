"""Coverage gate (composable answers, PR 3): how many classified questions execute to a non-refusal card.

Free: no model, no network. Runs the hand-written gold specs (``tests/fixtures/coverage_gate_gold.json``) on the
synthetic league (``tests/query_golden/world.json``):

    spec    a v1 spec through the v1 engine: ``complete``, ``data_unavailable`` (it runs but this data cannot back
            it, e.g. a double gameweek it will not split), ``clarify``, or ``refused`` (unsupported / invalid)
    v2      a v2 spec through ``compose``, with made-up shots (one a side in every played match): ``card`` (a card
            with data, in the shape asked for), ``card_other_shape`` (data, but not the template the spec hints:
            not counted as answered), ``card_empty`` (nothing to draw), ``refused``, ``v2_not_executable``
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


def shots(bootstrap: dict[str, Any], batch: _Batch) -> Any:
    """Made-up shot rows and their manifest over the synthetic calendar: one shot a side in every finished match."""
    import pandas as pd

    from fpl_grounded_assistant.dataset_grains import store_shot_source
    from fpl_grounded_assistant.match_selection import calendar_from_batch

    name = {int(t["id"]): str(t["name"]) for t in bootstrap["teams"]}
    rows, entries = [], []
    for fixture in calendar_from_batch(batch):
        if fixture.get("team_h_score") is None:
            continue
        fixture_id, home, away = int(fixture["id"]), name[int(fixture["team_h"])], name[int(fixture["team_a"])]
        for team, against, at_home in ((home, away, True), (away, home, False)):
            rows.append({"match_id": fixture_id, "shooting_team": team, "conceding_team": against,
                         "is_home_shot": at_home, "player": "Synthetic", "minute": 10, "x": 0.8, "y": 0.5,
                         "xg": 0.1, "situation": "Open Play", "shot_type": "Right Foot", "result": "Saved Shot"})
        entries.append({"match_id": fixture_id, "fixture_id": fixture_id, "home": home, "away": away, "date": "",
                        "ingested_at": "", "final": True, "shots_home": 1, "shots_away": 1})
    return store_shot_source(pd.DataFrame(rows), {"matches": entries}, {v: k for k, v in name.items()})


def _one(entry: dict[str, Any]) -> tuple[str, str]:
    """(outcome, detail): complete | data_unavailable | clarify | refused | card | card_other_shape | card_empty |
    v2_not_executable | not_spec."""
    from fpl_grounded_assistant.composer import ComposeData, compose
    from fpl_grounded_assistant.match_selection import BatchMinutes, calendar_from_batch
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
    data = ComposeData(bootstrap, calendar_from_batch(batch), shots=shots(bootstrap, batch),
                       minutes=BatchMinutes(batch), batch=batch)
    card = compose(spec, data, "es")
    level, template = card["fallback_level"], card["template"]
    detail = f"{template} L{level}" + (f" {card['reason']}" if card["reason"] else "")
    if level >= 4:
        return "refused", detail
    if level == 3:
        return "card_empty", detail
    hint = spec.presentation.template_hint
    return ("card_other_shape" if hint and hint != template else "card"), detail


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
