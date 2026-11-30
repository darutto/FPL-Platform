"""The block props contract (composable answers, PR 1). Types and a registry only: no UI moves in this PR.

A block on the wire is ``{id, props, fallback_text}``:

* ``props`` are data only. Every number in them is a :class:`Formatted` (``value`` + ``display``), formatted on
  the server with dot decimals in both languages (Leo, 2026-11-01). A bare float in props is refused.
* ``fallback_text`` is code-written and never empty, so a UI that does not know the block still shows something.
* Each registered block declares what it ``accepts``: the grains and the row fields it can draw.

PR 4 (the composer) builds blocks against this registry; PR 5 (the UI) draws them and the fallback.
"""
from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Any, Mapping

from fpl_grounded_assistant.dataset_grains import GRAIN_FIELDS


@dataclass(frozen=True)
class Formatted:
    value: float | int
    display: str

    def to_dict(self) -> dict[str, Any]:
        return {"value": self.value, "display": self.display}


def formatted(value: float | int, decimals: int = 0, suffix: str = "") -> Formatted:
    """One number for a block: dot decimals in ES and EN alike; ``-0`` prints as ``0``."""
    if not math.isfinite(value):
        raise ValueError("a block number must be finite")
    text = f"{value:.{decimals}f}"
    if text.lstrip("-").strip("0.") == "":
        text = text.lstrip("-")
    return Formatted(value, f"{text}{suffix}")


@dataclass(frozen=True)
class Accepts:
    grains: frozenset[str]
    fields: frozenset[str] = frozenset()      # row fields the block reads (empty: none, e.g. code text)


@dataclass(frozen=True)
class BlockDef:
    id: str
    accepts: Accepts
    props: frozenset[str]                     # the prop keys it may receive
    component: str | None                     # today's UI component, None when not built yet


@dataclass(frozen=True)
class Block:
    id: str
    props: Mapping[str, Any]
    fallback_text: str

    def to_dict(self) -> dict[str, Any]:
        return {"id": self.id, "props": _wire(self.props), "fallback_text": self.fallback_text}


def _wire(value: Any) -> Any:
    if isinstance(value, Formatted):
        return value.to_dict()
    if isinstance(value, Mapping):
        return {k: _wire(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_wire(v) for v in value]
    return value


_ANY_ROWS = frozenset(GRAIN_FIELDS)
_TEAM = frozenset({"team_match"})


def _def(id_: str, grains: frozenset[str], fields: set[str], props: set[str], component: str | None) -> BlockDef:
    return BlockDef(id_, Accepts(grains, frozenset(fields)), frozenset(props), component)


#: Today's blocks (fpl-ui/components/blocks) and the plan's new ones. ``component`` None = not built yet.
REGISTRY: Mapping[str, BlockDef] = {b.id: b for b in (
    _def("ReadingLine", _ANY_ROWS, set(), {"parts"}, None),
    _def("HeroStat", _ANY_ROWS, set(), {"label", "value", "unit", "caption"}, "HeroStat"),
    _def("StatGrid", _ANY_ROWS, set(), {"columns", "stats"}, "StatGrid"),
    _def("FootNote", _ANY_ROWS, set(), {"lines"}, "FootNote"),
    _def("ProvenanceStamp", _ANY_ROWS, set(), {"provenance"}, "ProvenanceStamp"),
    _def("StatTable", _ANY_ROWS, set(), {"columns", "rows_ref", "rows"}, None),
    _def("MatchBars", _TEAM | {"player_match"}, {"fixture_id", "gameweek", "status"},
         {"label", "points", "scaleMax", "tone"}, "MatchBars"),
    _def("PairedBars", _TEAM | {"player_match"}, {"fixture_id", "gameweek", "status"},
         {"label", "pairs", "scaleMax"}, "PairedBars"),
    _def("ShotMap", frozenset({"shot"}), {"x", "y", "xg", "outcome", "minute", "shooter", "fixture_id"},
         {"shots", "frame", "label", "legend", "highlight"}, "ShotMap"),
    _def("ZonePitch", frozenset({"shot"}), {"x", "y", "xg"}, {"zones", "fixtures"}, "PlayerZonesPitch"),
    _def("FixtureStrip", frozenset({"fixture"}), {"gameweek", "opponent", "home", "difficulty_band"},
         {"fixtures"}, None),
    _def("SideColumns", _ANY_ROWS, set(), {"left", "right"}, None),
    _def("SummaryLine", _ANY_ROWS, set(), {"text"}, None),
    _def("ConclusionRows", _ANY_ROWS, set(), {"rows"}, None),
    _def("CoverageLine", _ANY_ROWS - {"snapshot"}, {"fixture_id"}, {"covered", "missing", "pending"}, None),
    _def("ReadingSlot", _ANY_ROWS, set(), {"text"}, None),
    _def("CardShell", _ANY_ROWS, set(), {"title", "share", "assistant", "flip"}, None),
)}


def accepts(block_id: str, grain: str, needed: frozenset[str] = frozenset()) -> bool:
    """Whether *block_id* can draw rows of *grain* that carry *needed* (and the grain has what it reads)."""
    block = REGISTRY.get(block_id)
    if block is None or grain not in block.accepts.grains:
        return False
    return block.accepts.fields <= GRAIN_FIELDS[grain] and needed <= GRAIN_FIELDS[grain]


def _bare_numbers(value: Any, path: str) -> list[str]:
    if isinstance(value, bool) or isinstance(value, Formatted) or value is None or isinstance(value, str):
        return []
    if isinstance(value, (int, float)):
        return [path]
    if isinstance(value, Mapping):
        return [p for k, v in value.items() for p in _bare_numbers(v, f"{path}.{k}")]
    if isinstance(value, (list, tuple)):
        return [p for i, v in enumerate(value) for p in _bare_numbers(v, f"{path}[{i}]")]
    return [path]


def block_errors(block: Block) -> tuple[str, ...]:
    """Why *block* breaks the contract; empty when it holds."""
    out: list[str] = []
    definition = REGISTRY.get(block.id)
    if definition is None:
        out.append("unknown_block")
    elif set(block.props) - definition.props:
        out.append("unknown_prop")
    if not block.fallback_text.strip():
        out.append("empty_fallback")
    out += [f"bare_number:{p}" for p in _bare_numbers(dict(block.props), "props")]
    return tuple(out)
