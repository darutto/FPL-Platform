"""``QuerySpec`` v2: one typed spec per analysis, in three sections (composable answers, PR 1: the contract).

    { v: 2,
      selection:    { subject, match_set, compare_to?, versus?, side?, events?, population[] },
      computation?: { metric, operator, metric_minus?, metric_plus?, area?, metrics?, split_by?, shape, order,
                      top_n },
      presentation: { template_hint?, extras[], reading: none | short } }

* **selection** says which matches and which events. ``match_set`` dimensions are ANDed; ``opponent`` is an OR
  list. ``population`` holds v1's row filters (position, price, club, ownership, set pieces, minutes).
* **computation** is v1's arithmetic, validated by v1's own parser. It is absent for a data-only view (a map).
* **presentation** never changes a number. Visual toggles are card state and never reach the spec.

Defaults that change numbers are explicit (``defaults_applied``) and always get a reading-line part:

    opponent stated, no window and no last_matches  -> last_matches {1, filtered}   (the last played meeting)
    last_matches without n                          -> n = 5                          («forma», «últimamente»)
    group without basis                             -> basis table_today
    no window                                       -> season

``to_dict()`` is the stated form plus ``defaults_applied`` (informational: the parser recomputes it), so
``parse_spec_v2(spec.to_dict()) == spec``. A v1 spec (``v`` absent or 1) parses through v1's ``parse_spec`` and
:func:`from_v1`. :func:`not_executable` says what a well-formed spec cannot run yet.

Nothing imports this module at runtime yet; :func:`composer_enabled` reads ``FPL_COMPOSER`` (default off).
"""
from __future__ import annotations

import os
from dataclasses import dataclass, field, replace
from typing import Any, Mapping

from fpl_grounded_assistant import query_catalogue as cat
from fpl_grounded_assistant.query_spec import (PLAYER_PREDICATES, WINDOW_PREDICATES, Filter, Predicate, QuerySpec,
                                               QuerySpecError, _int, _name, _number, parse_date, parse_spec)

SPEC_VERSION = 2
FLAG = "FPL_COMPOSER"

WINDOW_KINDS = ("season", "last_n", "gw", "gw_range", "since_date", "date_range")
LAST_OF = ("all", "filtered")
GROUP_NAMES = ("top6", "bottom3", "top_half", "bottom_half", "promoted")
GROUP_BASES = ("table_today", "table_before_match", "last_season_final")
GROUP_ON = ("opponent", "subject")
RESULTS = ("win", "draw", "loss")
VENUES = ("home", "away")
PLAYER_CONDITIONS = ("played_60", "absent", "started")
SUBJECT_KINDS = ("team", "player")
SIDES = ("for", "against")
SHOT_OUTCOMES = ("goal", "on_target", "off_target", "blocked")
BODY_PARTS = ("head", "left_foot", "right_foot", "other")
READINGS = ("none", "short")
#: A side-by-side card (shape comparison) compares along exactly one axis (C11b):
#:   compare_to  two match sets (v1's comparison)
#:   subjects    two or more clubs or players, the same matches
#:   metrics     the metric plus computation.metrics, the same subject and matches
#:   split_by    one metric split by a shot category (the shot store's rows)
COMPARISON_AXES = ("compare_to", "subjects", "metrics", "split_by")
SPLIT_BY = ("body_part", "outcome")
MAX_EXTRA_METRICS = 2
TEMPLATES = ("ranking", "comparison", "versus", "series", "map", "zone", "team_overview", "fixtures", "value")

#: Default ids -> the path they fill. Each one has a reading-line part (query_reading_v2 words).
DEFAULT_PATHS: Mapping[str, str] = {
    "opponent_last_meeting": "selection.match_set.last_matches",
    "form_last_5": "selection.match_set.last_matches.n",
    "group_basis_table_today": "selection.match_set.group.basis",
    "window_season": "selection.match_set.window",
}
FORM_N = 5

_V1_PLAYER = {"player_played_60": "played_60", "player_absent": "absent", "player_started": "started"}
_V2_PLAYER = {v: k for k, v in _V1_PLAYER.items()}


def composer_enabled() -> bool:
    return os.environ.get(FLAG, "").strip().lower() in ("1", "true", "on", "yes")


# --------------------------------------------------------------------------------------------------- the types

