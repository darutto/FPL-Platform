"""One «best zone»: the most extra chances (xG) per match over the league, named the same by the verdict, the pitch,
the pills, the zone lists and the exploiter table. Made-up clubs: a busy zone slightly above average beside a quiet
zone far above it, so the percentage and the absolute rule disagree.
"""
from __future__ import annotations

import json

import pandas as pd
import pytest

from fpl_grounded_assistant import zonal_weakness as zw
from fpl_grounded_assistant import zonal_weakness_tool as tool
from fpl_grounded_assistant.final_response import _extract_zonal_opportunity_meta
from fpl_grounded_assistant.harness_adapter import _to_dict

XY = {"in-box / left": (0.90, 0.80), "in-box / central": (0.90, 0.50), "in-box / right": (0.90, 0.20),
      "edge-of-box / left": (0.75, 0.80), "edge-of-box / central": (0.75, 0.50),
      "edge-of-box / right": (0.75, 0.20)}
OTHERS = ("Westvale", "Southam", "Northbury")
SUBJECT = "Eastport"
#: What an ordinary club concedes per match: the centre is busy, the rest quiet.
BASE = {zone: 0.10 for zone in XY} | {"in-box / central": 1.00}
WORDS = {"es": {"in-box / central": ("por el centro", "dentro del área"),
                "in-box / left": ("por la izquierda", "dentro del área"),
                "edge-of-box / central": ("por el centro", "en la frontal del área")}}


def raised(pct: float, base: float) -> float:
    """What the subject must concede to sit *pct* above a league it is itself part of (4 clubs)."""
    return base * 3 * (1 + pct) / (3 - pct)


def shot(match, shooting, conceding, player, zone, xg):
    x, y = XY[zone]
    return {"season": zw.CURRENT_SEASON, "match_id": match, "date": "2026-09-01T15:00:00", "shooting_team": shooting,
            "conceding_team": conceding, "player": player, "is_home_shot": True, "minute": 10, "x": x, "y": y,
            "xg": xg, "situation": None, "shot_type": "Right Foot", "result": "Saved Shot"}


def league(above: dict[str, float], extra=()) -> pd.DataFrame:
    rows = []
    for i, club in enumerate((SUBJECT, *OTHERS)):
        for zone, base in BASE.items():
            xg = raised(above[zone], base) if club == SUBJECT and zone in above else base
            rows.append(shot(i + 1, "Visitors", club, f"Visitor {zone}", zone, xg))
    return pd.DataFrame(rows + list(extra))


#: (percent above, by zone) -> the zone that must be named
CASES = {
    "busy centre": ({"in-box / central": 0.09, "in-box / left": 0.26}, "in-box / central"),
    "quiet frontal": ({"edge-of-box / right": 0.23, "in-box / central": 0.06}, "in-box / central"),
    "both clear": ({"in-box / central": 0.18, "in-box / left": 0.60}, "in-box / central"),
    "they agree": ({"in-box / left": 0.70}, "in-box / left"),
}


def cells(body):
    return {f"{depth} / {c['lateral']}": c for depth, key in (("in-box", "zones"), ("edge-of-box", "frontal_zones"))
            for c in body[key]}


def card(raw):
    return json.loads(json.dumps(_to_dict(_extract_zonal_opportunity_meta(raw))))


def results(above):
    store = league(above)
    opportunity = zw.get_zonal_opportunity(SUBJECT, store=store, locale="es")
    weakness = zw.get_zonal_weakness(SUBJECT, store=store, locale="es")
    weakness.update({f"card_{k}" if k.endswith("zones") else k: val
                     for k, val in zw.zonal_weakness_card_fields(weakness, "es").items()})
    return opportunity, weakness


@pytest.mark.parametrize("name", CASES)
def test_pitch_verdict_pill_and_lists_name_the_same_zone(name):
    above, best = CASES[name]
    opportunity, weakness = results(above)
    for raw in (opportunity, weakness):
        body = card(raw)
        marked = [zone for zone, c in cells(body).items() if c["opportunity_level"] == "opp"]
        assert marked == [best]                                        # one «tu mejor zona», and only one
        side, depth = WORDS["es"][best]
        assert f"{side} {depth}" in body["verdict"], body["verdict"]
        if len(above) > 1 and raw is opportunity:
            other = next(zone for zone in above if zone != best)
            assert " ".join(WORDS["es"].get(other, ("por la derecha", "en la frontal del área"))) not in body["verdict"]
        inside = best.startswith("in-box")
        assert ("dentro del área" in body["weakness_label"]) is inside, body["weakness_label"]
    assert opportunity["opportunities"][0]["zone"] == best
    assert weakness["weakest_zones"][0]["zone"] == best


@pytest.mark.parametrize("name", CASES)
def test_a_bigger_percentage_elsewhere_is_still_shown_with_its_own_number(name):
    above, best = CASES[name]
    shown = cells(card(results(above)[0]))
    for zone, pct in above.items():
        assert shown[zone]["pct_over_avg"] == pytest.approx(100 * pct, abs=0.2)
        assert shown[zone]["opportunity_level"] == ("opp" if zone == best else "warm")


@pytest.mark.parametrize("name", ["busy centre", "quiet frontal"])
@pytest.mark.parametrize("past", [False, True])
@pytest.mark.parametrize("high", [False, True])
def test_a_small_best_zone_never_claims_that_no_zone_is_clearly_above(name, past, high):
    above, best = CASES[name]
    store = league(above)
    weakness = zw.get_zonal_weakness(SUBJECT, store=store)
    verdict = zw._opportunity_verdict(SUBJECT, weakness["weakest_zones"], "es", past, high,
                                      zw._higher_pct_elsewhere(weakness["zones"]))
    assert "claramente" not in verdict and "ocasiones (xG)" in verdict
    assert " ".join(WORDS["es"][best]) in verdict


def test_a_small_edge_with_nothing_higher_keeps_its_old_words():
    verdict = results({"in-box / central": 0.09})[0]["verdict"]
    assert "no concede claramente" in verdict or "sin zona claramente" in verdict


def test_the_text_answer_names_the_same_zone_first():
    from fpl_grounded_assistant.renderer import render

    opportunity, _ = results(CASES["busy centre"][0])
    text = render("get_zonal_opportunity", opportunity)
    assert text.index("in-box / central") < text.index("in-box / left")


def test_the_exploiter_table_follows_the_same_rule():
    """Two players alike in everything but their zone: the one in the zone with more extra chances ranks first."""
    above = CASES["busy centre"][0]
    # every club concedes the attackers' shots equally, so each zone keeps its extra chances over the league
    clubs = (SUBJECT, *OTHERS)
    attackers = [shot(i % 4 + 1, "Westvale", clubs[i % 4], name, zone, 0.02)
                 for name, zone in (("Centre Man", "in-box / central"), ("Left Man", "in-box / left"))
                 for i in range(12)]
    out = zw.get_zonal_opportunity(SUBJECT, store=league(above, attackers), team="Westvale")
    rows = {z["zone"]: z for z in zw.get_zonal_weakness(SUBJECT, store=league(above, attackers))["zones"]}
    centre, left = rows["in-box / central"], rows["in-box / left"]
    assert centre["delta_vs_avg"] > left["delta_vs_avg"] > 0                      # more extra chances in the centre
    assert left["xga_per_game"] / left["league_avg"] > centre["xga_per_game"] / centre["league_avg"]  # higher % left
    names = [r["player"] for r in out["exploiters"] if r["player"].endswith("Man")]
    assert names == ["Centre Man", "Left Man"]
