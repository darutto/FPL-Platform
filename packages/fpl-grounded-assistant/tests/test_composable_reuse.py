"""The reuse test: the exit condition of the composable-answers contract (PR 1). Made-up league only.

(a) A numeric query and the shot dataset with the same selection stand on exactly the same fixture ids.
(b) An opponent (or period) change by pill and by typed follow-up (``query_context`` + ``apply_stated``) yields the
    same spec.
(c) The bridge to v1: every v1 match set selects the same team matches through ``select_matches`` as through the
    v1 engine's own selector. PR 3 moves the engine onto ``select_matches``; until then this keeps the two equal.
(d) Pending matches are never counted and never take a last_matches slot; the two filter orders differ.
"""
from __future__ import annotations

import copy

import pytest

from fpl_grounded_assistant.dataset_grains import (CONFIRMED_ZERO, COVERED, MISSING, PENDING, ShotRow, shot_dataset,
                                                   team_match_dataset)
from fpl_grounded_assistant.match_selection import BatchMinutes, Context, calendar_from_batch, select_matches
from fpl_grounded_assistant.query_engine import _Run, _window_gameweeks
from fpl_grounded_assistant.query_reading_v2 import reading_line, reading_parts
from fpl_grounded_assistant.query_spec import parse_spec
from fpl_grounded_assistant.query_spec_v2 import from_v1, parse_spec_v2
from fpl_grounded_assistant.query_taps_v2 import apply_stated_v2, apply_tap_v2, followup
from test_query_engine import GOLDEN, world

CLUB, RIVAL, OTHER = "Alder Town", "Birch City", "Cedar Rovers"


def ctx(bootstrap=None, batch=None, calendar=None):
    if bootstrap is None:
        bootstrap, batch = world()
    return Context(bootstrap, calendar if calendar is not None else calendar_from_batch(batch), BatchMinutes(batch))


class Shots:
    """A synthetic shot source already joined to fixture ids, with its manifest. Two shots per side per match,
    except the matches in *without*, which the store lacks (not in the manifest); *extra* fixture ids are held but
    never selected. *manifest* entries override the derived ones."""

    def __init__(self, calendar, without=(), extra=(), manifest=None):
        self._rows = []
        for fx in calendar:
            if fx.get("team_h_score") is None or fx["id"] in without:
                continue
            for team in (fx["team_h"], fx["team_a"]):
                for k in range(2):
                    self._rows.append(ShotRow(fx["id"], team, 0.8 + k / 20, 0.5, 0.1 * (k + 1),
                                              "goal" if k == 0 else "off_target", "right_foot", False, 10 + k,
                                              f"P{team}"))
        for fid in extra:
            self._rows.append(ShotRow(fid, 1, 0.9, 0.5, 0.3, "goal", "head", False, 5, "Ghost"))
        derived: dict = {}
        for r in self._rows:
            derived.setdefault(r.fixture_id, {}).setdefault(r.team, 0)
            derived[r.fixture_id][r.team] += 1
        for fx in calendar:
            if fx["id"] in derived:
                for team in (fx["team_h"], fx["team_a"]):
                    derived[fx["id"]].setdefault(team, 0)
        self._manifest = {**derived, **(manifest or {})}

    def rows(self):
        return list(self._rows)

    def manifest(self):
        return self._manifest


def spec(match_set, *, metric=None, kind="team", clubs=(CLUB,)):
    raw = {"v": 2, "selection": {"subject": {"kind": kind, "clubs": list(clubs)}, "match_set": match_set}}
    if metric is not None:
        raw["computation"] = {"metric": metric}
    return parse_spec_v2(raw)


SELECTIONS = [
    {"opponent": [RIVAL], "last_matches": {"n": 5, "of": "all"}},
    {"opponent": [RIVAL]},                                                   # the last played meeting
    {"window": {"kind": "gw_range", "value": [2, 6]}, "venue": "home"},
    {"last_matches": {"n": 3, "of": "filtered"}, "result": "win"},
    {"group": {"name": "top_half"}, "window": {"kind": "last_n", "value": 6}},
    {"opponent": [RIVAL, OTHER], "window": {"kind": "season"}},
]


