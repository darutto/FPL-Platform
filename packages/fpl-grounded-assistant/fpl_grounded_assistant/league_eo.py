"""Effective ownership (EO) of the user's own mini-league.

Pure compute plus a job service on the shared plumbing in ``near_rank_eo.JobService``
(the same limiter, circuit breaker, queue, single-flight and negative cache as the
near-rank tier). No tool wiring and no network at import: the fetch is injected.

Which league
------------
Only a private classic mini-league the user belongs to: ``leagues.classic[]`` of
``entry/{id}/`` with ``league_type == "x"`` and ``scoring == "c"``. System leagues
(overall, country, club) are out: they are huge and the global tiers cover them.
The membership list is cached per user (1 h) and checked on EVERY call, so nobody
can ask for a league they are not in.

Sample or full
--------------
The size is ``rank_count`` from that league list, known before any standings call.
* 3..100 members: every member's picks are read (``exact``).
* 101..2,000 members: 100 members spread evenly over the table (``approx``).
* fewer than 3 or more than 2,000: ``league_too_small`` / ``league_too_large``.
Members without picks for the gameweek (they joined later) are left out and
``n_sampled`` says how many were read. EVERY member counts, the user included,
so the result is "the league's EO" and one cached result serves all its members.

Cost: 1 league-list request + ceil(N/50) standings pages (only those needed) + one
picks call per member read; a 12-member league is ~14 requests, 100 members ~103.

Privacy: aggregates only; no manager name or id is kept. The league name shown is
the user's own league's.
"""
from __future__ import annotations

import unicodedata
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from typing import Any

from .near_rank_eo import (
    BASE,
    PAGE_SIZE,
    JobService,
    Unavailable,
    _Api,
    compact_picks,
    compute_eo,
)

MIN_MEMBERS = 3
MAX_EXACT = 100
MAX_MEMBERS = 2_000
SAMPLE_N = 100
LEAGUES_TTL_S = 3600.0
MIN_SAMPLES = 3


def private_leagues(entry_body: dict[str, Any]) -> list[dict[str, Any]]:
    """The user's private classic mini-leagues: ``[{id, name, size}]`` (largest last)."""
    out = []
    for league in ((entry_body.get("leagues") or {}).get("classic")) or []:
        if league.get("league_type") == "x" and league.get("scoring") == "c" and league.get("id"):
            size = league.get("rank_count")
            out.append({"id": int(league["id"]), "name": str(league.get("name") or ""),
                        "size": int(size) if isinstance(size, int) else 0})
    return sorted(out, key=lambda lg: (lg["size"], lg["id"]))


def _fold(text: str) -> str:
    return " ".join(unicodedata.normalize("NFKD", text or "").encode("ascii", "ignore").decode().casefold().split())


def resolve_league(leagues: list[dict[str, Any]], league_id: int | None,
                   league_name: str | None) -> tuple[dict[str, Any] | None, str | None]:
    """The user's league picked by name (wins when given: it is the user's latest words) or by id.

    Returns ``(league, None)`` or ``(None, reason)`` with reason ``not_a_member`` (an id that is not
    one of the user's leagues), ``league_not_found`` or ``league_ambiguous`` (a name).
    """
    wanted = _fold(league_name or "")
    if wanted:
        exact = [lg for lg in leagues if _fold(lg["name"]) == wanted]
        found = exact or [lg for lg in leagues if wanted in _fold(lg["name"])]
        if len(found) == 1:
            return found[0], None
        return None, "league_ambiguous" if found else "league_not_found"
    if league_id is not None:
        league = next((lg for lg in leagues if lg["id"] == league_id), None)
        return (league, None) if league else (None, "not_a_member")
    return None, None


def check_size(size: int) -> str | None:
    """The unavailable reason for a league of *size* members, or None when it can be read."""
    if size < MIN_MEMBERS:
        return "league_too_small"
    if size > MAX_MEMBERS:
        return "league_too_large"
    return None


def standings_url(league_id: int, page: int) -> str:
    return f"{BASE}/leagues-classic/{league_id}/standings/?page_standings={page}"