@dataclass(frozen=True)
class Window:
    kind: str
    value: Any = None          # None | int | (int, int) | "YYYY-MM-DD" / "MM-DD" | (date, date)

    def to_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {"kind": self.kind}
        if self.value is not None:
            out["value"] = list(self.value) if isinstance(self.value, tuple) else self.value
        return out


@dataclass(frozen=True)
class LastMatches:
    n: int
    of: str                    # all: the last n matches, then the other filters · filtered: filters, then last n


@dataclass(frozen=True)
class Group:
    name: str
    basis: str
    on: str = "opponent"


@dataclass(frozen=True)
class PlayerCondition:
    condition: str             # played_60 | absent | started
    player: str


@dataclass(frozen=True)
class MatchSet:
    window: Window = Window("season")
    last_matches: LastMatches | None = None
    opponent: tuple[str, ...] = ()
    group: Group | None = None
    venue: str | None = None
    result: str | None = None
    players: tuple[PlayerCondition, ...] = ()

    def to_dict(self, drop: frozenset[str] = frozenset()) -> dict[str, Any]:
        out: dict[str, Any] = {}
        if "window" not in drop:
            out["window"] = self.window.to_dict()
        if self.last_matches is not None and "last_matches" not in drop:
            last = {"n": self.last_matches.n, "of": self.last_matches.of}
            if "last_matches.n" in drop:
                last.pop("n")
            out["last_matches"] = last
        if self.opponent:
            out["opponent"] = list(self.opponent)
        if self.group is not None:
            group = {"name": self.group.name, "basis": self.group.basis, "on": self.group.on}
            if "group.basis" in drop:
                group.pop("basis")
            out["group"] = group
        if self.venue is not None:
            out["venue"] = self.venue
        if self.result is not None:
            out["result"] = self.result
        if self.players:
            out["players"] = [{"condition": p.condition, "player": p.player} for p in self.players]
        return out


@dataclass(frozen=True)
class Subject:
    kind: str = "team"
    clubs: tuple[str, ...] = ()
    players: tuple[str, ...] = ()
    positions: tuple[str, ...] = ()
    my_squad: bool = False


@dataclass(frozen=True)
class Events:
    """Shot-grain predicates. They never change which matches are selected, only which shots count."""

    zone: str | None = None
    outcome: tuple[str, ...] = ()
    body_part: tuple[str, ...] = ()
    penalty: bool | None = None
    minute_range: tuple[int, int] | None = None
    xg_range: tuple[float, float] | None = None
    shooter: str | None = None

    def to_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {}
        for key in ("zone", "penalty", "shooter"):
            if getattr(self, key) is not None:
                out[key] = getattr(self, key)
        for key in ("outcome", "body_part"):
            if getattr(self, key):
                out[key] = list(getattr(self, key))
        for key in ("minute_range", "xg_range"):
            if getattr(self, key) is not None:
                out[key] = list(getattr(self, key))
        return out


@dataclass(frozen=True)
class Selection:
    subject: Subject = Subject()
    match_set: MatchSet = MatchSet()
    compare_to: MatchSet | None = None
    versus: tuple[str, str] | None = None
    side: str | None = None
    events: Events | None = None
    population: tuple[Filter, ...] = ()


@dataclass(frozen=True)
class Computation:
    metric: str
    operator: str
    shape: str
    order: str
    top_n: int
    metric_minus: str | None = None
    metric_plus: str | None = None
    area: str | None = None
    metrics: tuple[str, ...] = ()                 # extra metrics side by side (shape comparison only)
    split_by: str | None = None                   # a shot category (shape comparison only)


@dataclass(frozen=True)
class Presentation:
    template_hint: str | None = None
    extras: tuple[str, ...] = ()
    reading: str = "none"