# ------------------------------------------------------------------------------------- (a) same fixture ids

@pytest.mark.parametrize("match_set", SELECTIONS)
def test_a_numeric_query_and_the_shot_map_stand_on_the_same_fixture_ids(match_set):
    c = ctx()
    numeric = spec(match_set, metric="team_goals")          # a number: goals over the selection
    shot_map = spec(match_set)                               # a data view: no computation
    assert numeric.selection == shot_map.selection
    numbers = team_match_dataset(select_matches(numeric.selection, c))
    shots = shot_dataset(select_matches(shot_map.selection, c),
                         Shots(c.calendar, extra=(9001, 9002)), shot_map.selection.side)
    assert numbers.fixture_ids == shots.fixture_ids
    assert numbers.fixture_ids                                 # the selection is not empty by accident
    assert {r.fixture_id for r in shots.rows} <= numbers.fixture_ids    # nothing the store holds beyond it


def test_the_shot_dataset_names_a_match_the_store_lacks_instead_of_dropping_it():
    c = ctx()
    s = spec({"window": {"kind": "season"}})
    selected = select_matches(s.selection, c)
    lacked = sorted(selected.fixture_ids)[0]
    shots = shot_dataset(selected, Shots(c.calendar, without=(lacked,)))
    assert shots.fixture_ids == team_match_dataset(selected).fixture_ids
    assert shots.coverage[lacked] == MISSING
    assert all(shots.coverage[f] == COVERED for f in selected.fixture_ids - {lacked})


def test_a_confirmed_zero_needs_the_manifest_and_a_zero_zero_still_has_shots():
    c = ctx()
    s = spec({"window": {"kind": "season"}})
    selected = select_matches(s.selection, c)
    empty = sorted(selected.fixture_ids)[0]
    team = next(m.team for m in selected.matches if m.fixture_id == empty)
    other = next(m.opponent for m in selected.matches if m.fixture_id == empty)
    manifest = {empty: {team: 0, other: 0}}
    with_manifest = shot_dataset(selected, Shots(c.calendar, without=(empty,), manifest=manifest))
    assert with_manifest.coverage[empty] == CONFIRMED_ZERO
    # covered whatever the score says: the store's rows decide, never the scoreline
    assert all(shot_dataset(selected, Shots(c.calendar)).coverage[f] == COVERED for f in selected.fixture_ids)


# --------------------------------------------------------------------------- (b) pill == typed follow-up

@pytest.mark.parametrize("base", SELECTIONS)
def test_an_opponent_change_by_pill_and_by_typed_follow_up_is_the_same_spec(base):
    card = spec(base, metric="team_goals")
    by_pill = apply_tap_v2(card, "selection.match_set.opponent", [OTHER])
    by_text = followup(card.to_dict(), {"selection": {"match_set": {"opponent": [OTHER]}}})
    assert by_pill == by_text
    assert by_pill.to_dict() == by_text.to_dict()
    assert by_pill.selection.match_set.opponent == (OTHER,)
    assert by_pill.selection.match_set.group is None            # a new rival replaces the whole dimension
    c = ctx()
    assert select_matches(by_pill.selection, c) == select_matches(by_text.selection, c)


def test_a_period_change_by_pill_and_by_follow_up_is_the_same_spec_and_drops_the_old_period():
    card = spec({"opponent": [RIVAL], "last_matches": {"n": 5, "of": "all"}}, metric="team_goals")
    season = {"kind": "season"}
    by_pill = apply_tap_v2(card, "selection.match_set.window", season)
    by_text = followup(card.to_dict(), {"selection": {"match_set": {"window": season}}})
    assert by_pill == by_text
    assert by_pill.selection.match_set.last_matches is None
    assert by_pill.selection.match_set.opponent == (RIVAL,)        # other dimensions stay


def test_a_new_rival_without_a_period_is_again_the_last_meeting():
    card = spec({"opponent": [RIVAL]})
    edited = apply_tap_v2(card, "selection.match_set.opponent", [OTHER])
    assert edited.defaults_applied == card.defaults_applied == ("opponent_last_meeting",)
    assert edited.selection.match_set.last_matches == card.selection.match_set.last_matches


