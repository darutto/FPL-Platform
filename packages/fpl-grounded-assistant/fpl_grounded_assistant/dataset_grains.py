"""Data by grain (composable answers, PR 1): row types, and the coverage each source states per match.

Every grain filters by :func:`match_selection.select_matches`; none selects its own matches.

    grain         row                                                  source
    team_match    TeamMatch (match_selection)                          FPL fixtures + per-GW batch
    player_match  PlayerMatchRow                                       per-GW batch            (declared)
    shot          ShotRow                                              StrikerAPI store
    fixture       FixtureRow (future matches)                          calendar builder        (declared)
    snapshot      SnapshotRow (today's value)                          bootstrap               (declared)

Coverage, per fixture and source:

    covered          the source has the match (rows exist)
    confirmed_zero   the source has the match and it holds no rows (needs the store manifest: PR 2)
    missing          a finished match the source lacks; drawn as missing and named, NEVER as zero
    pending          not played yet; neither covered nor missing

Coverage is never inferred from the scoreline (a 0–0 can have shots, an own goal is not a shot) and never from
the shot rows: it is read from the store's match manifest (``fpl_tactical.strikerapi_manifest``, the pointer's
``matches``). :func:`store_shot_source` joins the store's rows to FPL fixture ids through that manifest; a store
without a manifest covers nothing (every finished match ``missing``) until the backfill writes one.
"""
from __future__ import annotations

from dataclasses import dataclass, fields
from typing import Any, Iterable, Mapping, Protocol

from fpl_grounded_assistant.match_selection import FINISHED, Selected, TeamMatch
from fpl_grounded_assistant.query_spec_v2 import Events

COVERED = "covered"
CONFIRMED_ZERO = "confirmed_zero"
MISSING = "missing"
PENDING = "pending"
COVERAGE_STATES = (COVERED, CONFIRMED_ZERO, MISSING, PENDING)


@dataclass(frozen=True)
class PlayerMatchRow:
    fixture_id: int
    gameweek: int
    element_id: int
    team: int
    minutes: int
    starts: int
    stats: Mapping[str, float]      # additive stats; a double gameweek follows the engine's DGW rule
    status: str = "finished"        # finished | pending (a pending match has no stats, never zeros)


@dataclass(frozen=True)
class ShotRow:
    fixture_id: int
    team: int                       # the shooting club (FPL id)
    x: float
    y: float
    xg: float
    outcome: str                    # goal | on_target | off_target | blocked
    body_part: str                  # head | left_foot | right_foot | other
    penalty: bool
    minute: int | None
    shooter: str


@dataclass(frozen=True)
class FixtureRow:
    fixture_id: int
    gameweek: int
    team: int
    opponent: int
    home: bool
    difficulty_band: str


@dataclass(frozen=True)
class SnapshotRow:
    element_id: int
    metric: str
    value: float


GRAIN_FIELDS: Mapping[str, frozenset[str]] = {
    "team_match": frozenset(f.name for f in fields(TeamMatch)),
    "player_match": frozenset(f.name for f in fields(PlayerMatchRow)),
    "shot": frozenset(f.name for f in fields(ShotRow)) | {"side"},
    "fixture": frozenset(f.name for f in fields(FixtureRow)),
    "snapshot": frozenset(f.name for f in fields(SnapshotRow)),
}


class ShotSource(Protocol):
    def rows(self) -> Iterable[ShotRow]:
        """Shots already joined to FPL fixture ids (rows of unmapped matches are left out)."""
        ...

    def manifest(self) -> Mapping[int, Mapping[int, int]] | None:
        """{fixture_id: {team_id: shots}} for every ingested final match (zero allowed); None = no manifest."""
        ...


_OUTCOME = {"Goal": "goal", "Saved Shot": "on_target", "Missed Shot": "off_target", "Shot On Post": "off_target",
            "Blocked Shot": "blocked"}
_BODY = {"Left Foot": "left_foot", "Right Foot": "right_foot"}
_PENALTY = "Penalty"