@dataclass(frozen=True)
class QuerySpecV2:
    selection: Selection
    computation: Computation | None
    presentation: Presentation = Presentation()
    defaults_applied: tuple[str, ...] = field(default=())

    def to_dict(self) -> dict[str, Any]:
        """The stated form (defaulted values left out) plus ``defaults_applied``."""
        drop = {DEFAULT_PATHS[d].removeprefix("selection.match_set.") for d in self.defaults_applied}
        if "opponent_last_meeting" in self.defaults_applied:
            drop.add("window")                       # the last meeting stands in for an unstated window
        drop = frozenset(drop)
        sel = self.selection
        subject = {"kind": sel.subject.kind, "clubs": list(sel.subject.clubs), "players": list(sel.subject.players),
                   "positions": list(sel.subject.positions), "my_squad": sel.subject.my_squad}
        selection: dict[str, Any] = {"subject": subject, "match_set": sel.match_set.to_dict(drop)}
        if sel.compare_to is not None:
            selection["compare_to"] = sel.compare_to.to_dict()
        if sel.versus is not None:
            selection["versus"] = list(sel.versus)
        if sel.side is not None:
            selection["side"] = sel.side
        if sel.events is not None:
            selection["events"] = sel.events.to_dict()
        if sel.population:
            selection["population"] = [f.to_dict() for f in sel.population]
        out: dict[str, Any] = {"v": SPEC_VERSION, "selection": selection}
        if self.computation is not None:
            c = self.computation
            comp: dict[str, Any] = {"metric": c.metric, "operator": c.operator, "shape": c.shape, "order": c.order,
                                    "top_n": c.top_n}
            for key in ("metric_minus", "metric_plus", "area"):
                if getattr(c, key) is not None:
                    comp[key] = getattr(c, key)
            if c.metrics:
                comp["metrics"] = list(c.metrics)
            if c.split_by is not None:
                comp["split_by"] = c.split_by
            out["computation"] = comp
        p = self.presentation
        pres: dict[str, Any] = {"extras": list(p.extras), "reading": p.reading}
        if p.template_hint is not None:
            pres["template_hint"] = p.template_hint
        out["presentation"] = pres
        if self.defaults_applied:
            out["defaults_applied"] = list(self.defaults_applied)
        return out


# ------------------------------------------------------------------------------------------------------ parsing

def _keys(raw: Any, allowed: set[str], path: str) -> Mapping[str, Any]:
    if not isinstance(raw, dict):
        raise QuerySpecError("bad_type", path)
    if set(raw) - allowed:
        raise QuerySpecError("unknown_key", path)
    for key, value in raw.items():
        if value is None:
            raise QuerySpecError("bad_type", f"{path}.{key}")
    return raw


def _choice(value: Any, allowed: tuple[str, ...], path: str) -> str:
    if not isinstance(value, str):
        raise QuerySpecError("bad_type", path)
    if value not in allowed:
        raise QuerySpecError("bad_value", path)
    return value


def _names(raw: Any, path: str) -> tuple[str, ...]:
    if not isinstance(raw, list):
        raise QuerySpecError("bad_type", path)
    names = [_name(v, path) for v in raw]
    if len({n.casefold() for n in names}) < len(names):
        raise QuerySpecError("conflict", path)
    return tuple(sorted(names, key=str.casefold))


def _date(value: Any, path: str) -> str:
    if not isinstance(value, str):
        raise QuerySpecError("bad_type", path)
    try:
        parse_date(value)
    except ValueError:
        raise QuerySpecError("bad_value", path) from None
    return value


def _window(raw: Any, path: str) -> Window:
    raw = _keys(raw, {"kind", "value"}, path)
    kind = _choice(raw.get("kind"), WINDOW_KINDS, f"{path}.kind")
    value = raw.get("value")
    last_gw = cat.LIMITS["gameweek_max"]
    if kind == "season":
        if value is not None:
            raise QuerySpecError("bad_value", f"{path}.value")
        return Window("season")
    if value is None:
        raise QuerySpecError("missing", f"{path}.value")
    if kind in ("last_n", "gw"):
        return Window(kind, _int(value, 1, last_gw, f"{path}.value"))
    if kind == "since_date":
        return Window(kind, _date(value, f"{path}.value"))
    if not isinstance(value, list) or len(value) != 2:
        raise QuerySpecError("bad_type", f"{path}.value")
    if kind == "gw_range":
        ends = (_int(value[0], 1, last_gw, f"{path}.value"), _int(value[1], 1, last_gw, f"{path}.value"))
    else:
        ends = (_date(value[0], f"{path}.value"), _date(value[1], f"{path}.value"))
        if any(parse_date(d)[0] is None for d in ends):
            raise QuerySpecError("bad_value", f"{path}.value")      # a range names its years
    if ends[0] > ends[1]:
        raise QuerySpecError("bad_value", f"{path}.value")
    return Window(kind, ends)


