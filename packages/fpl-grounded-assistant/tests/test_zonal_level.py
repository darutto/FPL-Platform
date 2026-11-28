"""The zonal card says how much a team concedes, not only where. Invented clubs, shots and scores; no network.

The league: every match gives each side the same SHAPE of shots, so every defence has the same zone shares.
Only the volume differs: «Eastport» concedes the most (evenly), «Northbury» the least.
"""
from __future__ import annotations

import json
from itertools import permutations

import pandas as pd
import pytest

from fpl_grounded_assistant import zonal_weakness as zw
from fpl_grounded_assistant import zonal_weakness_tool as tool
from fpl_grounded_assistant.final_response import _extract_zonal_opportunity_meta
from fpl_grounded_assistant.harness_adapter import _to_dict
from fpl_grounded_assistant.locale_types import BOOTSTRAP_LOCALE_KEY
from fpl_grounded_assistant.renderer import render

#: club -> xG it concedes in each zone, per match (the same in every zone)
CONCEDES = {"Eastport": 0.40, "Westvale": 0.22, "Southam": 0.20, "Northbury": 0.10}
SHORT = {"Eastport": "EAS", "Westvale": "WES", "Southam": "SOU", "Northbury": "NOR"}
IDS = {name: i for i, name in enumerate(CONCEDES, start=1)}
XY = [(0.90, 0.80), (0.90, 0.50), (0.90, 0.20), (0.75, 0.80), (0.75, 0.50), (0.75, 0.20)]
MATCHES = list(permutations(CONCEDES, 2))   # every ordered pair once: each club plays 6


def shots(extra: list[dict] | None = None) -> pd.DataFrame:
    rows = []
    for match_id, (home, away) in enumerate(MATCHES, start=1):
        for shooting, conceding in ((home, away), (away, home)):
            for k, (x, y) in enumerate(XY):
                rows.append({
                    "season": zw.CURRENT_SEASON, "match_id": match_id, "date": "2026-09-01T15:00:00",
                    "shooting_team": shooting, "conceding_team": conceding, "player": f"{shooting} {k}",
                    "is_home_shot": shooting == home, "minute": 10 + k, "x": x, "y": y,
                    "xg": CONCEDES[conceding], "situation": None, "shot_type": "Right Foot",
                    "result": "Saved Shot"})
    return pd.DataFrame(rows + (extra or []))


def fpl_fixtures(skip: int = 0):
    """FPL's finished fixtures: the home side always scores 2, the away side 1."""
    return [{"event": 1, "finished": True, "team_h": IDS[h], "team_a": IDS[a], "team_h_score": 2,
             "team_a_score": 1} for h, a in MATCHES[skip:]]


def bootstrap(locale="es", fixtures=None):
    return {
        BOOTSTRAP_LOCALE_KEY: locale,
        "teams": [{"id": IDS[n], "name": n, "short_name": SHORT[n]} for n in CONCEDES],
        "events": [{"id": 1, "deadline_time": "2026-08-14T17:30:00Z", "finished": True}],
        "elements": [],
        "_all_fixtures": fpl_fixtures() if fixtures is None else fixtures,
    }


@pytest.fixture(autouse=True)
def store(tmp_path, monkeypatch):
    season = tmp_path / "seasons" / zw.CURRENT_SEASON
    season.mkdir(parents=True)
    shots().to_parquet(season / "understat_shots.parquet", index=False)
    (season / "_tactical_latest.json").write_text(
        json.dumps({"season": zw.CURRENT_SEASON, "n_matches": len(MATCHES)}), encoding="utf-8")
    monkeypatch.setenv("FPL_TACTICAL_ROOT", str(tmp_path))
    monkeypatch.setattr(tool, "_UNDERSTAT_TO_SHORT", {n.lower(): s for n, s in SHORT.items()})


def weakness(team, locale="es", **kwargs):
    return tool._get_zonal_weakness_handler({"team": team}, bootstrap(locale, **kwargs))


def expected_level(team):
    """Counted here from the table above, not by the product: six shots a match, six matches each."""
    per_match = {name: 6 * xg for name, xg in CONCEDES.items()}
    return per_match[team], sum(per_match.values()) / len(per_match)


def card(raw):
    """The serialized body the UI draws."""
    return json.loads(json.dumps(_to_dict(_extract_zonal_opportunity_meta(raw))))


def conceded_goals(team):
    return sum(1 if h == team else 2 for h, a in MATCHES if team in (h, a)) / 6


# ------------------------------------------------------------------------------------------------- the level


@pytest.mark.parametrize("locale,line", [
    ("es", "Concede 2.40 xG (ocasiones) por partido · el más alto · media 1.38 · 1.5 goles recibidos por partido"),
    ("en", "Concedes 2.40 xG (chances) per match · highest · average 1.38 · 1.5 goals conceded per match"),
])
def test_the_card_body_says_how_much_in_both_languages(locale, line):
    level = card(weakness("Eastport", locale))["level"]
    mine, average = expected_level("Eastport")
    assert (level["xga_per_game"], level["league_avg"]) == (pytest.approx(mine), pytest.approx(average, abs=0.01))
    assert (level["rank"], level["teams"], level["matches"], level["above_average"]) == (1, 4, 6, True)
    assert level["goals_per_game"] == pytest.approx(conceded_goals("Eastport"))
    assert level["line"] == line


