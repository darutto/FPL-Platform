"""Non-penalty xG: FPL's xG less the xG of a player's penalties in the shot store, only where both reach.

No network, no paid call: the synthetic league through the real gameweek cache, and a made-up shot store.
"""
from __future__ import annotations

import pandas as pd
import pytest

from fpl_grounded_assistant import query_tool
from fpl_grounded_assistant import zonal_weakness as zw
from fpl_grounded_assistant import zonal_weakness_tool as zonal

from test_query_door import Script, _offline, ask, calls, server, v  # noqa: F401  (fixtures)
from test_query_engine_over_gw_cache import served

NPXG = "non_penalty_expected_goals"


def league():
    bootstrap, cache = served()
    return bootstrap, cache.load([e["id"] for e in bootstrap["events"]], bootstrap)


def taker_and_week():
    """The player with the biggest single gameweek of xG whose name the strict resolver can find, and that week."""
    bootstrap, batch = league()
    best = sorted(((row["expected_goals"], element, gw) for gw, data in batch.gameweeks.items()
                   for element, row in data.rows.items()), reverse=True)
    for xg, element, gw in best:
        found = next(e for e in bootstrap["elements"] if e["id"] == element)
        match = zonal.resolve_store_player(found["web_name"], bootstrap)
        if match is not None and match["id"] == element:
            return found, gw, xg
    raise AssertionError("no resolvable player")


def shot_store(penalties=(), drop_matches_of=None) -> pd.DataFrame:
    """One open-play shot per finished match, dated at its kickoff; *penalties* = (store name, club name, gw, xg)."""
    bootstrap, batch = league()
    rows, kickoff = [], {}
    names = {t["id"]: zonal._team_to_store_name(t) for t in bootstrap["teams"]}
    for gw, data in batch.gameweeks.items():
        for f in data.fixtures:
            if f.get("team_h_score") is None:
                continue
            kickoff.setdefault(gw, f["kickoff_time"])
            if gw == drop_matches_of:
                drop_matches_of = None                 # one finished match of that week is missing
                continue
            rows.append({"match_id": f["id"], "date": f["kickoff_time"], "shooting_team": names[f["team_h"]],
                         "conceding_team": names[f["team_a"]], "player": "Somebody Else", "x": 0.9, "y": 0.5,
                         "xg": 0.1, "situation": None})
    for player, club, gw, xg in penalties:
        match = next(r for r in rows if zonal_week(bootstrap, r["date"]) == gw)
        rows.append(dict(match, player=player, shooting_team=club, xg=xg, situation=zw.PENALTY_SITUATION))
    return pd.DataFrame(rows).assign(season=zw.CURRENT_SEASON)


def zonal_week(bootstrap, date):
    return zw._gw_of_date(date, zw.gw_events_of(bootstrap))


def club_name(element):
    bootstrap, _ = served()
    return zonal._team_to_store_name(next(t for t in bootstrap["teams"] if t["id"] == element["team"]))


def use(monkeypatch, frame):
    monkeypatch.setattr(zw, "_load_shots", lambda _s: frame)


def call(metric=NPXG, window=None, **extra):
    args = {"metric": v(metric, "npxG"), "top_n": v(20, "20"), **extra}
    if window:
        args["match_set"] = [{"pred": "gw", "value": window, "quote": f"GW{window}"}]
    return args


def block_of(server, monkeypatch, args, question="Top 20 npxG", locale="en"):
    script = Script(calls(("query", args)))
    body = ask(server, monkeypatch, question, script, locale=locale)
    assert script.extra == 0
    return body["query"]


def values(block):
    column = len(block["table"]["columns"]) - 1
    headers = [c["header"] for c in block["table"]["columns"]]
    column = next(i for i, h in enumerate(headers) if "xG" in h)
    return {row[0]: float(row[column]) for row in block["table"]["rows"]}


