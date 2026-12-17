"""League EO without a connected team: the league and gameweek read from the message (synthetic, no network)."""
from __future__ import annotations

from datetime import datetime, timezone

import pytest
from fastapi.testclient import TestClient

import fpl_server
from fpl_grounded_assistant import eo_poll, harness
from fpl_grounded_assistant import league_eo as core
from fpl_grounded_assistant import league_eo_ref as ref
from fpl_grounded_assistant import league_eo_tool as tool
from fpl_grounded_assistant import near_rank_eo as ne
from fpl_grounded_assistant.atomic_tool_cards import compose_league_eo_card
from fpl_grounded_assistant.orch_config import LEAGUE_EO_ENABLED_ENV

NOW = datetime(2026, 11, 22, tzinfo=timezone.utc)
BOOT = {
    "events": [{"id": 11, "deadline_time": "2026-11-20T10:00:00Z"},
               {"id": 12, "deadline_time": "2026-11-28T10:00:00Z"}],
    "teams": [{"id": 1, "short_name": "AAA"}],
    "elements": [{"id": 1, "web_name": "Alpha", "second_name": "Alphason", "team": 1}],
}
DATA = {"gw": 11, "league_id": 4242, "league_name": "Test Club", "league_size": 12, "exact": True,
        "approx": False, "n_sampled": 12, "label": "exact, n=12",
        "players": {"1": {"owned_pct": 90.0, "captain_pct": 50.0, "bench_pct": 0.0, "eo": 140.0}}}


class FakeService:
    def __init__(self, result=None, own=None):
        self.result = result or {"status": "ready", "data": DATA}
        self.own, self.public, self.member = own, [], []

    def public_status(self, season, gw, league_id, *, valid_until=None):
        self.public.append((gw, league_id))
        return self.result

    def status(self, season, gw, entry_id, league_id=None, *, league_name=None, valid_until=None):
        self.member.append((gw, league_id, league_name))
        return {"status": "computing", "eta_s": 30}

    def cached_leagues(self, entry_id):
        return self.own


@pytest.fixture(autouse=True)
def _env(monkeypatch):
    monkeypatch.setenv(LEAGUE_EO_ENABLED_ENV, "1")
    monkeypatch.setenv(ref.PUBLIC_LEAGUES_ENV, "4242:Test Club, bad, 7:")
    monkeypatch.delenv("FPL_LEAGUE_EO_OPEN_LINK", raising=False)
    monkeypatch.setattr(tool, "load_linked_squad", lambda b, gw: None)
    monkeypatch.setattr(tool, "_season", lambda b: "2026-27")
    yield
    tool.set_service(None)


def ask(question, team=None, service=None, **kwargs):
    service = service or FakeService()
    tool.set_service(service)
    boot = {**BOOT, "_question": question}
    if team:
        boot["_my_team_id"] = team
    return tool.get_league_eo(boot, now=NOW, **kwargs), service


@pytest.mark.parametrize("text,expected", [
    ("https://fantasy.premierleague.com/leagues/987654/standings/c", 987654),
    ("eo de fantasy.premierleague.com/leagues/987654/standings/c?x=1 en la fecha 11", 987654),
    ("https://fantasy.premierleague.com/leagues/987654/standings/h", None),
    ("eo de la liga 987654", 987654), ("league id: 987654", 987654), ("id de la liga 987654", 987654),
    ("987654", 987654),
    ("como esta el eo de la liga de test club al inicio de la fecha 12", None),
    ("EO de Alpha en mi liga", None), ("tengo 987654 puntos", None),
])
def test_parse_league_id(text, expected):
    assert ref.parse_league_id(text) == expected


@pytest.mark.parametrize("text,expected", [
    ("al inicio de la fecha 12", 12), ("EO GW11", 11), ("jornada 3", 3), ("gameweek 38", 38),
    ("fecha 39", None), ("fecha 11 y fecha 12", None), ("liga 987654", None),
])
def test_parse_gameweek(text, expected):
    assert ref.parse_gameweek(text) == expected