class StoreShots:
    """The owned shot store as a :class:`ShotSource`: rows and coverage both through the pointer's manifest."""

    def __init__(self, shots: Any, pointer: Mapping[str, Any] | None, team_ids: Mapping[str, int]) -> None:
        self._shots = shots
        self._ids = {str(name).casefold(): int(i) for name, i in team_ids.items()}
        entries = (pointer or {}).get("matches")
        self._entries = None if entries is None else [e for e in entries if e.get("fixture_id") is not None]

    def _team(self, name: Any) -> int | None:
        return self._ids.get(str(name).casefold())

    def manifest(self) -> Mapping[int, Mapping[int, int]] | None:
        if self._entries is None:
            return None
        out: dict[int, dict[int, int]] = {}
        for e in self._entries:
            home, away = self._team(e["home"]), self._team(e["away"])
            if home is None or away is None or not e.get("final"):
                continue                                   # a club we cannot name, or not final: not vouched for
            out[int(e["fixture_id"])] = {home: int(e["shots_home"]), away: int(e["shots_away"])}
        return out

    def rows(self) -> Iterable[ShotRow]:
        if self._entries is None or self._shots is None:
            return []
        fixture_of = {int(e["match_id"]): int(e["fixture_id"]) for e in self._entries}
        out = []
        for r in self._shots.itertuples(index=False):
            fixture_id, team = fixture_of.get(int(r.match_id)), self._team(r.shooting_team)
            if fixture_id is None or team is None:
                continue
            minute = getattr(r, "minute", None)
            out.append(ShotRow(fixture_id, team, float(r.x), float(r.y), float(r.xg),
                               _OUTCOME.get(r.result, "off_target"), _BODY.get(r.shot_type, "other"),
                               r.situation == _PENALTY, None if minute is None or minute != minute else int(minute),
                               str(r.player)))
        return out


def store_shot_source(shots: Any, pointer: Mapping[str, Any] | None, team_ids: Mapping[str, int]) -> StoreShots:
    """*shots*: the store's rows; *pointer*: its ``_tactical_latest.json``; *team_ids*: store club name -> FPL id."""
    return StoreShots(shots, pointer, team_ids)


@dataclass(frozen=True)
class Dataset:
    grain: str
    rows: tuple
    coverage: Mapping[int, str]     # fixture_id -> covered | confirmed_zero | missing | pending

    @property
    def fixture_ids(self) -> frozenset[int]:
        """The finished matches this dataset stands on (covered, confirmed zero or missing)."""
        return frozenset(f for f, state in self.coverage.items() if state != PENDING)

    def in_state(self, state: str) -> tuple[int, ...]:
        return tuple(sorted(f for f, s in self.coverage.items() if s == state))


def team_match_dataset(selected: Selected) -> Dataset:
    """FPL is the calendar's own source: a finished match is covered, a pending one is pending."""
    coverage = {m.fixture_id: COVERED for m in selected.matches}
    coverage.update({m.fixture_id: PENDING for m in selected.pending if m.fixture_id not in coverage})
    return Dataset("team_match", selected.matches, coverage)


def _keeps(row: ShotRow, events: Events | None) -> bool:
    if events is None:
        return True
    if events.outcome and row.outcome not in events.outcome:
        return False
    if events.body_part and row.body_part not in events.body_part:
        return False
    if events.penalty is not None and row.penalty != events.penalty:
        return False
    if events.minute_range is not None and (row.minute is None
                                            or not events.minute_range[0] <= row.minute <= events.minute_range[1]):
        return False
    if events.xg_range is not None and not events.xg_range[0] <= row.xg <= events.xg_range[1]:
        return False
    if events.shooter is not None and row.shooter.casefold() != events.shooter.casefold():
        return False
    return True


def shot_dataset(selected: Selected, source: ShotSource, side: str | None = None,
                 events: Events | None = None) -> Dataset:
    """The shots of the selected matches only, for (default) or against each match's club, then the events.

    Coverage comes from the manifest alone, per match on the side asked, before the events filter: «solo los
    goles» in a covered match with no goal is an empty covered match, not a missing one. No manifest, or a match
    the manifest does not list, is ``missing``.
    """
    side = side or "for"
    wanted: dict[int, set[int]] = {}
    for m in selected.matches:
        wanted.setdefault(m.fixture_id, set()).add(m.team if side == "for" else m.opponent)
    manifest = source.manifest()
    by_fixture: dict[int, list[ShotRow]] = {}
    for row in source.rows():
        if row.fixture_id in wanted and row.team in wanted[row.fixture_id]:
            by_fixture.setdefault(row.fixture_id, []).append(row)

    coverage: dict[int, str] = {}
    for fixture_id, teams in wanted.items():
        listed = (manifest or {}).get(fixture_id)
        counts = [listed.get(t) for t in teams] if listed is not None else [None]
        if any(c is None for c in counts):
            coverage[fixture_id] = MISSING
        elif sum(counts) > 0:
            coverage[fixture_id] = COVERED
        else:
            coverage[fixture_id] = CONFIRMED_ZERO
    for m in selected.pending:
        coverage.setdefault(m.fixture_id, PENDING)

    rows = tuple(r for f in sorted(by_fixture) for r in by_fixture[f] if _keeps(r, events))
    return Dataset("shot", rows, coverage)


def is_finished(match: TeamMatch) -> bool:
    return match.status == FINISHED
