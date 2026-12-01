"""``select_matches``: the ONLY match selector (composable answers, PR 1). Every grain filters by its result.

It starts from the matches the calendar expects (FPL fixtures), never from what a data source happens to hold.
A match whose score is not in yet is ``pending``: it is returned apart (``Selected.pending``), never counted and
never turned into zeros, and it never takes a ``last_matches`` slot.

The order of a match set's filters is fixed, so the reading line can say it:

    1. the window                (gameweeks / dates; ``pending`` matches split off here)
    2. last_matches, of=all      (each subject club's last n finished matches)
    3. opponent (OR) · group · venue · result · player conditions   (AND)
    4. last_matches, of=filtered (the last n of what is left)

Rows are one per club per fixture (team-match grain). With no subject club every club's rows are kept (a
ranking); a player condition keeps his club's rows, from the day he joined (as the v1 engine does).

PR 3 makes the v1 engine call this function; until then ``tests/test_composable_reuse.py`` holds the two to the
same matches.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Iterable, Mapping, Protocol, Sequence

from fpl_player_registry import RANK_AUTO_RESOLVE_MAX, resolve_player_candidates

from fpl_grounded_assistant.query_spec import QuerySpecError, parse_date
from fpl_grounded_assistant.query_spec_v2 import MatchSet, Selection
from fpl_grounded_assistant.team_fixture_calendar import _resolve_team_result

FINISHED = "finished"
PENDING = "pending"
PLAYED_MINUTES = 60


@dataclass(frozen=True)
class TeamMatch:
    fixture_id: int
    gameweek: int
    kickoff: str
    team: int
    opponent: int
    home: bool
    goals_for: int | None          # None while pending
    goals_against: int | None
    status: str                    # finished | pending

    @property
    def result(self) -> str | None:
        if self.goals_for is None or self.goals_against is None:
            return None
        if self.goals_for > self.goals_against:
            return "win"
        return "draw" if self.goals_for == self.goals_against else "loss"


@dataclass(frozen=True)
class Selected:
    """Finished matches in the set (counted), pending matches in its window (shown, never counted), and what could
    not run (each id has a reading-line part)."""

    matches: tuple[TeamMatch, ...]
    pending: tuple[TeamMatch, ...] = ()
    not_executable: tuple[str, ...] = ()
    gameweeks: tuple[int, ...] = ()
    #: last_matches of=all: the gameweeks of those last n, before the other filters (the reading line names them).
    last_gameweeks: tuple[int, ...] = ()
    #: Finished matches a player condition could not judge (the minutes source answered None). Never counted either
    #: way; a card names them as missing. With ``last_matches`` of=all each keeps its slot in the window; with
    #: of=filtered it takes none, the selection reaches back, and every one skipped inside that span is here.
    unknown: tuple[TeamMatch, ...] = ()

    @property
    def fixture_ids(self) -> frozenset[int]:
        return frozenset(m.fixture_id for m in self.matches)

    @property
    def pending_fixture_ids(self) -> frozenset[int]:
        return frozenset(m.fixture_id for m in self.pending)


class MinutesSource(Protocol):
    """A player's minutes and start in one fixture. ``None``: not known (a source gap, not a zero)."""

    def minutes(self, element_id: int, fixture_id: int, gameweek: int) -> int | None: ...

    def started(self, element_id: int, fixture_id: int, gameweek: int) -> bool | None: ...