def _match_set(raw: Any, path: str, defaults: list[str] | None) -> MatchSet:
    """*defaults* collects the defaults applied (None: none apply, as for ``compare_to``)."""
    raw = _keys(raw, {"window", "last_matches", "opponent", "group", "venue", "result", "players"}, path)
    window = _window(raw["window"], f"{path}.window") if "window" in raw else None
    last = None
    if "last_matches" in raw:
        lm = _keys(raw["last_matches"], {"n", "of"}, f"{path}.last_matches")
        of = _choice(lm.get("of", "all"), LAST_OF, f"{path}.last_matches.of")
        if "n" in lm:
            n = _int(lm["n"], 1, cat.LIMITS["gameweek_max"], f"{path}.last_matches.n")
        else:
            n = FORM_N
            if defaults is not None:
                defaults.append("form_last_5")
        last = LastMatches(n, of)
    opponent = _names(raw["opponent"], f"{path}.opponent") if "opponent" in raw else ()
    group = None
    if "group" in raw:
        g = _keys(raw["group"], {"name", "basis", "on"}, f"{path}.group")
        name = _choice(g.get("name"), GROUP_NAMES, f"{path}.group.name")
        if "basis" in g:
            basis = _choice(g["basis"], GROUP_BASES, f"{path}.group.basis")
        else:
            basis = "table_today"
            if defaults is not None:
                defaults.append("group_basis_table_today")
        group = Group(name, basis, _choice(g.get("on", "opponent"), GROUP_ON, f"{path}.group.on"))
    if opponent and group is not None and group.on == "opponent":
        raise QuerySpecError("conflict", f"{path}.opponent")         # one opponent dimension
    venue = _choice(raw["venue"], VENUES, f"{path}.venue") if "venue" in raw else None
    result = _choice(raw["result"], RESULTS, f"{path}.result") if "result" in raw else None
    players: list[PlayerCondition] = []
    if "players" in raw:
        if not isinstance(raw["players"], list):
            raise QuerySpecError("bad_type", f"{path}.players")
        for item in raw["players"]:
            item = _keys(item, {"condition", "player"}, f"{path}.players")
            if set(item) != {"condition", "player"}:
                raise QuerySpecError("missing", f"{path}.players")
            players.append(PlayerCondition(_choice(item["condition"], PLAYER_CONDITIONS, f"{path}.players.condition"),
                                           _name(item["player"], f"{path}.players.player")))
        named = [p.player.casefold() for p in players]
        if len(set(named)) < len(named):
            raise QuerySpecError("conflict", f"{path}.players")       # present and absent at once
    if window is None:
        if opponent and last is None:
            last = LastMatches(1, "filtered")
            if defaults is not None:
                defaults.append("opponent_last_meeting")
        window = Window("season")
        if defaults is not None and last is None:
            defaults.append("window_season")
    return MatchSet(window, last, opponent, group, venue, result,
                    tuple(sorted(players, key=lambda p: (PLAYER_CONDITIONS.index(p.condition), p.player.casefold()))))


def _events(raw: Any) -> Events:
    path = "selection.events"
    raw = _keys(raw, {"zone", "outcome", "body_part", "penalty", "minute_range", "xg_range", "shooter"}, path)

    def many(key: str, allowed: tuple[str, ...]) -> tuple[str, ...]:
        if key not in raw:
            return ()
        if not isinstance(raw[key], list) or not raw[key]:
            raise QuerySpecError("bad_type", f"{path}.{key}")
        return tuple(sorted({_choice(v, allowed, f"{path}.{key}") for v in raw[key]}, key=allowed.index))

    def pair(key: str, reader: Any) -> Any:
        if key not in raw:
            return None
        if not isinstance(raw[key], list) or len(raw[key]) != 2:
            raise QuerySpecError("bad_type", f"{path}.{key}")
        ends = (reader(raw[key][0]), reader(raw[key][1]))
        if ends[0] > ends[1]:
            raise QuerySpecError("bad_value", f"{path}.{key}")
        return ends

    zones = tuple(z for areas in cat.ZONE_AREAS.values() for z in areas)
    penalty = raw.get("penalty")
    if penalty is not None and not isinstance(penalty, bool):
        raise QuerySpecError("bad_type", f"{path}.penalty")
    return Events(
        zone=_choice(raw["zone"], tuple(sorted(set(zones))), f"{path}.zone") if "zone" in raw else None,
        outcome=many("outcome", SHOT_OUTCOMES), body_part=many("body_part", BODY_PARTS), penalty=penalty,
        minute_range=pair("minute_range", lambda v: _int(v, 0, 130, f"{path}.minute_range")),
        xg_range=pair("xg_range", lambda v: _number(v, 0.0, 1.0, f"{path}.xg_range")),
        shooter=_name(raw["shooter"], f"{path}.shooter") if "shooter" in raw else None)


