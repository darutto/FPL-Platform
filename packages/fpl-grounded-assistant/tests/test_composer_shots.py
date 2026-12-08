"""C12b: computed cards over the shot store: shots / xG / goals for or against a club, the shot filter, precise
refusals, and v1 untouched. Made-up clubs and shots only (``test_composer.world``): no store number anywhere."""
from __future__ import annotations

import pytest

from fpl_grounded_assistant import composer as composer_mod
from fpl_grounded_assistant import query_catalogue as cat
from fpl_grounded_assistant.composer import compose
from fpl_grounded_assistant.query_door_text import QUERY_PARAMETERS
from fpl_grounded_assistant.query_door_v2_text import build_query_v2_parameters
from fpl_grounded_assistant.query_spec import QuerySpecError, parse_spec
from fpl_grounded_assistant.query_spec_v2 import parse_spec_v2, to_v1

from test_composer import block, world
from test_query_door_v2 import _no_paid_call  # noqa: F401 -- autouse raiser: no provider call from these tests


def spec(club="Alder Town", match_set=None, metric="team_shots", selection=None, **computation):
    subject = {"kind": "team", "clubs": [club]} if club else {"kind": "team"}
    return parse_spec_v2({"v": 2, "selection": {"subject": subject, "match_set": match_set or {},
                                                **(selection or {})},
                          "computation": {"metric": metric, **computation}})


def total(card):
    return block(card, "StatGrid")["props"]["stats"][0]["value"]


def by_hand(data, fixture_ids, team_id, keep=lambda r: True):
    rows = [r for r in data.shots.rows() if r.fixture_id in fixture_ids and r.team == team_id and keep(r)]
    return len(rows), round(sum(r.xg for r in rows), 2)


LAST_5 = {"last_matches": {"n": 5, "of": "all"}}


# ------------------------------------------------------------------------------------------- for / against

@pytest.mark.parametrize("side", ["for", "against"])
def test_shots_for_and_against_a_club_over_last_5(side):
    data = world()
    card = compose(spec(match_set=LAST_5, selection={"side": side}), data, "en")
    assert (card["template"], card["fallback_level"], card["reason"]) == ("series", 1, None)
    fixtures = {102, 103, 104, 105, 106}                                          # GW2-GW6
    opponents = {102: 3, 103: 4, 104: 5, 105: 6, 106: 2}
    want = sum(by_hand(data, {f}, 1 if side == "for" else opponents[f])[0] for f in fixtures)
    assert float(total(card)["value"]) == want
    bars = block(card, "MatchBars")["props"]["points"]
    assert [p["gameweek"] for p in bars if p["status"] == "covered"] == ["GW2", "GW3", "GW4", "GW5", "GW6"]
    assert "Shot data" in block(card, "ProvenanceStamp")["fallback_text"]


@pytest.mark.parametrize("metric", ["team_shots", "team_expected_goals", "team_goals"])
def test_side_flip_gives_the_mirror(metric):
    """Alder's against v Birch City = Birch City's for v Alder Town: the same match, the other side."""
    data = world()
    against = compose(spec(match_set={"opponent": ["Birch City"]}, metric=metric, selection={"side": "against"}),
                      data, "en")
    mirror = compose(spec("Birch City", {"opponent": ["Alder Town"]}, metric=metric, selection={"side": "for"}),
                     data, "en")
    assert against["fallback_level"] == mirror["fallback_level"] == 1
    assert total(against)["value"] == total(mirror)["value"]


def test_a_conceded_metric_means_against_and_for_is_a_conflict():
    data = world()
    conceded = compose(spec(match_set=LAST_5, metric="team_expected_goals_conceded",
                            selection={"events": {"outcome": ["goal"]}}), data, "en")
    against = compose(spec(match_set=LAST_5, metric="team_expected_goals",
                           selection={"side": "against", "events": {"outcome": ["goal"]}}), data, "en")
    assert total(conceded)["value"] == total(against)["value"]
    clash = compose(spec(match_set=LAST_5, metric="team_goals_conceded", selection={"side": "for"}), data, "en")
    assert (clash["fallback_level"], clash["reason"]) == (4, "side_conflict")


# ---------------------------------------------------------------------------------------------- the filter

def test_a_shot_filter_on_a_computed_card():
    data = world()
    card = compose(spec(match_set=LAST_5, metric="team_expected_goals",
                        selection={"side": "against", "events": {"body_part": ["left_foot"]}}), data, "en")
    assert card["fallback_level"] == 1
    opponents = {102: 3, 103: 4, 104: 5, 105: 6, 106: 2}
    want = round(sum(by_hand(data, {f}, t, lambda r: r.body_part == "left_foot")[1]
                     for f, t in opponents.items()), 2)
    assert float(total(card)["value"]) == pytest.approx(want)
    assert block(card, "StatGrid")["props"]["stats"][0]["label"].endswith("of the chosen shots")   # its subset


def test_per_match_counts_covered_matches_only():
    data = world()
    card = compose(spec(match_set=LAST_5, operator="per_match"), data, "en")
    n, _ = by_hand(data, {102, 103, 104, 105, 106}, 1)
    assert float(total(card)["value"]) == round(n / 5, 2)