@dataclass
class Context:
    bootstrap: Mapping[str, Any]
    calendar: Sequence[Mapping[str, Any]]           # FPL fixture dicts: id, event, kickoff_time, team_h/a, scores
    minutes: MinutesSource | None = None
    _clubs: dict[str, int] = field(default_factory=dict)
    _players: dict[str, dict[str, Any]] = field(default_factory=dict)

    # -- names (the v1 engine's resolvers, so both name the same club and player) --------------------------

    def seed_player(self, written: str, element_id: int, team: int, joined: str = "") -> None:
        """A player the caller already resolved (the v1 engine, with its club hint): used as is."""
        self._players[written] = {"id": int(element_id), "team": int(team), "joined": str(joined or "")[:10]}

    def club_id(self, written: str) -> int:
        if written not in self._clubs:
            outcome = _resolve_team_result(written, dict(self.bootstrap))
            if outcome["status"] != "ok":
                raise QuerySpecError(f"club_{outcome['status']}", "selection.club")
            self._clubs[written] = int(outcome["team_data"]["id"])
        return self._clubs[written]

    def player(self, written: str) -> dict[str, Any]:
        if written not in self._players:
            elements = list(self.bootstrap.get("elements") or [])
            found = resolve_player_candidates(written, elements, self.bootstrap.get("teams") or [],
                                              allow_substring=False)
            match = found.player
            if match is None or match.rank > RANK_AUTO_RESOLVE_MAX:
                raise QuerySpecError(f"player_{'not_found' if not found.matches else 'ambiguous'}",
                                     "selection.player")
            element = next(e for e in elements if int(e["id"]) == match.record.id)
            self._players[written] = {"id": int(element["id"]), "team": int(element["team"]),
                                      "joined": str(element.get("team_join_date") or "")[:10]}
        return self._players[written]


class BatchMinutes:
    """The v1 engine's per-GW batch as a :class:`MinutesSource` (``fixture_minutes``; ``starts`` per GW row)."""

    def __init__(self, batch: Any) -> None:
        self.batch = batch

    def minutes(self, element_id: int, fixture_id: int, gameweek: int) -> int | None:
        data = self.batch.gameweeks.get(gameweek)
        if data is None or "minutes" in getattr(self.batch, "bad_metrics", ()):
            return None                                  # not loaded, or the batch's minutes failed its sum check
        return int(data.fixture_minutes.get(element_id, {}).get(fixture_id, 0))

    def started(self, element_id: int, fixture_id: int, gameweek: int) -> bool | None:
        data = self.batch.gameweeks.get(gameweek)
        if data is None:
            return None
        per = data.fixture_minutes.get(element_id, {})
        if len([f for f, m in per.items() if m]) > 1:
            return None                                  # a double gameweek's starts are not per fixture
        row = data.rows.get(element_id)
        return bool(row and row.get("starts")) and bool(per.get(fixture_id))


def calendar_from_batch(batch: Any) -> list[dict[str, Any]]:
    return [dict(fx, event=fx.get("event", gw)) for gw, data in sorted(batch.gameweeks.items())
            for fx in data.fixtures]


# --------------------------------------------------------------------------------------------------- the rows

def is_pending_fixture(fx: Mapping[str, Any]) -> bool:
    """THE rule for "not played yet" (task W bug 1, fixed once for every surface): no score, or FPL says the match
    is not finished (``finished`` / ``finished_provisional`` both false, when the keys are there). Such a match is
    never a zero: every per-GW surface leaves it out or shows it as pending."""
    if fx.get("team_h_score") is None or fx.get("team_a_score") is None:
        return True
    if "finished" in fx or "finished_provisional" in fx:
        return not (fx.get("finished") or fx.get("finished_provisional"))
    return False


def _rows(calendar: Iterable[Mapping[str, Any]]) -> list[TeamMatch]:
    rows = []
    for fx in calendar:
        if fx.get("event") is None:                       # postponed with no gameweek: never guessed
            continue
        hs, as_ = fx.get("team_h_score"), fx.get("team_a_score")
        status = PENDING if is_pending_fixture(fx) else FINISHED
        if status == PENDING:
            hs = as_ = None                               # a live score is not a result
        for home in (True, False):
            team, opp = (fx["team_h"], fx["team_a"]) if home else (fx["team_a"], fx["team_h"])
            gf, ga = (hs, as_) if home else (as_, hs)
            rows.append(TeamMatch(int(fx["id"]), int(fx["event"]), str(fx.get("kickoff_time") or ""), int(team),
                                  int(opp), home, None if gf is None else int(gf), None if ga is None else int(ga),
                                  status))
    rows.sort(key=lambda m: (m.kickoff, m.fixture_id, m.team))
    return rows