def _computation(raw: Any, kind: str | None, population: list) -> tuple[Computation, str, tuple[Filter, ...]]:
    """v1's own parser checks the arithmetic, the grain and the row filters; v2 keeps what it returns."""
    raw = _keys(raw, {"metric", "operator", "metric_minus", "metric_plus", "area", "metrics", "split_by", "shape",
                      "order", "top_n"}, "computation")
    shape = _choice(raw.get("shape", cat.DEFAULTS["shape"]), cat.SHAPES, "computation.shape")
    v1: dict[str, Any] = {k: raw[k] for k in ("metric", "operator", "metric_minus", "metric_plus", "order", "top_n")
                          if k in raw}
    if kind is not None:
        v1["grain"] = kind
    filters = list(population)
    if "area" in raw:
        filters.append({"field": "zone", "op": "eq", "value": raw["area"]})
    v1["filters"] = filters
    spec = parse_spec(v1)                                    # shape "list": compare_to is v2's own check
    area = next((f.value for f in spec.filters if f.field == "zone"), None)
    metrics: tuple[str, ...] = ()
    if "metrics" in raw:
        listed = raw["metrics"]
        if not isinstance(listed, list) or not listed:
            raise QuerySpecError("bad_type", "computation.metrics")
        metrics = tuple(_choice(m, tuple(cat.METRICS), "computation.metrics") for m in listed)
        if len(metrics) > MAX_EXTRA_METRICS:
            raise QuerySpecError("bad_value", "computation.metrics")
        if len(set(metrics)) != len(metrics) or spec.metric in metrics:
            raise QuerySpecError("conflict", "computation.metrics")
        for extra in metrics:                # each extra metric must hold with the same operator and grain
            try:
                parse_spec({**{k: v for k, v in v1.items() if k not in ("metric_minus", "metric_plus")},
                            "metric": extra})
            except QuerySpecError as exc:
                raise QuerySpecError(exc.code, "computation.metrics") from exc
    split_by = _choice(raw["split_by"], SPLIT_BY, "computation.split_by") if "split_by" in raw else None
    return (Computation(spec.metric, spec.operator, shape, spec.order, spec.top_n, spec.metric_minus,
                        spec.metric_plus, area, metrics, split_by),
            spec.grain, tuple(f for f in spec.filters if f.field != "zone"))


def comparison_axes(compare_to: MatchSet | None, clubs: tuple[str, ...], players: tuple[str, ...],
                    computation: Computation) -> tuple[str, ...]:
    """The :data:`COMPARISON_AXES` a comparison states. A valid comparison states exactly one. With compare_to,
    several subjects stay what they were before C11b (v1's row filters), not a second axis."""
    stated = {"compare_to": compare_to is not None,
              "subjects": compare_to is None and (len(players) >= 2 or (not players and len(clubs) >= 2)),
              "metrics": bool(computation.metrics), "split_by": computation.split_by is not None}
    return tuple(a for a in COMPARISON_AXES if stated[a])


def comparison_axis(spec: QuerySpecV2) -> str | None:
    """The one axis of a parsed comparison spec; None when it is not a comparison."""
    c = spec.computation
    if c is None or c.shape != "comparison":
        return None
    sel = spec.selection
    axes = comparison_axes(sel.compare_to, sel.subject.clubs, sel.subject.players, c)
    return axes[0] if axes else None


