"""Edits to a v2 spec: a pill tap and a typed follow-up are the same operation (composable answers, PR 1).

    apply_stated_v2(spec, stated, cleared)   -> the spec with every stated dimension replaced whole
    apply_tap_v2(spec, path, value)          -> a pill: ``stated`` built from the pill's spec path
    followup(query_context, stated)          -> a typed follow-up on the card on screen (its spec as context)

Dimensions (a follow-up replaces a whole dimension, never merges inside one; across dimensions it keeps the rest):

    period     window + last_matches          («esta temporada» drops «últimos 5»)
    opponents  opponent + group on opponents  (a new rival replaces every earlier rival and group)
    venue · result · players · subject.<key> · events.<key> · side · computation.<key> · presentation.<key>

Defaults are not stated, so they are recomputed after the edit: a new opponent with no period is again «the
last meeting». The period and the venue apply to ``compare_to`` too, as in v1.

PR 3 turns ``query_taps.apply_tap`` / ``apply_stated`` into thin wrappers over these and deletes the duplicates.
No text is read here: the door (or the UI) has already turned the words into ``stated``.
"""
from __future__ import annotations

import copy
from typing import Any, Mapping

from fpl_grounded_assistant.query_spec import QuerySpecError
from fpl_grounded_assistant.query_spec_v2 import QuerySpecV2, parse_spec_v2

#: Pill paths a card may offer (block pills are spec paths; POST /card {kind: "compose", spec, tap}).
PILL_PATHS: tuple[str, ...] = (
    "selection.match_set.window", "selection.match_set.last_matches", "selection.match_set.opponent",
    "selection.match_set.group", "selection.match_set.venue", "selection.match_set.result",
    "selection.match_set.players", "selection.subject.clubs", "selection.subject.players",
    "selection.subject.positions", "selection.side", "selection.events.zone", "selection.events.outcome",
    "selection.events.body_part", "selection.events.penalty", "selection.events.minute_range",
    "selection.events.xg_range", "selection.events.shooter", "computation.metric", "computation.operator",
    "computation.order", "computation.top_n", "computation.area", "presentation.reading",
)

_FAMILY = {"window": "period", "last_matches": "period", "opponent": "opponents", "group": "opponents",
           "venue": "venue", "result": "result", "players": "players"}
_BOTH_SIDES = ("period", "venue")


def _family_keys(family: str) -> tuple[str, ...]:
    return tuple(k for k, f in _FAMILY.items() if f == family)


def _replace_dims(target: dict[str, Any], stated: Mapping[str, Any], families: set[str] | None = None) -> None:
    for family in {_FAMILY[k] for k in stated} if families is None else families:
        for key in _family_keys(family):
            target.pop(key, None)
    for key, value in stated.items():
        if families is None or _FAMILY[key] in families:
            target[key] = copy.deepcopy(value)


def apply_stated_v2(spec: QuerySpecV2, stated: Mapping[str, Any], cleared: tuple[str, ...] = ()) -> QuerySpecV2:
    """*spec* with the stated dimensions replaced and the *cleared* paths removed. :class:`QuerySpecError`
    when the result is not a valid spec (the caller answers with a clarify, never with a repaired spec)."""
    if not isinstance(stated, Mapping) or set(stated) - {"selection", "computation", "presentation"}:
        raise QuerySpecError("unknown_key", "stated")
    raw = spec.to_dict()
    raw.pop("defaults_applied", None)                  # stated form only: defaults are recomputed

    sel = stated.get("selection", {})
    if not isinstance(sel, Mapping):
        raise QuerySpecError("bad_type", "stated.selection")
    target = raw["selection"]
    ms = sel.get("match_set", {})
    if not isinstance(ms, Mapping) or set(ms) - set(_FAMILY):
        raise QuerySpecError("unknown_key", "stated.selection.match_set")
    if ms:
        if "players" in ms and "compare_to" in target:
            raise QuerySpecError("conflict", "stated.players")      # another with / without is a new question
        _replace_dims(target["match_set"], ms)
        if "compare_to" in target:
            both = {_FAMILY[k] for k in ms} & set(_BOTH_SIDES)
            _replace_dims(target["compare_to"], ms, both)
    for key in ("subject", "events"):
        part = sel.get(key, {})
        if not isinstance(part, Mapping):
            raise QuerySpecError("bad_type", f"stated.selection.{key}")
        if part:
            target.setdefault(key, {}).update(copy.deepcopy(dict(part)))
    for key in ("side", "versus", "population"):
        if key in sel:
            target[key] = copy.deepcopy(sel[key])
    if set(sel) - {"match_set", "subject", "events", "side", "versus", "population"}:
        raise QuerySpecError("unknown_key", "stated.selection")

    comp = stated.get("computation", {})
    if comp:
        if "computation" not in raw:
            raise QuerySpecError("conflict", "stated.computation")   # a data view gains no arithmetic by edit
        current = raw["computation"]
        if "metric" in comp:
            for key in ("metric_minus", "metric_plus"):
                if key not in comp:
                    current.pop(key, None)
            if "operator" not in comp and current.get("operator") not in ("per_match", "per_90", "per_million"):
                current["operator"] = "sum"
            if "order" not in comp:
                current.pop("order", None)             # the new metric's own default order
        current.update(copy.deepcopy(dict(comp)))
        if "metric" in comp and "operator" not in comp:
            try:
                parse_spec_v2(raw)
            except QuerySpecError:
                current["operator"] = "sum"            # «per 90» did not apply to the new metric

    pres = stated.get("presentation", {})
    if pres:
        raw["presentation"].update(copy.deepcopy(dict(pres)))

    for path in cleared:
        _clear(raw, path)
    return parse_spec_v2(raw)


def _clear(raw: dict[str, Any], path: str) -> None:
    if path not in PILL_PATHS:
        raise QuerySpecError("unknown_key", "cleared")
    *parents, leaf = path.split(".")
    node = raw
    for key in parents:
        node = node.get(key, {})
    if parents[-1] == "match_set":
        for key in _family_keys(_FAMILY[leaf]):
            node.pop(key, None)
    else:
        node.pop(leaf, None)


def _nested(path: str, value: Any) -> dict[str, Any]:
    *parents, leaf = path.split(".")
    out: dict[str, Any] = {leaf: value}
    for key in reversed(parents):
        out = {key: out}
    return out


def apply_tap_v2(spec: QuerySpecV2, path: str, value: Any) -> QuerySpecV2:
    """A pill on *path*. ``None`` clears the dimension. Exactly :func:`apply_stated_v2` on the same path."""
    if path not in PILL_PATHS:
        raise QuerySpecError("bad_value", "tap.path")
    if value is None:
        return apply_stated_v2(spec, {}, (path,))
    return apply_stated_v2(spec, _nested(path, value))


def followup(query_context: Mapping[str, Any], stated: Mapping[str, Any],
             cleared: tuple[str, ...] = ()) -> QuerySpecV2:
    """A typed follow-up: *query_context* is the on-screen card's spec (``to_dict()``) the UI sends back."""
    return apply_stated_v2(parse_spec_v2(dict(query_context)), stated, cleared)
