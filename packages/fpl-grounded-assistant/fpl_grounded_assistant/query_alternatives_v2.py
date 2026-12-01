"""Pill alternatives for a composed card's reading line, and chip labels (composable answers, C4c).

    alternatives(spec, key, lang) -> [{label, tap: {path, value}}]   one reading part's other choices
    chip(label_key, spec, lang)   -> {label, spec}                   a code-written chip

Every alternative is a real tap: it is kept only when :func:`query_taps_v2.apply_tap_v2` accepts it and the spec
changes, so the current value is never offered and no tap can fail. ``value`` None clears the dimension.
Labels are the shortest words that say the choice (ES/EN).
"""
from __future__ import annotations

from dataclasses import replace
from typing import Any

from fpl_grounded_assistant.query_spec import QuerySpecError
from fpl_grounded_assistant.query_spec_v2 import QuerySpecV2
from fpl_grounded_assistant.query_taps_v2 import PILL_PATHS, apply_tap_v2

_MS = "selection.match_set."

LABELS: dict[str, dict[str, str]] = {
    "es": {"last_5": "Últimos 5", "last_10": "Últimos 10", "season": "Temporada", "home": "En casa",
           "away": "Fuera", "any_venue": "Casa y fuera", "any_opponent": "Todos los rivales",
           "any_result": "Todos", "any_player": "Todos los partidos",
           "chip.wider": "Toda la temporada", "chip.without_group": "Sin el grupo",
           "chip.without_unresolved": "Sin los nombres no encontrados",
           "chip.without_unapplied": "Sin ese filtro"},
    "en": {"last_5": "Last 5", "last_10": "Last 10", "season": "Season", "home": "Home",
           "away": "Away", "any_venue": "Home & away", "any_opponent": "All opponents",
           "any_result": "All", "any_player": "All matches",
           "chip.wider": "Whole season", "chip.without_group": "Without the group",
           "chip.without_unresolved": "Without unknown names",
           "chip.without_unapplied": "Without that filter"},
}

_PERIOD = (("last_5", _MS + "last_matches", {"n": 5, "of": "all"}),
           ("last_10", _MS + "last_matches", {"n": 10, "of": "all"}),
           ("season", _MS + "window", {"kind": "season"}))

#: Reading-part key prefix -> candidate taps (label key, path, value). v1 part kinds share the table ("window").
_CANDIDATES: dict[str, tuple[tuple[str, str, Any], ...]] = {
    "window": _PERIOD,
    "last": _PERIOD,
    "venue": (("home", _MS + "venue", "home"), ("away", _MS + "venue", "away"),
              ("any_venue", _MS + "venue", None)),
    "result": (("any_result", _MS + "result", None),),
    "opponent": (("any_opponent", _MS + "opponent", None),),
    "group": (("any_opponent", _MS + "group", None),),
    "player": (("any_player", _MS + "players", None),),
}


def _prefix(key: str) -> str:
    if key == "group.subject":
        return ""
    return key.split(".", 1)[0]


def _stated(spec: QuerySpecV2) -> QuerySpecV2:
    """The spec as parsed, without its defaults list: a stated season equals the default season (``to_dict``
    drops a defaulted window, so dicts would differ where the selection does not)."""
    return replace(spec, defaults_applied=())


def alternatives(spec: QuerySpecV2, key: str, lang: str) -> list[dict[str, Any]]:
    """The other choices for the reading part *key* of *spec*: each one applies and changes the spec."""
    words = LABELS[lang]
    current = _stated(spec)
    out: list[dict[str, Any]] = []
    for label, path, value in _CANDIDATES.get(_prefix(key), ()):
        assert path in PILL_PATHS, path
        try:
            edited = apply_tap_v2(spec, path, value)
        except QuerySpecError:
            continue
        if _stated(edited) == current:
            continue
        out.append({"label": words[label], "tap": {"path": path, "value": value}})
    return out


def chip(label_key: str, spec: QuerySpecV2 | dict[str, Any], lang: str) -> dict[str, Any]:
    """A chip the UI posts back as ``{kind: "compose", spec}``."""
    return {"label": LABELS[lang][f"chip.{label_key}"],
            "spec": spec if isinstance(spec, dict) else spec.to_dict()}