def parse_spec_v2(raw: Any) -> QuerySpecV2:
    """A v2 dict, or a v1 dict (``v`` absent or 1) through :func:`from_v1`. :class:`QuerySpecError` otherwise."""
    if not isinstance(raw, dict):
        raise QuerySpecError("bad_type", "spec")
    if raw.get("v", 1) == 1 and "selection" not in raw:
        return from_v1(parse_spec(raw))
    raw = _keys(raw, {"v", "selection", "computation", "presentation", "defaults_applied"}, "spec")
    _int(raw.get("v"), SPEC_VERSION, SPEC_VERSION, "v")
    defaults: list[str] = []

    sel = _keys(raw.get("selection", {}), {"subject", "match_set", "compare_to", "versus", "side", "events",
                                           "population"}, "selection")
    sub = _keys(sel.get("subject", {}), {"kind", "clubs", "players", "positions", "my_squad"}, "selection.subject")
    clubs = _names(sub.get("clubs", []), "selection.subject.clubs")
    players = _names(sub.get("players", []), "selection.subject.players")
    positions = tuple(sorted({_choice(p, cat.POSITIONS, "selection.subject.positions")
                              for p in sub.get("positions", [])}))
    my_squad = sub.get("my_squad", False)
    if not isinstance(my_squad, bool):
        raise QuerySpecError("bad_type", "selection.subject.my_squad")
    kind = _choice(sub["kind"], SUBJECT_KINDS, "selection.subject.kind") if "kind" in sub else None

    match_set = _match_set(sel.get("match_set", {}), "selection.match_set", defaults)
    compare_to = _match_set(sel["compare_to"], "selection.compare_to", None) if "compare_to" in sel else None
    versus = None
    if "versus" in sel:
        pair = _names(sel["versus"], "selection.versus")
        if len(pair) != 2:
            raise QuerySpecError("bad_value", "selection.versus")
        versus = (pair[0], pair[1])
    side = _choice(sel["side"], SIDES, "selection.side") if "side" in sel else None
    events = _events(sel["events"]) if "events" in sel else None
    population_raw = sel.get("population", [])
    if not isinstance(population_raw, list):
        raise QuerySpecError("bad_type", "selection.population")

    computation, population = None, ()
    if "computation" in raw:
        computation, grain, population = _computation(raw["computation"], kind, population_raw)
        kind = grain
        if computation.shape == "comparison":
            axes = comparison_axes(compare_to, clubs, players, computation)
            if not axes:                     # names every way to say it: compare_to, subjects, metrics, split_by
                raise QuerySpecError("missing", "computation.comparison_axis")
            if len(axes) > 1:
                raise QuerySpecError("conflict", "computation.comparison_axis")
            if compare_to is not None and compare_to == match_set:
                raise QuerySpecError("conflict", "selection.compare_to")
        else:
            if compare_to is not None:
                raise QuerySpecError("conflict", "selection.compare_to")
            if computation.metrics:
                raise QuerySpecError("conflict", "computation.metrics")
            if computation.split_by is not None:
                raise QuerySpecError("conflict", "computation.split_by")
    elif population_raw:
        raise QuerySpecError("conflict", "selection.population")      # row filters belong to a computation
    if kind is None:
        kind = "player" if players and not clubs else "team"

    pres = _keys(raw.get("presentation", {}), {"template_hint", "extras", "reading"}, "presentation")
    extras = pres.get("extras", [])
    if not isinstance(extras, list) or not all(isinstance(e, str) and e for e in extras):
        raise QuerySpecError("bad_type", "presentation.extras")
    presentation = Presentation(
        _choice(pres["template_hint"], TEMPLATES, "presentation.template_hint") if "template_hint" in pres else None,
        tuple(dict.fromkeys(extras)), _choice(pres.get("reading", "none"), READINGS, "presentation.reading"))

    if "defaults_applied" in raw:                            # informational; must agree with what parsing found
        stated = raw["defaults_applied"]
        if not isinstance(stated, list) or any(d not in DEFAULT_PATHS for d in stated):
            raise QuerySpecError("bad_value", "defaults_applied")

    return QuerySpecV2(
        Selection(Subject(kind, clubs, players, positions, my_squad), match_set, compare_to, versus, side, events,
                  population),
        computation, presentation, tuple(sorted(set(defaults), key=list(DEFAULT_PATHS).index)))


# ------------------------------------------------------------------------------------------------- v1 -> v2

def _v1_match_set(preds: tuple[Predicate, ...]) -> MatchSet:
    window = Window("season")
    venue = result = None
    players = []
    for p in preds:
        if p.pred in WINDOW_PREDICATES:
            window = Window("season") if p.pred == "season" else Window(p.pred, p.value)
        elif p.pred == "venue":
            venue = p.value
        elif p.pred == "result":
            result = p.value
        elif p.pred in PLAYER_PREDICATES:
            players.append(PlayerCondition(_V1_PLAYER[p.pred], p.value))
    return MatchSet(window=window, venue=venue, result=result,
                    players=tuple(sorted(players, key=lambda c: (PLAYER_CONDITIONS.index(c.condition),
                                                                 c.player.casefold()))))