def _events(bootstrap: Mapping[str, Any]) -> list[Mapping[str, Any]]:
    return list(bootstrap.get("events") or [])


def _finished_gws(bootstrap: Mapping[str, Any]) -> tuple[int, ...]:
    return tuple(sorted(int(e["id"]) for e in _events(bootstrap) if e.get("finished")))


def _current_gw(bootstrap: Mapping[str, Any]) -> int | None:
    current = [int(e["id"]) for e in _events(bootstrap) if e.get("is_current")]
    return current[0] if current else None


def _in_window(ms: MatchSet, rows: list[TeamMatch], bootstrap: Mapping[str, Any]) -> tuple[list[TeamMatch],
                                                                                            tuple[int, ...]]:
    """The window's rows (finished and pending) and its gameweeks, as the v1 engine counts them: season, last_n
    and dates run over the FINISHED gameweeks; the in-progress gameweek adds only its unplayed matches, as pending
    (its played ones are not counted until it finishes). A gameweek asked by number is that gameweek."""
    w = ms.window
    finished = _finished_gws(bootstrap)
    current = _current_gw(bootstrap)
    if w.kind == "last_n":
        gws = finished[-w.value:]
    elif w.kind == "gw":
        gws = (w.value,)
    elif w.kind == "gw_range":
        gws = tuple(range(w.value[0], w.value[1] + 1))
    else:
        gws = finished
    chosen = [m for m in rows if m.gameweek in set(gws)]
    if w.kind not in ("gw", "gw_range") and current is not None and current not in finished:
        chosen += [m for m in rows if m.gameweek == current and m.status == PENDING]
    chosen.sort(key=lambda m: (m.kickoff, m.fixture_id, m.team))
    if w.kind == "since_date":
        if parse_date(w.value)[0] is None:
            raise ValueError("since_date has no year: assign it before selecting matches")
        chosen = [m for m in chosen if m.kickoff[:10] >= w.value]
        gws = tuple(sorted({m.gameweek for m in chosen}))
    elif w.kind == "date_range":
        chosen = [m for m in chosen if w.value[0] <= m.kickoff[:10] <= w.value[1]]
        gws = tuple(sorted({m.gameweek for m in chosen}))
    return chosen, tuple(gws)


def _last(rows: list[TeamMatch], n: int) -> list[TeamMatch]:
    """Each club's last *n* rows (rows are finished; a pending match never takes a slot)."""
    by_team: dict[int, list[TeamMatch]] = {}
    for m in rows:
        by_team.setdefault(m.team, []).append(m)
    keep = {m for team_rows in by_team.values() for m in team_rows[-n:]}
    return [m for m in rows if m in keep]


def _inside_span(unjudged: list[TeamMatch], chosen: list[TeamMatch], n: int) -> list[TeamMatch]:
    """The unknown matches «the last n that…» reached past, club by club: those no older than the club's oldest
    chosen match, or all of them when fewer than *n* could be chosen."""
    taken: dict[int, list[TeamMatch]] = {}
    for m in chosen:
        taken.setdefault(m.team, []).append(m)

    def reached(m: TeamMatch) -> bool:
        mine = taken.get(m.team, [])
        return len(mine) < n or (m.kickoff, m.fixture_id) > (mine[0].kickoff, mine[0].fixture_id)

    return [m for m in unjudged if reached(m)]


def table_today(calendar: Iterable[Mapping[str, Any]], teams: Iterable[Mapping[str, Any]]) -> list[int]:
    """The ids of *teams* (bootstrap team dicts) in table order: ``team_card.league_table``, the one builder."""
    from fpl_grounded_assistant.team_card import league_table  # noqa: PLC0415 -- team_card reads this module

    return [row["team_id"] for row in league_table(list(calendar), list(teams))]