def test_a_configured_name_needs_no_team_and_the_card_has_no_you_columns():
    raw, svc = ask("como esta el eo de la liga de Test Club")
    assert svc.public == [(11, 4242)] and svc.member == []
    assert raw["status"] == "ok" and raw["no_team"] and not raw["squad_compared"]
    card = compose_league_eo_card(raw, "es")
    assert card is not None and "Tu diferencial" not in str(card.rows)
    chips = harness._eo_switch_chips("get_league_eo", raw, "es") or []
    assert all("puesto" not in c["label"] for c in chips)


def test_a_configured_link_works_and_an_unconfigured_one_is_gated():
    _, svc = ask("fantasy.premierleague.com/leagues/4242/standings/c")
    assert svc.public == [(11, 4242)]
    raw, svc = ask("fantasy.premierleague.com/leagues/987654/standings/c")
    assert raw["status"] == "no_team_connected" and svc.public == []


@pytest.mark.parametrize("value,expected", [(None, False), ("", False), ("0", False), ("off", False),
                                            ("1", True), ("true", True)])
def test_open_lookup_is_a_setting_that_is_off_by_default(monkeypatch, value, expected):
    if value is not None:
        monkeypatch.setenv("FPL_LEAGUE_EO_OPEN_LINK", value)
    assert ref.allowed_without_membership(987654) is expected


def test_open_lookup_reads_any_link_and_otherwise_asks_only_for_it(monkeypatch):
    monkeypatch.setenv("FPL_LEAGUE_EO_OPEN_LINK", "1")
    _, svc = ask("eo de la liga 987654")
    assert svc.public == [(11, 987654)]
    raw, svc = ask("eo de la liga de otros amigos", league_name="otros amigos")
    assert raw["stage"] == "need_league_link" and svc.public == [] and svc.member == []
    line = tool.stage_line(raw, "es")
    assert "\n" not in line and "enlace" in line and "equipo" not in line


def test_a_future_gameweek_says_when_it_opens_and_starts_nothing():
    raw, svc = ask("eo de la liga de test club al inicio de la fecha 12")
    assert raw["stage"] == "gw_not_open" and raw["opens_at"] == "2026-11-28 10:00 UTC"
    assert svc.public == [] and "2026-11-28 10:00 UTC" in tool.stage_line(raw, "en")


def test_computing_marker_carries_league_and_gameweek():
    raw, _ = ask("eo test club gw 11", service=FakeService({"status": "computing", "eta_s": 30}))
    marker = eo_poll.pending_marker("get_league_eo", raw)
    assert (marker["league_id"], marker["gw"]) == (4242, 11)


def test_the_users_own_league_of_that_name_comes_first():
    own = [{"id": 5, "name": "Test Club", "size": 10}]
    _, svc = ask("eo test club", team=555, service=FakeService(own=own), league_name="Test Club")
    assert svc.public == [] and svc.member


OWN = [{"id": 987654, "name": "Pals", "size": 10}, {"id": 5, "name": "Work", "size": 10}]


class Members(FakeService):
    """Answers a member request the way the real service does once the user's list is known."""

    def status(self, season, gw, entry_id, league_id=None, *, league_name=None, valid_until=None):
        self.member.append((gw, league_id, league_name))
        if league_id is None and not league_name:
            return {"status": "ready", "data": {"leagues": [self.own[-1]]}} if not self.picked else self.result
        if not core.resolve_league(self.own, league_id, league_name)[0]:
            return {"status": "unavailable", "reason": "not_a_member"}
        return {"status": "computing", "eta_s": 30}

    picked = False


def test_a_pasted_link_to_the_users_own_league_wins_over_the_stored_one():
    svc = Members(own=OWN)
    tool.set_service(svc)
    boot = {**BOOT, "_question": "eo de la liga 987654", "_my_team_id": 555, "_my_league_id": 5}
    raw = tool.get_league_eo(boot, league_name="Work", now=NOW)
    assert svc.member == [(11, 987654, None)] and raw["league_id"] == 987654 and svc.public == []


def test_a_pasted_link_that_is_not_theirs_never_answers_another_league():
    svc = Members(own=[OWN[1]])
    tool.set_service(svc)
    boot = {**BOOT, "_question": "eo de la liga 111222", "_my_team_id": 555, "_my_league_id": 5}
    raw = tool.get_league_eo(boot, now=NOW)
    assert raw == {"status": "unavailable", "reason": "not_a_member"}
    assert svc.member == [(11, 111222, None)]


