"""Door v2 (C6h): the reading rules in the query tool description. Text only: no model is called."""
from __future__ import annotations

import hashlib

import pytest

from fpl_grounded_assistant.query_door_v2_text import QUERY_V2_PARAMETERS, READING_RULES, build_query_v2_parameters

#: The whole v2 tool description. A change here is a change to what the next door v2 probe measures.
DESCRIPTION_HASH = "f58df8927c7bb9c7"   # C11b: comparison axes (was 98725e4246a1c186)


#: The whole v2 parameters schema (C11b pin). A change here is a change to what the next door v2 probe measures.
PARAMETERS_HASH = "0abaa782024aaac8"   # C12b: team_shots in the metric enum + its line (was 0b02df305a8679e9)


def test_the_parameters_schema_is_the_frozen_one():
    import json  # noqa: PLC0415

    _, parameters = build_query_v2_parameters()
    encoded = json.dumps(parameters, ensure_ascii=False).encode("utf-8")
    assert hashlib.sha256(encoded).hexdigest()[:16] == PARAMETERS_HASH


def test_the_description_is_the_frozen_one():
    description, parameters = build_query_v2_parameters()
    assert hashlib.sha256(description.encode("utf-8")).hexdigest()[:16] == DESCRIPTION_HASH
    assert READING_RULES in description and parameters == QUERY_V2_PARAMETERS


@pytest.mark.parametrize("rule, words", [
    ("(1)", ["up to", "= le", "under", "= lt", "more than", "= gt", "at least", "= ge"]),
    ("(2)", ["scorers", "goleadores", "goals_scored", "total_points only for points"]),
    ("(3)", ["last N matches", "last_matches.n", "last N gameweeks", "window last_n", "venue", "of: filtered"]),
    ("(4)", ["edit", "match_set.window", "gw_range", "flip it", "al revés", "flips side"]),
    ("(5)", ["lately", "últimamente", "n left out", "never the season"]),
    ("(6)", ["played_60", "started", "with/without", "per_match"]),
    ("(7)", ["minute range", "without X", "flank", "not_expressible", "never drop"]),
    ("(8)", ["two clubs", "unclear club", "never guess"]),
])
def test_every_rule_keeps_its_keywords(rule, words):
    start = READING_RULES.index(rule)
    nxt = READING_RULES.find(f"({int(rule[1]) + 1})", start)
    text = READING_RULES[start:nxt if nxt != -1 else None]
    assert all(w in text for w in words), [w for w in words if w not in text]