def test_no_club_is_a_table_of_every_club():
    card = compose(spec(club=None, match_set={"window": {"kind": "gw", "value": 6}}, selection={"side": "for"}),
                   world(), "en")
    assert (card["template"], card["fallback_level"]) == ("ranking", 1)
    rows = block(card, "StatTable")["props"]["rows"]
    assert {r[0] for r in rows} == {"ALD", "BIR"}


def test_a_match_the_store_lacks_is_missing_never_zero():
    card = compose(spec(match_set=LAST_5, selection={"side": "against"}), world(manifest=False), "en")
    assert (card["fallback_level"], card["reason"]) == (3, "not_covered")
    bars = block(card, "MatchBars")["props"]["points"]
    assert all(p["text"] == "—" for p in bars)
    assert {p["status"] for p in bars} == {"missing", "pending"}           # GW7 is still to play
    assert not any(b["id"] == "StatGrid" for b in card["blocks"])


def test_a_pending_match_is_never_counted():
    card = compose(spec(match_set={"window": {"kind": "gw_range", "value": [5, 7]}}), world(), "en")
    bars = block(card, "MatchBars")["props"]["points"]
    assert [p["status"] for p in bars][-1] == "pending" and bars[-1]["text"] == "—"


# ------------------------------------------------------------------------------------------ precise refusals

@pytest.mark.parametrize("raw, reason", [
    ({"selection": {"subject": {"kind": "player"}, "side": "against"},
      "computation": {"metric": "goals_scored"}}, "shot_filter_player_grain"),
    ({"selection": {"subject": {"kind": "team", "clubs": ["Alder Town"]}, "events": {"outcome": ["goal"]}},
      "computation": {"metric": "team_clean_sheets"}}, "shot_metric_unsupported"),
    ({"selection": {"subject": {"kind": "team", "clubs": ["Alder Town"]}, "side": "against"},
      "computation": {"metric": "team_goals", "operator": "minus", "metric_minus": "team_expected_goals"}},
     "operator_on_shots"),
    ({"selection": {"subject": {"kind": "team"}, "side": "against", "events": {"zone": "in-box / left"}},
      "computation": {"metric": "team_zone_xg_conceded", "area": "box_left"}}, "area_conflict"),
    ({"selection": {"subject": {"kind": "team", "clubs": ["Alder Town"], "players": ["P10"]}, "side": "for"},
      "computation": {"metric": "team_shots"}}, "shots_subject_players"),
    ({"selection": {"subject": {"kind": "team", "clubs": ["Alder Town"], "positions": ["DEF"]}, "side": "for"},
      "computation": {"metric": "team_shots"}}, "shots_subject_positions"),
    ({"selection": {"subject": {"kind": "team", "clubs": ["Alder Town"]}, "side": "for",
                    "population": [{"field": "club", "op": "eq", "value": "Alder Town"}]},
      "computation": {"metric": "team_shots"}}, "shots_population"),
    ({"selection": {"subject": {"kind": "team", "clubs": ["Alder Town"]}, "side": "for",
                    "match_set": {"venue": "home"}, "compare_to": {"venue": "away"}},
      "computation": {"metric": "team_shots", "shape": "comparison"}}, "shots_compare_to"),
    # versus is refused before the shot path, with its own reason
    ({"selection": {"subject": {"kind": "team"}, "versus": ["Alder Town", "Birch City"], "side": "for"},
      "computation": {"metric": "team_shots"}}, "versus"),
])
def test_an_unsupported_combination_has_its_precise_reason(raw, reason):
    card = compose(parse_spec_v2({"v": 2, **raw}), world(), "en")
    assert (card["fallback_level"], card["reason"]) == (4, reason)
    assert card["reason"] != "not_expressible" and card["chips"]


# ------------------------------------------------------------------------------- which path, and v1 untouched

def test_without_side_or_events_the_fpl_path_with_them_the_shot_store(monkeypatch):
    seen = []

    def v1_path(s, data, lang):
        seen.append(s.computation.metric)
        return composer_mod._card("ranking", 1, s, {"parts": [], "text": "fpl"},
                                  [composer_mod.Block("SummaryLine", {"text": "fpl"}, "fpl")])

    monkeypatch.setattr(composer_mod, "_v1", v1_path)
    data = world()
    plain = compose(spec(match_set=None, metric="team_expected_goals"), data, "en")
    assert seen == ["team_expected_goals"] and plain["template"] == "ranking"
    assert not any(b["id"] == "ProvenanceStamp" for b in plain["blocks"])           # FPL's numbers: no shot stamp
    shots = compose(spec(match_set=None, metric="team_expected_goals", selection={"side": "for"}), data, "en")
    assert seen == ["team_expected_goals"]                                           # v1 not called again
    stamp = block(shots, "ProvenanceStamp")
    assert stamp["props"]["provenance"]["source"] == "shot_store" and "Shot data" in stamp["fallback_text"]


def test_v1_never_sees_team_shots():
    with pytest.raises(QuerySpecError) as found:
        parse_spec({"metric": "team_shots", "grain": "team"})
    assert found.value.code == "unknown_metric"
    assert "team_shots" not in QUERY_PARAMETERS["properties"]["metric"]["properties"]["value"]["enum"]
    assert "team_shots" not in cat.DOOR_METRICS and "team_shots" in cat.METRICS
    with pytest.raises(QuerySpecError):
        to_v1(spec(metric="team_shots"))


def test_the_door_v2_names_team_shots():
    description, parameters = build_query_v2_parameters()
    assert "team_shots" in str(parameters)