# ------------------------------------------------------------------------------------------- (c) the v1 bridge

EXTRA_V1 = [
    {"metric": "team_goals", "match_set": [{"pred": "venue", "value": "away"}, {"pred": "last_n", "value": 3}]},
    {"metric": "goals_scored", "match_set": [{"pred": "player_played_60", "value": "SubjectAld"}]},
    {"metric": "goals_scored", "match_set": [{"pred": "player_absent", "value": "SubjectAld"},
                                             {"pred": "gw_range", "value": [2, 7]}]},
    {"metric": "team_goals", "match_set": [{"pred": "since_date", "value": "2026-09-01"}]},
]
CORPUS = [c["spec"] for c in GOLDEN] + EXTRA_V1


def _v1_selected(raw, bootstrap, batch, which):
    v1 = parse_spec(raw)
    preds = v1.match_set if which == "match_set" else v1.compare_to
    run = _Run(v1, bootstrap, batch)
    run.load_matches(_window_gameweeks(preds, bootstrap))
    for p in preds:
        if p.pred.startswith("player_"):
            run.player_id(p.value, set())
    _, chosen = run.select(preds)
    return {(m.fixture, m.team) for m in chosen}


@pytest.mark.parametrize("raw", CORPUS, ids=lambda r: str(r)[:60])
def test_every_v1_match_set_selects_the_same_team_matches_through_select_matches(raw):
    bootstrap, batch = world()
    v2 = parse_spec_v2(copy.deepcopy(raw))
    assert v2 == from_v1(parse_spec(copy.deepcopy(raw)))
    assert parse_spec_v2(v2.to_dict()) == v2
    for which in ("match_set", "compare_to"):
        if getattr(v2.selection, which) is None:
            continue
        mine = select_matches(v2.selection, Context(bootstrap, calendar_from_batch(batch), BatchMinutes(batch)),
                              which)
        assert {(m.fixture_id, m.team) for m in mine.matches} == _v1_selected(raw, bootstrap, batch, which)


# ------------------------------------------------------------------------------- (d) pending and filter order

def _world_with_a_pending_gw8():
    bootstrap, batch = world()
    calendar = calendar_from_batch(batch)
    for e in bootstrap["events"]:
        if e["id"] == 8:
            e["finished"], e["is_current"] = False, True
    alder_gw8 = [fx for fx in calendar if fx["event"] == 8 and 1 in (fx["team_h"], fx["team_a"])]
    assert alder_gw8
    for fx in alder_gw8:
        fx["team_h_score"] = fx["team_a_score"] = None
        fx["finished"] = False
    return bootstrap, batch, calendar, {fx["id"] for fx in alder_gw8}


def test_a_pending_match_never_takes_a_last_matches_slot_and_comes_back_flagged():
    bootstrap, batch, calendar, pending_ids = _world_with_a_pending_gw8()
    c = ctx(bootstrap, batch, calendar)
    form = select_matches(spec({"last_matches": {"n": 5, "of": "all"}}).selection, c)
    assert len(form.matches) == 5                                # five finished matches, not four plus a blank
    assert all(m.status == "finished" for m in form.matches)
    assert form.pending_fixture_ids == pending_ids
    assert not form.fixture_ids & pending_ids
    shots = shot_dataset(form, Shots(calendar))
    assert all(shots.coverage[f] == PENDING for f in pending_ids)   # neither covered nor missing
    assert not shots.fixture_ids & pending_ids
    line = reading_line(reading_parts(spec({"last_matches": {"n": 5, "of": "all"}}), form), "es")
    assert line.endswith("J8 pendiente")


def test_last_5_then_vs_rival_differs_from_last_5_vs_rival():
    c = ctx()
    first_last = select_matches(spec({"last_matches": {"n": 5, "of": "all"}, "opponent": [RIVAL]}).selection, c)
    first_rival = select_matches(spec({"last_matches": {"n": 5, "of": "filtered"},
                                       "opponent": [RIVAL]}).selection, c)
    assert first_last.fixture_ids <= first_rival.fixture_ids
    assert first_last.fixture_ids != first_rival.fixture_ids          # the world has an early meeting
    assert len(first_last.last_gameweeks) == 5