def test_a_penalty_comes_out_of_that_players_xg_and_nobody_elses(server, monkeypatch):
    player, gw, xg = taker_and_week()
    use(monkeypatch, shot_store())
    before = values(block_of(server, monkeypatch, call(window=gw), f"Top 20 npxG GW{gw}"))
    use(monkeypatch, shot_store([(player["web_name"], club_name(player), gw, 0.3)]))
    block = block_of(server, monkeypatch, call(window=gw), f"Top 20 npxG GW{gw}")
    after = values(block)
    assert block["state"] == "complete", block["message"]
    assert before[player["web_name"]] == pytest.approx(xg, abs=0.005)
    assert after.get(player["web_name"], 0.0) == pytest.approx(max(xg - 0.3, 0), abs=0.005) or \
        player["web_name"] not in after
    for name, value in after.items():
        if name != player["web_name"] and name in before:
            assert value == pytest.approx(before[name])


def test_it_never_goes_below_zero(server, monkeypatch):
    player, gw, xg = taker_and_week()
    use(monkeypatch, shot_store([(player["web_name"], club_name(player), gw, xg + 5)]))
    shown = values(block_of(server, monkeypatch, call(window=gw), f"Top 20 npxG GW{gw}"))
    assert all(value >= 0 for value in shown.values()) and shown.get(player["web_name"], 0.0) == 0.0


@pytest.mark.parametrize("locale,line,note", [
    ("es", "Penaltis restados según el almacén de tiros (hasta J", "son dos modelos"),
    ("en", "Penalties subtracted from the shot store (to GW", "two models"),
])
def test_the_reading_line_names_the_second_source_and_how_far_it_reaches(server, monkeypatch, locale, line, note):
    use(monkeypatch, shot_store())
    block = block_of(server, monkeypatch, call(), locale=locale)
    assert block["state"] == "complete", block["message"]
    assert line in block["reading"]["text"]
    assert any(note in n for n in block["notes"])


def test_a_window_the_store_does_not_cover_is_unavailable_and_names_the_gameweek(server, monkeypatch):
    use(monkeypatch, shot_store(drop_matches_of=3))
    block = block_of(server, monkeypatch, call())
    assert (block["state"], block["reason"], block["table"]) == ("data_unavailable", "penalties_not_covered", None)
    assert "GW3" in block["message"] and "GW2" not in block["message"]


def test_a_window_the_store_does_cover_still_answers(server, monkeypatch):
    use(monkeypatch, shot_store(drop_matches_of=3))
    assert block_of(server, monkeypatch, call(window=2), "Top 20 npxG GW2")["state"] == "complete"


def test_without_a_store_there_is_no_npxg_but_xg_still_answers(server, monkeypatch):
    monkeypatch.setattr(zw, "_load_shots", lambda _s: None)
    assert block_of(server, monkeypatch, call())["reason"] == "zones_unavailable"
    assert block_of(server, monkeypatch, call("expected_goals"), "Top 20 xG")["state"] == "complete"


def test_an_unmatched_penalty_leaves_out_only_who_could_have_taken_it(server, monkeypatch):
    player, gw, xg = taker_and_week()
    use(monkeypatch, shot_store([("No Such Player", club_name(player), gw, 0.5)]))
    block = block_of(server, monkeypatch, call(window=gw), f"Top 20 npxG GW{gw}")
    assert block["state"] == "complete", block["message"]
    assert player["web_name"] not in values(block)              # his week's xG could hold that penalty
    bootstrap, batch = league()
    could = {i for i, row in batch.gameweeks[gw].rows.items() if row["expected_goals"] >= 0.4
             and next(e for e in bootstrap["elements"] if e["id"] == i)["team"] == player["team"]}
    assert any(f"Left out: {len(could)} player(s)" in n for n in block["notes"])
    assert values(block)                                        # everyone else is still ranked


def test_per_90_works_and_keeps_the_rate_floor(server, monkeypatch):
    use(monkeypatch, shot_store())
    block = block_of(server, monkeypatch, call(operator=v("per_90", "per 90")), "Top 20 npxG per 90")
    assert block["state"] == "complete", block["message"]
    assert any(p["kind"] == "floor" for p in block["reading"]["parts"])


def test_the_wire_offers_the_metric():
    assert NPXG in query_tool.QUERY_PARAMETERS["properties"]["metric"]["properties"]["value"]["enum"]
