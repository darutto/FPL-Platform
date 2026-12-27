"""The UI's composed-card fixtures are ``compose()``'s own output on the synthetic league of ``test_composer``
(composable answers, PR 5). This fails when the committed file drifts; regenerate with
``UPDATE_COMPOSED_FIXTURES=1 pytest tests/test_composer_ui_fixtures.py``."""
from __future__ import annotations

import json
import os
import pathlib

from fpl_grounded_assistant import composer
from fpl_grounded_assistant.composer import compose
from test_composer import spec, world

UI_FIXTURE = (pathlib.Path(__file__).resolve().parents[2] / "fpl-ui" / "__tests__" / "fixtures" / "composed"
              / "cards.json")


def _cards(monkeypatch) -> dict:
    last5 = {"last_matches": {"n": 5, "of": "all"}}
    cards = {
        "map": compose(spec(last5, presentation={"template_hint": "map"}), world(), "es"),
        "map_en": compose(spec(last5), world(), "en"),
        "series": compose(spec({"group": {"name": "top_half"}}, computation={"metric": "team_goals"}), world(), "es"),
        "empty": compose(spec(last5), world(manifest=False), "es"),
        "unsupported": compose(spec({"group": {"name": "top6", "basis": "last_season_final"}}), world(), "es"),
        "unresolved": compose(spec({"opponent": ["Nowhere Wanderers"]}), world(), "es"),
    }

    def boom(*a, **k):
        raise RuntimeError("synthetic failure")

    with monkeypatch.context() as patched:
        patched.setattr(composer, "_map", boom)
        cards["error"] = compose(spec(last5), world(), "es")
    return cards


def test_the_ui_fixtures_are_the_composers_own_output(monkeypatch):
    recorded = json.loads(json.dumps(_cards(monkeypatch), ensure_ascii=False))
    if os.environ.get("UPDATE_COMPOSED_FIXTURES"):
        UI_FIXTURE.parent.mkdir(parents=True, exist_ok=True)
        UI_FIXTURE.write_text(json.dumps(recorded, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    assert json.loads(UI_FIXTURE.read_text(encoding="utf-8")) == recorded