def test_no_background_poll_while_a_pasted_leagues_membership_is_unknown():
    raw, _ = ask("eo de la liga 111222", team=555)
    assert raw["status"] == "computing" and eo_poll.pending_marker("get_league_eo", raw) is None


def test_the_poll_without_a_team():
    svc = FakeService()
    tool.set_service(svc)
    out = eo_poll.poll("get_league_eo", None, 4242, BOOT, "es", gw=11)
    assert out["status"] == "ready" and svc.public == [(11, 4242)]
    assert eo_poll.poll("get_league_eo", None, 987654, BOOT, "es")["status"] == "unavailable"


def test_the_route_requires_a_team_unless_a_league_is_named(monkeypatch):
    monkeypatch.delenv("FPL_INTERNAL_TOKEN", raising=False)
    monkeypatch.setattr(fpl_server, "_bootstrap", BOOT)
    monkeypatch.setattr(fpl_server.eo_poll, "poll", lambda *a: {"status": "computing"})
    client = TestClient(fpl_server.app)

    def code(body, user):
        return client.post("/eo/poll", json=body, headers={"X-User-Id": user}).status_code

    assert code({"tool": "get_near_rank_eo", "league_id": 4242}, "a") == 422
    assert code({"tool": "get_league_eo"}, "b") == 422
    assert code({"tool": "get_league_eo", "league_id": 4242, "gw": 11}, "c") == 200


# -- the size of a league nobody listed ---------------------------------------------------------

class Standings:
    def __init__(self, size, league_type="x"):
        self.size, self.league_type, self.urls = size, league_type, []

    def get(self, url):
        self.urls.append(url)
        page = int(url.rsplit("=", 1)[1])
        start, end = (page - 1) * 50, min(page * 50, self.size)
        return {"league": {"id": 4242, "name": "Test Club", "league_type": self.league_type, "scoring": "c"},
                "standings": {"has_next": end < self.size,
                              "results": [{"entry": i + 1} for i in range(start, end)]}}


@pytest.mark.parametrize("size", [3, 50, 51, 100, 101, 149, 150, 151, 977, 1950, 1951, 2000])
def test_public_league_size_is_found_in_few_requests(size):
    api = Standings(size)
    assert core.public_league_meta(4242, api) == {"id": 4242, "name": "Test Club", "size": size}
    assert len(api.urls) <= 8


@pytest.mark.parametrize("size,reason", [(2, "league_too_small"), (2001, "league_too_large"),
                                         (90000, "league_too_large")])
def test_public_league_out_of_range(size, reason):
    with pytest.raises(ne.Unavailable) as caught:
        core.public_league_meta(4242, Standings(size))
    assert caught.value.reason == reason


def test_system_and_unknown_leagues_are_refused():
    with pytest.raises(ne.Unavailable) as caught:
        core.public_league_meta(314, Standings(100, league_type="s"))
    assert caught.value.reason == "league_not_private"

    class Gone:
        def get(self, url):
            return None

    with pytest.raises(ne.Unavailable) as caught:
        core.public_league_meta(1000, Gone())
    assert caught.value.reason == "league_not_found"


def test_public_status_shares_the_member_cache_key():
    class Now:
        def submit(self, fn, *args):
            fn(*args)

    table = Standings(12)

    def fetch(url):
        if "picks" in url:
            return 200, {"picks": [{"element": 1, "multiplier": 2, "is_captain": True, "position": 1}]}, {}
        return 200, table.get(url), {}

    svc = core.LeagueEOService(fetch, executor=Now(), workers=1, limiter=ne.RateLimiter(0),
                               breaker=ne.CircuitBreaker())
    assert svc.public_status("2026-27", 11, 4242)["status"] == "computing"
    done = svc.public_status("2026-27", 11, 4242)
    assert done["status"] == "ready" and done["data"]["league_size"] == 12
    assert svc.peek_ready(("league", "2026-27", 11, 4242)) == done["data"]