def from_v1(spec: QuerySpec) -> QuerySpecV2:
    """A parsed v1 spec as v2. Same matches, same arithmetic, same row filters; nothing else is added."""
    area = next((f.value for f in spec.filters if f.field == "zone"), None)
    match_set = _v1_match_set(spec.match_set)
    defaults = ("window_season",) if match_set.window.kind == "season" else ()
    return QuerySpecV2(
        Selection(Subject(kind=spec.grain), match_set,
                  _v1_match_set(spec.compare_to) if spec.compare_to is not None else None,
                  population=tuple(f for f in spec.filters if f.field != "zone")),
        Computation(spec.metric, spec.operator, spec.shape, spec.order, spec.top_n, spec.metric_minus,
                    spec.metric_plus, area),
        Presentation(), defaults)


# ------------------------------------------------------------------------------------------- not executable yet

def v1_match_set(ms: MatchSet) -> list[dict[str, Any]]:
    """A v2 match set as v1 predicates (raw form). :class:`QuerySpecError` for what v1 cannot say."""
    if ms.last_matches is not None or ms.opponent or ms.group is not None or ms.window.kind == "date_range":
        raise QuerySpecError("not_expressible", "v1.match_set")
    out: list[dict[str, Any]] = []
    if ms.window.kind != "season":
        out.append(Window(ms.window.kind, ms.window.value).to_dict() | {"pred": ms.window.kind})
    if ms.venue is not None:
        out.append({"pred": "venue", "value": ms.venue})
    if ms.result is not None:
        out.append({"pred": "result", "value": ms.result})
    out += [{"pred": _V2_PLAYER[p.condition], "value": p.player} for p in ms.players]
    return [{"pred": p["pred"], "value": p["value"]} for p in out] if out else [{"pred": "season", "value": True}]


#: How a card is built: v1's arithmetic, a team series over score rows, or a view with no arithmetic.
PATHS = ("v1", "series", "map", "player")


def unsayable(spec: QuerySpecV2, path: str = "v1") -> tuple[str, ...]:
    """The stated fields *path* (:data:`PATHS`) has no way to apply. A card is never built over one of them: it is
    refused and the field is named. A field is applied or refused, never dropped.

    ``presentation`` is not listed: it never changes a number.
    """
    sel = spec.selection
    found = {
        # On a map one player is the shooter filter (:func:`map_events`); two, or another shooter, cannot be.
        "subject.players": (not _one_shooter(sel) if path == "map" and sel.subject.players
                            else False if path == "player" else bool(sel.subject.players)),
        "subject.my_squad": sel.subject.my_squad,
        "versus": sel.versus is not None,
    }
    if path == "map":                     # shots: clubs, match set, side and events apply
        found["subject.positions"] = bool(sel.subject.positions)
        found["compare_to"] = sel.compare_to is not None
    else:                                 # arithmetic: no shot predicate applies
        found["side"] = sel.side is not None
        found["events"] = sel.events is not None
        found["subject.positions"] = bool(sel.subject.positions) and sel.subject.kind == "team"
    if path == "series":                  # score rows: one club's, no row filter, no area, one list
        # No club, or several, would add different clubs' matches into one total. The contract has no way to say
        # "the league" on purpose, so no spec can ask for that total.
        found["subject.clubs"] = len(sel.subject.clubs) != 1
        found["population"] = bool(sel.population)
        found["compare_to"] = sel.compare_to is not None
        found["computation.area"] = spec.computation is not None and spec.computation.area is not None
    if path == "player":                  # named players: their own rows, so no row filter and no area
        found["population"] = bool(sel.population)
        found["computation.area"] = spec.computation is not None and spec.computation.area is not None
    return tuple(name for name, stated in found.items() if stated)


def _one_shooter(sel: Selection) -> bool:
    if len(sel.subject.players) != 1:
        return False
    shooter = sel.events.shooter if sel.events is not None else None
    return shooter is None or shooter.casefold() == sel.subject.players[0].casefold()