def group_members(name: str, table: list[int]) -> frozenset[int]:
    n = len(table)
    picks = {"top6": table[:6], "bottom3": table[-3:], "top_half": table[: n // 2], "bottom_half": table[n // 2:]}
    return frozenset(picks[name])


# --------------------------------------------------------------------------------------------------- the selector

def select_matches(selection: Selection, ctx: Context, which: str = "match_set") -> Selected:
    """The team matches *selection* names (``which``: ``match_set`` or ``compare_to``)."""
    ms: MatchSet | None = getattr(selection, which)
    if ms is None:
        raise QuerySpecError("missing", f"selection.{which}")
    blocked = []
    if ms.group is not None and ms.group.basis != "table_today":
        blocked.append(f"group_basis_{ms.group.basis}")
    if ms.group is not None and ms.group.name == "promoted":
        blocked.append("group_promoted")
    if ms.players and ctx.minutes is None:
        # Played, absent and started all read minutes. With no source, unknown is not zero: «without him» would
        # keep every match and «with him» none.
        blocked.append("player_minutes_source")
    if blocked:
        return Selected((), (), tuple(blocked))

    rows = _rows(ctx.calendar)
    clubs = {ctx.club_id(c) for c in selection.subject.clubs}
    if clubs:
        rows = [m for m in rows if m.team in clubs]
    players = [(p, ctx.player(p.player)) for p in ms.players]
    for _, who in players:                                # his club's matches, from the day he joined
        rows = [m for m in rows if m.team == who["team"] and (not who["joined"] or m.kickoff[:10] >= who["joined"])]

    windowed, gameweeks = _in_window(ms, rows, ctx.bootstrap)
    done = [m for m in windowed if m.status == FINISHED]
    pending = [m for m in windowed if m.status == PENDING]

    last_gws: tuple[int, ...] = ()
    if ms.last_matches is not None and ms.last_matches.of == "all":
        done = _last(done, ms.last_matches.n)
        last_gws = tuple(sorted({m.gameweek for m in done}))

    members: frozenset[int] | None = None
    if ms.group is not None:                               # today's table: read once, the same for every row
        members = group_members(ms.group.name, table_today(ctx.calendar, ctx.bootstrap.get("teams") or []))

    def keep(m: TeamMatch, played: bool) -> bool | None:
        """Whether *m* is in the set; None when only the minutes could say and they are not known."""
        if ms.opponent and m.opponent not in {ctx.club_id(o) for o in ms.opponent}:
            return False
        if members is not None:
            if (m.opponent if ms.group.on == "opponent" else m.team) not in members:
                return False
        if ms.venue is not None and m.home != (ms.venue == "home"):
            return False
        if not played:
            return True                                    # result and minutes are unknown until it is played
        if ms.result is not None and m.result != ms.result:
            return False
        unknown = False
        for cond, who in players:
            minutes = ctx.minutes.minutes(who["id"], m.fixture_id, m.gameweek)
            if cond.condition == "started":
                held = ctx.minutes.started(who["id"], m.fixture_id, m.gameweek)
            elif minutes is None:
                held = None                                # unknown, never 0
            else:
                held = minutes >= PLAYED_MINUTES if cond.condition == "played_60" else minutes == 0
            if held is None:
                unknown = True
            elif not held:
                return False                               # one condition that fails settles it
        return None if unknown else True

    judged = [(m, keep(m, True)) for m in done]
    done = [m for m, held in judged if held]
    unjudged = [m for m, held in judged if held is None]
    pending = [m for m in pending if keep(m, False)]
    if ms.last_matches is not None and ms.last_matches.of == "filtered":
        done = _last(done, ms.last_matches.n)
        unjudged = _inside_span(unjudged, done, ms.last_matches.n)
    return Selected(tuple(done), tuple(pending), (), gameweeks, last_gws, tuple(unjudged))