def public_league_meta(league_id: int, api: _Api) -> dict[str, Any]:
    """``{id, name, size}`` of a league that no membership list gave us, from its standings.

    The standings carry no member count, so the size is found by looking for the last page: one request
    for a league of up to 50, at most 8 otherwise. Only private classic leagues are read.
    """
    def page(number: int) -> tuple[dict[str, Any], int, bool]:
        body = api.get(standings_url(league_id, number))
        if body is None:
            raise Unavailable("league_not_found" if number == 1 else "standings_unavailable")
        table = body.get("standings") or {}
        return body, len(table.get("results") or []), bool(table.get("has_next"))

    body, rows, more = page(1)
    info = body.get("league") or {}
    if info.get("league_type") != "x" or info.get("scoring") != "c":
        raise Unavailable("league_not_private")
    size = rows
    if more:
        last_possible = -(-MAX_MEMBERS // PAGE_SIZE)
        _, rows, more = page(last_possible)
        if rows and more:
            raise Unavailable("league_too_large")
        number, low, high = last_possible, 2, last_possible - 1  # the last page with rows, when not this one
        while not rows or more:
            if low > high:
                raise Unavailable("standings_unavailable")
            number = (low + high) // 2
            _, rows, more = page(number)
            if rows and more:
                low = number + 1
            elif not rows:
                high = number - 1
        size = (number - 1) * PAGE_SIZE + rows
    reason = check_size(size)
    if reason:
        raise Unavailable(reason)
    return {"id": int(league_id), "name": str(info.get("name") or ""), "size": size}


def league_positions(size: int) -> list[int]:
    """The table positions (1-based) whose picks are read: all of them up to MAX_EXACT,
    else SAMPLE_N spread evenly over the table."""
    if size <= MAX_EXACT:
        return list(range(1, size + 1))
    return [min(size, int((k + 0.5) * size / SAMPLE_N) + 1) for k in range(SAMPLE_N)]


def compute_league_eo(league: dict[str, Any], season: str, gw: int, api: _Api, *, workers: int = 4,
                      now: datetime | None = None) -> dict[str, Any]:
    """Run one league compute. Raises ``Unavailable`` for every API problem."""
    size = league["size"]
    reason = check_size(size)
    if reason:
        raise Unavailable(reason)
    positions = league_positions(size)

    entries: list[int] = []
    for page in sorted({(p - 1) // PAGE_SIZE + 1 for p in positions}):
        body = api.get(standings_url(league["id"], page))
        rows = ((body or {}).get("standings") or {}).get("results") or []
        for position in positions:
            if (position - 1) // PAGE_SIZE + 1 == page and (position - 1) % PAGE_SIZE < len(rows):
                entry = rows[(position - 1) % PAGE_SIZE].get("entry")
                if entry:
                    entries.append(int(entry))
    if not entries:
        raise Unavailable("standings_unavailable")

    def fetch_picks(entry: int) -> dict[str, Any] | None:
        body = api.get(f"{BASE}/entry/{entry}/event/{gw}/picks/")
        return compact_picks(body) if body else None

    if workers > 1:
        with ThreadPoolExecutor(max_workers=workers) as pool:
            fetched = list(pool.map(fetch_picks, entries))
    else:
        fetched = [fetch_picks(e) for e in entries]
    samples = [s for s in fetched if s]
    if len(samples) < MIN_SAMPLES:
        raise Unavailable("too_few_samples")

    exact = size <= MAX_EXACT
    return {
        "schema_version": 1, "season": season, "gw": gw, "tier": "league", "basis": "locked",
        "league_id": league["id"], "league_name": league["name"], "league_size": size,
        "exact": exact, "approx": not exact,
        "n_sampled": len(samples), "n_target": len(entries),
        "label": f"exact, n={len(samples)}" if exact else f"approx., n={len(samples)} of {size}",
        "sampled_at": (now or datetime.now(timezone.utc)).isoformat(timespec="seconds"),
        **compute_eo(samples),
    }


class LeagueEOService(JobService):
    """``status(season, gw, entry_id, league_id)`` -> ready | computing | unavailable.

    With ``league_id=None`` it answers the picker: ``ready`` with ``data["leagues"]``
    (the user's private leagues), so the assistant can ask which one.
    """

    thread_prefix = "league-eo"

    def status(self, season: str, gw: int, entry_id: int, league_id: int | None = None, *,
               league_name: str | None = None, valid_until: float | None = None) -> dict[str, Any]:
        leagues_key = ("leagues", entry_id)
        listed = self._peek(leagues_key)
        if listed is None:
            return self._lookup_or_start(
                leagues_key, self._leagues_work(season, gw, entry_id, league_id, league_name, valid_until),
                None, ttl=LEAGUES_TTL_S)
        if listed["status"] != "ready":
            return listed
        leagues = listed["data"]["leagues"]
        if league_id is None and not league_name:
            return listed
        league, why = resolve_league(leagues, league_id, league_name)  # checked on every call
        if league is None:
            return {"status": "unavailable", "reason": why}
        reason = check_size(league["size"])
        if reason:
            return {"status": "unavailable", "reason": reason}
        return self._lookup_or_start(("league", season, gw, league["id"]),
                                     self._league_work(league, season, gw), valid_until)

    def public_status(self, season: str, gw: int, league_id: int, *,
                      valid_until: float | None = None) -> dict[str, Any]:
        """A league asked for by id, with no membership list (the caller decides that this is allowed).

        Same cache key as a member's request, so one computed result serves both."""
        def work(api: _Api) -> dict[str, Any]:
            return compute_league_eo(public_league_meta(league_id, api), season, gw, api, workers=self._workers)

        return self._lookup_or_start(("league", season, gw, int(league_id)), work, valid_until)

    def cached_leagues(self, entry_id: int) -> list[dict[str, Any]] | None:
        """The user's private leagues if their list is already cached (no request, never starts a job), else None."""
        listed = self._peek(("leagues", entry_id))
        if listed is None or listed.get("status") != "ready":
            return None
        return list(listed["data"]["leagues"])

    def _league_work(self, league: dict[str, Any], season: str, gw: int):
        def work(api: _Api) -> dict[str, Any]:
            return compute_league_eo(league, season, gw, api, workers=self._workers)
        return work

    def _leagues_work(self, season: str, gw: int, entry_id: int, league_id: int | None,
                      league_name: str | None, valid_until: float | None):
        """List the user's leagues (1 request); if a league was asked for, compute it in the same job
        so the user waits once, not twice."""
        def work(api: _Api) -> dict[str, Any]:
            body = api.get(f"{BASE}/entry/{entry_id}/")
            if not body:
                raise Unavailable("entry_unavailable")
            leagues = private_leagues(body)
            league = resolve_league(leagues, league_id, league_name)[0]
            key = ("league", season, gw, league["id"]) if league else None
            if league and check_size(league["size"]) is None and self._peek(key) is None and self._claim(key):
                try:
                    result, expires = self._outcome(self._league_work(league, season, gw), valid_until)
                    self._store(key, result, expires)
                finally:
                    self._release(key)
            return {"leagues": leagues}
        return work