@pytest.mark.parametrize("locale,rank_text", [("es", "el más bajo de 4"), ("en", "lowest of 4")])
def test_a_low_level_team_ranks_last(locale, rank_text):
    level = card(weakness("Northbury", locale))["level"]
    assert (level["rank"], level["above_average"], level["rank_text"]) == (4, False, rank_text)


def test_penalties_count_toward_how_much():
    base = zw.compute_team_levels(shots())["Northbury"]["xga"]
    penalty = {**shots().iloc[0].to_dict(), "conceding_team": "Northbury", "shooting_team": "Eastport",
               "match_id": 3, "situation": zw.PENALTY_SITUATION, "xg": 0.6}
    assert zw.compute_team_levels(shots([penalty]))["Northbury"]["xga"] == pytest.approx(base + 0.1)


def test_goals_are_left_out_rather_than_averaged_over_part_of_the_matches():
    level = weakness("Eastport", fixtures=fpl_fixtures(skip=1))["level"]
    assert level["goals_per_game"] is None and "goles" not in level["line"]


def test_goals_come_from_the_matches_in_the_shot_store_only():
    later = fpl_fixtures() + [{"event": 2, "finished": True, "team_h": 99, "team_a": IDS["Eastport"],
                               "team_h_score": 9, "team_a_score": 0}]
    assert weakness("Eastport", fixtures=later)["level"]["goals_per_game"] == pytest.approx(conceded_goals("Eastport"))


# ------------------------------------------------------------------------------------------------- the words


@pytest.mark.parametrize("locale,verdict,label,banned", [
    ("es", "Eastport concede más ocasiones (xG) que la media, sin zona claramente más débil", "Sin zona preferida",
     "no concede"),
    ("en", "Eastport concede more chances (xG) than average", "No preferred zone", "do not concede"),
])
def test_a_flat_leaky_defence_never_reads_as_no_problem(monkeypatch, locale, verdict, label, banned):
    # no zone is clearly above average for anyone: force the card's own "none" reading
    monkeypatch.setattr(zw, "weakness_strength", lambda _w: "none")
    body = card(weakness("Eastport", locale))
    assert banned not in body["verdict"] and body["weakness_label"] == label
    assert body["verdict"].startswith("Eastport concede")
    assert ("más ocasiones (xG) que la media" if locale == "es" else "more chances (xG) than average") in body["verdict"]


@pytest.mark.parametrize("locale,says", [("es", "no concede ocasiones (xG) por encima"), ("en", "do not concede above-average chances (xG)")])
def test_a_flat_tight_defence_keeps_the_old_words(monkeypatch, locale, says):
    monkeypatch.setattr(zw, "weakness_strength", lambda _w: "none")
    assert says in card(weakness("Northbury", locale))["verdict"]


@pytest.mark.parametrize("strength", ["none", "marginal"])
@pytest.mark.parametrize("past", [False, True])
def test_both_weak_readings_have_a_high_level_wording(monkeypatch, strength, past):
    monkeypatch.setattr(zw, "weakness_strength", lambda _w: strength)
    weakest = [{"zone": "in-box / central", "delta_vs_avg": 0.1, "xga_per_game": 0.5, "league_avg": 0.48}]
    for locale in ("es", "en"):
        high = zw._opportunity_verdict("Eastport", weakest, locale, past, True)
        low = zw._opportunity_verdict("Eastport", weakest, locale, past, False)
        assert high != low and ("más ocasiones (xG) que la media" in high or "more chances (xG) than average" in high)


@pytest.mark.parametrize("tool_name", ["get_zonal_weakness", "get_zonal_opportunity"])
def test_the_text_answer_carries_the_line(tool_name):
    if tool_name == "get_zonal_weakness":
        raw = weakness("Eastport")
    else:
        raw = tool._get_zonal_opportunity_handler({"opponent": "Eastport"}, bootstrap())
    assert raw["level"]["goals_per_game"] is not None
    assert raw["level"]["line"] in render(tool_name, raw)
    assert card(raw)["level"]["line"] == raw["level"]["line"]


@pytest.mark.parametrize("rank,es,en", [
    (1, "el más alto", "highest"), (8, "8.º más alto", "8th highest"), (10, "10.º más alto", "10th highest"),
    (11, "10.º más bajo", "10th lowest"), (19, "2.º más bajo", "2nd lowest"), (20, "el más bajo de 20", "lowest of 20"),
])
def test_the_rank_is_counted_from_the_nearer_end(rank, es, en):
    levels = {f"club{i}": {"xga": float(100 - i), "matches": 6} for i in range(1, 21)}
    for locale, text in (("es", es), ("en", en)):
        assert zw.team_level(levels, f"club{rank}", locale)["rank_text"] == text


def test_old_data_says_it_in_the_past():
    level = zw.team_level(zw.compute_team_levels(shots()), "Eastport", "es", past=True)
    assert level["line"].startswith("Concedió 2.40 xG")
