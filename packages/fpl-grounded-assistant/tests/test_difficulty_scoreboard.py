"""scripts/difficulty_scoreboard.py: no hindsight, frozen deadlines, sane colours. Synthetic data only."""
import copy
import importlib.util
import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

import numpy as np
import pytest

_PATH = Path(__file__).resolve().parents[3] / "scripts" / "difficulty_scoreboard.py"
_spec = importlib.util.spec_from_file_location("difficulty_scoreboard", _PATH)
ds = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(ds)

CLUBS = [f"C{i:02}" for i in range(20)]
T0 = datetime(2026, 8, 15, 14, tzinfo=timezone.utc)
START = {"home_away_average": [1.5, 1.3], "new_club": [-0.2, 0.2], "clubs": {c: [0.0, 0.0] for c in CLUBS[:17]}}


def _season(finished_weeks=8):
    """One round a week. C00 creates a lot; C19 concedes a lot."""
    rng, order, out = np.random.default_rng(1), list(range(20)), []
    for week in range(1, 20):
        for k in range(10):
            h, a = (order[k], order[19 - k])[:: 1 if (week + k) % 2 else -1]
            xh, xa = ((1.4 + 1.2 * (i == 0) + 1.2 * (j == 19)) * rng.uniform(0.7, 1.3) for i, j in ((h, a), (a, h)))
            done = week <= finished_weeks
            out.append(dict(id=len(out) + 1, event=week, finished=done, h=CLUBS[h], a=CLUBS[a], team_h=h, team_a=a, team_h_difficulty=3, team_a_difficulty=4,
                            kickoff_time=(T0 + timedelta(days=7 * week)).isoformat().replace("+00:00", "Z"), xg_h=xh if done else None, xg_a=xa if done else None,
                            team_h_score=round(xh) if done else None, team_a_score=round(xa) if done else None))
        order = [order[0], order[-1], *order[1:-1]]
    return out


def _deadlines(fx):
    return {f["event"]: ds.when(f["kickoff_time"]) - timedelta(minutes=90) for f in fx}


def test_ratings_find_the_strong_attack_and_the_weak_defence():
    r = ds.rate(_season(), CLUBS, START)
    assert int(np.argmax(r["x"][:20])) == 0 and int(np.argmax(r["x"][20:])) == 19
    assert ds.attack_colour(ds.expected(r, "C00", "C19", True)) == 1
    assert ds.defence_colour(ds.expected(r, "C00", "C19", False)) == 5  # what C19's defenders face


def test_colour_scales_run_from_easy_to_very_hard():
    assert [ds.attack_colour(v) for v in (1.5, 1.2, 1.0, 0.8, 0.5)] == [1, 2, 3, 4, 5]
    assert [ds.defence_colour(v) for v in (0.5, 0.8, 1.0, 1.2, 1.5)] == [1, 2, 3, 4, 5]


def test_attack_colour_mirrors_the_opponents_defence():
    fx = _season()
    rows = {(x["club"], x["opp"]): x for x in ds.colours(fx, ds.rate(fx, CLUBS, START), 9)}
    assert len(rows) == 20
    assert all(x["attack"] + rows[o, c]["defence"] == 6 for (c, o), x in rows.items())


def test_unplayed_results_cannot_change_a_rating():
    fx = _season()
    other = copy.deepcopy(fx)
    for f in other:
        if not f["finished"]:
            f.update(xg_h=9.0, xg_a=9.0, team_h_score=9, team_a_score=9)
    a, b = (ds.rate(z, CLUBS, START) for z in (fx, other))
    assert np.array_equal(a["x"], b["x"]) and np.array_equal(a["last"], b["last"])


def test_a_gameweek_is_frozen_at_its_deadline(tmp_path):
    fx = _season()
    dl, r = _deadlines(fx), ds.rate(fx, CLUBS, START)
    before, after = dl[9] - timedelta(hours=1), dl[9] + timedelta(minutes=1)
    assert ds.save(tmp_path, fx, dl, r, lambda: before) == [9, 10, 11]
    kept = (tmp_path / "gw09.json").read_bytes()
    assert ds.save(tmp_path, fx, dl, r, lambda: before) == []  # no change, no new commit
    r["x"] = r["x"][::-1].copy()
    assert 9 not in ds.save(tmp_path, fx, dl, r, lambda: after)
    assert (tmp_path / "gw09.json").read_bytes() == kept


def test_the_score_refuses_a_late_save_and_ignores_unplayed_matches(tmp_path):
    fx = _season()
    dl = _deadlines(fx)
    ds.save(tmp_path, fx, dl, ds.rate(fx, CLUBS, START), lambda: dl[9] - timedelta(hours=1))
    assert ds.results(tmp_path, fx) == [] and "No saved gameweek" in ds.report([])
    played = _season(9)
    rows = ds.results(tmp_path, played)
    assert len(rows) == 20 and "10 matches" in ds.report(rows)
    doc = json.loads((tmp_path / "gw09.json").read_text())
    doc["made"] = (dl[9] + timedelta(hours=1)).isoformat()
    (tmp_path / "gw09.json").write_text(json.dumps(doc))
    with pytest.raises(ValueError, match="after its deadline"):
        ds.results(tmp_path, played)


def test_tracking_is_signed_and_handles_ties_and_gaps():
    rows = [dict(attack=c, goals=g) for c, g in ((1, 3), (2, 2), (2, 2), (5, 0))]
    assert ds.tracking(rows, "attack", "goals", -1) == pytest.approx(1)
    assert ds.tracking([dict(attack=3, goals=1)] * 4, "attack", "goals", -1) is None
    assert ds.tracking([dict(attack=1, goals=None)] * 4, "attack", "goals", -1) is None


def test_xg_is_left_out_for_double_gameweeks_and_moved_players():
    fx = [dict(id=i, finished=True, team_h=h, team_a=a) for i, h, a in ((1, 1, 2), (2, 3, 4), (3, 3, 5))]
    el = lambda i, xg, *played: dict(id=i, stats=dict(minutes=90, expected_goals=str(xg)), explain=[dict(fixture=p) for p in played])
    ds.add_xg(fx, {1: dict(elements=[el(10, 0.5, 1), el(11, 0.25, 1), el(12, 1.0, 1), el(13, 0.7, 1), el(14, 2.0, 2, 3)])}, {10: 1, 11: 1, 12: 2, 13: 9, 14: 3})
    assert (fx[0]["xg_h"], fx[0]["xg_a"]) == (0.75, 1.0)
    assert fx[1]["xg_h"] is None and fx[2]["xg_h"] is None


def test_starting_ratings_file_is_complete():
    s = json.loads((_PATH.parent / "difficulty_start_2026_27.json").read_text(encoding="utf8"))
    assert len(s["clubs"]) == 20 and all(len(v) == 2 for v in s["clubs"].values())