def map_events(spec: QuerySpecV2) -> Events | None:
    """The shot filter a map applies: ``events``, with a subject player as its shooter (the same meaning). Only for
    a spec :func:`unsayable` accepts on the map."""
    sel = spec.selection
    if not sel.subject.players:
        return sel.events
    return replace(sel.events or Events(), shooter=sel.subject.players[0])


def _row_filter(field_name: str, values: tuple[str, ...]) -> dict[str, Any]:
    return ({"field": field_name, "op": "eq", "value": values[0]} if len(values) == 1
            else {"field": field_name, "op": "in", "value": list(values)})


def to_v1(spec: QuerySpecV2) -> QuerySpec:
    """A v2 spec that v1 can say, as v1 (the inverse of :func:`from_v1`). :class:`QuerySpecError` otherwise: for
    arithmetic v1 does not have, and for any field it cannot apply (:func:`unsayable`). The subject's clubs and
    positions are v1's row filters."""
    c = spec.computation
    if c is None:
        raise QuerySpecError("not_expressible", "v1.computation")
    if c.metrics:
        raise QuerySpecError("not_expressible", "v1.computation.metrics")
    if c.split_by is not None:
        raise QuerySpecError("not_expressible", "v1.computation.split_by")
    if c.shape == "comparison" and spec.selection.compare_to is None:
        raise QuerySpecError("not_expressible", "v1.computation.comparison_axis")
    lost = unsayable(spec, "v1")
    if lost:
        raise QuerySpecError("not_expressible", f"v1.{lost[0]}")
    filters = [f.to_dict() for f in spec.selection.population]
    for field_name, values in (("club", spec.selection.subject.clubs),
                               ("position", spec.selection.subject.positions)):
        if values:
            filters.append(_row_filter(field_name, values))
    raw: dict[str, Any] = {"metric": c.metric, "operator": c.operator, "shape": c.shape, "order": c.order,
                           "top_n": c.top_n, "grain": spec.selection.subject.kind,
                           "match_set": v1_match_set(spec.selection.match_set),
                           "filters": filters}
    for key in ("metric_minus", "metric_plus"):
        if getattr(c, key) is not None:
            raw[key] = getattr(c, key)
    if c.area is not None:
        raw["filters"].append({"field": "zone", "op": "eq", "value": c.area})
    if spec.selection.compare_to is not None:
        raw["compare_to"] = v1_match_set(spec.selection.compare_to)
    return parse_spec(raw)


def over_selector(spec: QuerySpecV2) -> tuple[QuerySpec, MatchSet] | None:
    """A player ranking over a match set v1 cannot say (``last_matches``, opponents, a group, a date range), as
    (v1's spec for the arithmetic, the v2 match set for ``select_matches``). None for anything else.

    The v1 spec keeps the conditions v1 can say (venue, result, player conditions), so the engine resolves its
    names and applies its floors as always; its window is only a placeholder, the selector takes the v2 set.
    Raises :class:`QuerySpecError` like :func:`to_v1` for a field no ranking can apply."""
    c = spec.computation
    if (c is None or c.shape != "list" or spec.selection.subject.kind != "player"
            or cat.METRICS[c.metric].group != "additive"):
        return None
    ms = spec.selection.match_set
    sayable = replace(ms, window=Window("season"), last_matches=None, opponent=(), group=None)
    if sayable == replace(ms, window=Window("season")) and ms.window.kind != "date_range":
        return None                                          # v1 can say all of it: to_v1 is the path
    return to_v1(replace(spec, selection=replace(spec.selection, match_set=sayable))), ms


def not_executable(spec: QuerySpecV2) -> tuple[str, ...]:
    """Well formed, but not runnable in this delivery. Each id has a reading-line part (never silently dropped)."""
    out: list[str] = []
    for ms in (spec.selection.match_set, spec.selection.compare_to):
        if ms is None:
            continue
        if ms.group is not None and ms.group.basis != "table_today":
            out.append(f"group_basis_{ms.group.basis}")
        if ms.group is not None and ms.group.name == "promoted":
            out.append("group_promoted")
    if spec.selection.subject.my_squad:
        out.append("subject_my_squad")
    if spec.selection.versus is not None:
        out.append("versus")
    return tuple(dict.fromkeys(out))


def with_match_set(spec: QuerySpecV2, match_set: MatchSet) -> QuerySpecV2:
    return replace(spec, selection=replace(spec.selection, match_set=match_set))
