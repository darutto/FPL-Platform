"""What one call of the query door v2 does (composable answers, PR 6).

    one call -> per part: unclear? -> parse_spec_v2 (or followup) -> not_executable / not_expressible
             -> dates, B1 -> B2 over all parts -> compose -> a part with its own state
             -> the public block ``{v: 2, state, parts[], ...}`` under ``query``

Part states:

    answered        a card to show (an empty one too, when no match fits the selection)
    clarification   a field with no default is unsettled (subject, zone, club, flank, a date): up to two chips
    not_supported   well formed, but this app cannot run it yet (``executes_today`` false: versus, my_squad,
                    promoted, a table other than today's; or a constraint the form cannot state). The spec is kept
    pending         it should run and did not: data not there yet, or the part failed

One part never sinks another: each is run inside its own guard. The model writes nothing the user reads.
Offered only with ``FPL_QUERY_DOOR_V2`` and ``FPL_COMPOSER`` both on. ``presentation.reading`` is carried in the
spec; it asks for a short reading only with ``FPL_CARD_READING`` on (``card_reading``), after the cards are built.
"""
from __future__ import annotations

import datetime as dt
import logging
from dataclasses import dataclass, field, replace
from typing import Any, Mapping

from fpl_grounded_assistant import query_brakes_v2 as brakes
from fpl_grounded_assistant import query_catalogue as cat
from fpl_grounded_assistant import query_contract as contract
from fpl_grounded_assistant.card_reading import add_reading, wants_reading
from fpl_grounded_assistant.composer import (LEVEL_EMPTY, LEVEL_ERROR, LEVEL_UNSUPPORTED, ComposeData, compose,
                                             server_data)
from fpl_grounded_assistant.query_door_v2_text import MAX_PARTS, QUERY_V2_PARAMETERS, UNCLEAR_FIELDS
from fpl_grounded_assistant.query_spec import QuerySpecError
from fpl_grounded_assistant.query_spec_v2 import (
    MAX_EXTRA_METRICS, SPEC_VERSION, QuerySpecV2, not_executable, parse_spec_v2,
)
from fpl_grounded_assistant.query_taps_v2 import PILL_PATHS, apply_tap_v2, followup
from fpl_grounded_assistant.rank_condition_guard import RAW_QUESTION_KEY
from fpl_grounded_assistant.short_reading import reading_enabled

_LOG = logging.getLogger(__name__)

BLOCK_VERSION = 2
ANSWERED, CLARIFICATION, NOT_SUPPORTED, PENDING = "answered", "clarification", "not_supported", "pending"
PART_STATES = (ANSWERED, CLARIFICATION, NOT_SUPPORTED, PENDING)
MAX_CHIPS = 2
#: Why a part is ``not_supported``, for the audit and the UI (``reason`` keeps the exact id):
#: a base that does not execute today, a constraint the form cannot state (the ownership of a past moment too),
#: a past season, a metric this selection cannot compute yet, or a view (``template_hint``) the composer cannot draw.
UNSUPPORTED_BASE, NOT_EXPRESSIBLE, PAST_SEASON, UNSUPPORTED_METRIC, UNSUPPORTED_TEMPLATE = (
    "unsupported_base", "not_expressible", "past_season", "unsupported_metric", "unsupported_template")
NOT_SUPPORTED_KINDS = (UNSUPPORTED_BASE, NOT_EXPRESSIBLE, PAST_SEASON, UNSUPPORTED_METRIC, UNSUPPORTED_TEMPLATE)
#: C12b's refusals of a shot computation -> their kind. ``reason`` keeps the precise id.
SHOT_REFUSALS = {"shot_filter_player_grain": UNSUPPORTED_METRIC, "shot_metric_unsupported": UNSUPPORTED_METRIC,
                 "operator_on_shots": UNSUPPORTED_METRIC, "side_conflict": NOT_EXPRESSIBLE,
                 "area_conflict": NOT_EXPRESSIBLE, "shots_subject_players": NOT_EXPRESSIBLE,
                 "shots_subject_positions": NOT_EXPRESSIBLE, "shots_population": NOT_EXPRESSIBLE,
                 "shots_compare_to": NOT_EXPRESSIBLE}

#: Per-turn bootstrap keys. ``CONTEXT_KEY``: the spec of the card on screen, as the UI sent it.
CONTEXT_KEY = "_query_context"
PREROUTE_KEY = "_query_preroute"
#: The short reading (``FPL_CARD_READING``): the turn's model call and its one budget, set by the orchestrator.
READER_KEY = "_query_reader"
READING_BUDGET_KEY = "_query_reading_budget"
#: Test seam: the composer's inputs; absent = the live calendar and shot store.
DATA_KEY = "_query_compose_data"

WORDS: dict[str, dict[str, Any]] = {
    "es": {
        "ask": {"subject": "¿De qué equipo o jugador?", "zone": "¿Qué zona?", "club": "¿Qué club?",
                "flank": "¿La derecha o izquierda de quién?", "date": "¿De qué fecha hablas?",
                "name": "Nombraste «{written}» y no lo he usado. ¿Cómo lo aplico?"},
        "zone_left": "Banda izquierda", "zone_right": "Banda derecha",
        "flank_defence": {"left": "Izquierda de la defensa", "right": "Derecha de la defensa"},
        "flank_attack": {"left": "Izquierda del atacante", "right": "Derecha del atacante"},
        "vs": "vs {name}", "only": "Solo {name}", "with": "Con {name}", "without": "Sin {name}",
        "not_supported": "Todavía no puedo calcular eso: {what}.",
        "what": {"versus": "dos sujetos cara a cara", "subject_my_squad": "tu equipo",
                 "group_promoted": "los recién ascendidos",
                 "group_basis_table_before_match": "la tabla antes de cada partido",
                 "group_basis_last_season_final": "la tabla de la temporada pasada"},
        "view": "esa vista",
        "pending": "Esta parte no la he podido calcular ahora.",
        "unread": "No he usado: {names}.",
        "nothing": "No he entendido bien la consulta. ¿Puedes decirlo de otra forma?",
    },
    "en": {
        "ask": {"subject": "Which club or player?", "zone": "Which area?", "club": "Which club?",
                "flank": "Whose right or left?", "date": "Which date do you mean?",
                "name": "You named “{written}” and I have not used it. How should I apply it?"},
        "zone_left": "Left flank", "zone_right": "Right flank",
        "flank_defence": {"left": "The defence's left", "right": "The defence's right"},
        "flank_attack": {"left": "The attacker's left", "right": "The attacker's right"},
        "vs": "vs {name}", "only": "Only {name}", "with": "With {name}", "without": "Without {name}",
        "not_supported": "I can't work that out yet: {what}.",
        "what": {"versus": "two subjects head to head", "subject_my_squad": "your squad",
                 "group_promoted": "promoted clubs",
                 "group_basis_table_before_match": "the table before each match",
                 "group_basis_last_season_final": "last season's table"},
        "view": "that view",
        "pending": "I couldn't work this part out right now.",
        "unread": "Not used: {names}.",
        "nothing": "I did not quite get that. Can you say it another way?",
    },
}


@dataclass
class _Part:
    raw: Mapping[str, Any]
    quotes: list[str]
    spec: QuerySpecV2 | None = None
    state: str | None = None                  # None: still to be run
    reason: str | None = None
    reason_kind: str | None = None            # NOT_SUPPORTED_KINDS, only when not_supported
    message: str | None = None
    chips: list[dict[str, Any]] = field(default_factory=list)
    card: dict[str, Any] | None = None
    error_path: str = "other"
    defaults: list[dict[str, str]] = field(default_factory=list)
    normalized_keys: list[dict[str, str]] = field(default_factory=list)

    def end(self, state: str, reason: str, message: str | None = None, chips: list | None = None,
            kind: str | None = None) -> None:
        assert (state == NOT_SUPPORTED) == (kind in NOT_SUPPORTED_KINDS), (state, kind)
        self.state, self.reason, self.message, self.reason_kind = state, reason, message, kind
        self.chips = list(chips or [])[:MAX_CHIPS]

    def to_dict(self) -> dict[str, Any]:
        return {"state": self.state, "reason": self.reason, "reason_kind": self.reason_kind,
                "message": self.message, "quotes": self.quotes,
                "spec": self.spec.to_dict() if self.spec is not None else None, "chips": self.chips,
                "card": self.card}


# ------------------------------------------------------------------------------------------------------- the call

#: Envelope keys the model sometimes writes next to ``parts`` though the schema puts them inside a part.
_STRAY_KEYS = ("quotes", "cleared")


def _shape(args: Any) -> tuple[list[dict], list[dict], list[dict], bool, list[dict[str, str]], dict[int, str]]:
    """The call's outer shape. A part is checked on its own, later. Door v2 model output only: one off-shape key
    next to ``parts`` never drops the call. It is lifted into the part where the contract allows it, else dropped,
    and logged as ``{key, outcome}`` (names only, never values). Returns, besides the parts, the reports and the
    follow-up flag, that log and the parts held back by a dropped report (index -> reason)."""
    allowed = set(QUERY_V2_PARAMETERS["properties"])
    if not isinstance(args, dict) or set(args) - allowed - set(_STRAY_KEYS):
        raise QuerySpecError("unknown_key", "call")
    log: list[dict[str, str]] = []
    held: dict[int, str] = {}

    def is_list(value: Any) -> bool:
        return isinstance(value, list) and all(isinstance(i, dict) for i in value)

    parts = args.get("parts", [])
    if not is_list(parts):
        raise QuerySpecError("bad_type", "parts")
    parts = [dict(p) for p in parts]
    is_followup = args.get("followup_of_card") is True

    ignored = args.get("context_ignored", [])
    if not is_list(ignored):
        ignored = []
        log.append({"key": "context_ignored", "outcome": "dropped"})

    reports = args.get("not_expressible", [])
    if not is_list(reports):
        reports = []
        log.append({"key": "not_expressible", "outcome": "dropped"})
    kept = []
    for report in reports:
        if report.get("kind") in cat.UNSUPPORTED_KINDS:
            kept.append(report)
            continue
        log.append({"key": "not_expressible", "outcome": "unknown_kind_dropped"})
        index = report.get("part")
        if isinstance(index, int) and not isinstance(index, bool):
            held[index] = "invalid_report:unknown_kind"

    if "quotes" in args:
        quotes = _quotes(args["quotes"])
        if len(parts) == 1 and quotes:
            parts[0]["quotes"] = list(dict.fromkeys(_quotes(parts[0].get("quotes")) + quotes))
            log.append({"key": "quotes", "outcome": "lifted"})
        else:
            log.append({"key": "quotes", "outcome": "dropped"})

    if "cleared" in args:
        cleared = args["cleared"]
        spec = parts[0].get("spec") if len(parts) == 1 else None
        legal = (is_followup and isinstance(spec, dict) and isinstance(cleared, list)
                 and all(isinstance(c, str) and c in PILL_PATHS for c in cleared))
        if legal and "cleared" in spec:
            log.append({"key": "cleared", "outcome": "conflicting_dropped"})
        elif legal:
            parts[0]["spec"] = {**spec, "cleared": list(cleared)}
            log.append({"key": "cleared", "outcome": "lifted"})
        else:
            log.append({"key": "cleared", "outcome": "dropped"})
    return parts, ignored, kept, is_followup, log, held


def _quotes(value: Any) -> list[str]:
    return [q for q in value if isinstance(q, str)] if isinstance(value, list) else []


#: Selection keys the model sometimes writes at the spec root. A closed list: any other root key stays unknown_key.
FLATTENED_SELECTION_KEYS = ("side", "match_set", "events", "compare_to", "population", "versus")
#: The keys of ``selection.match_set`` (query_spec_v2._match_set). A closed list; none is a key of selection itself.
MATCH_SET_KEYS = ("window", "last_matches", "opponent", "group", "venue", "result", "players")


def _normalize_part(raw: Mapping[str, Any]) -> tuple[dict[str, Any], list[dict[str, str]], str | None]:
    """Door v2 model output only, never /card: a part with selection keys flattened to the spec root moved back
    under ``selection``, and ``quotes`` / ``unclear`` written inside the spec lifted to the part. Returns the part,
    the audit entries ``{key, outcome}`` (names only, never values) and the error code that blocks the part, if
    any. A key found in both places with different values is never settled by picking one: ``conflicting_key``.
    Every moved key is still checked where it lands, by the same parser as a nested one."""
    part = dict(raw)
    spec = part.get("spec")
    if not isinstance(spec, dict):
        return part, [], None
    spec, log = dict(spec), []

    def entry(key: str, outcome: str) -> None:
        log.append({"key": key, "outcome": outcome})

    selection = spec.get("selection", {})
    flattened = [k for k in FLATTENED_SELECTION_KEYS if k in spec]
    if flattened and isinstance(selection, dict):
        selection = dict(selection)
        for key in flattened:
            value = spec.pop(key)
            if key not in selection:
                selection[key] = value
                entry(key, "moved")
            elif selection[key] == value:
                entry(key, "deduped")
            else:
                entry(key, "conflict")
                return part, log, "conflicting_key"
        spec["selection"] = selection

    # A match_set key written straight under selection, one level too high (C12a). Moved after the step above, so
    # a match_set the model put at the root collects it too. Each moved value is checked where it lands.
    if isinstance(selection, dict) and any(k in selection for k in MATCH_SET_KEYS):
        match_set = selection.get("match_set", {})
        if isinstance(match_set, dict):
            selection, match_set = dict(selection), dict(match_set)
            for key in [k for k in MATCH_SET_KEYS if k in selection]:
                value = selection.pop(key)
                if key not in match_set:
                    match_set[key] = value
                    entry(f"match_set.{key}", "moved")
                elif match_set[key] == value:
                    entry(f"match_set.{key}", "deduped")
                else:
                    entry(f"match_set.{key}", "conflict")
                    return part, log, "conflicting_key"
            selection["match_set"] = match_set
            spec["selection"] = selection

    if "quotes" in spec:
        inner = _quotes(spec.pop("quotes"))
        part["quotes"] = list(dict.fromkeys(_quotes(part.get("quotes")) + inner))
        entry("quotes", "merged")
    if "unclear" in spec:
        value = spec.pop("unclear")
        if "unclear" not in part:
            part["unclear"] = value
            entry("unclear", "lifted")
        elif part["unclear"] == value:
            entry("unclear", "deduped")
        else:
            entry("unclear", "conflict")
            return part, log, "conflicting_key"
    part["spec"] = spec

    # A position row that only repeats subject.positions changes no card: drop it (C6g). Nothing else is touched.
    if isinstance(selection, dict) and isinstance(selection.get("population"), list):
        subject = selection.get("subject")
        positions = subject.get("positions") if isinstance(subject, Mapping) else None
        wanted = set(positions) if isinstance(positions, list) and all(isinstance(p, str) for p in positions) else set()

        def redundant(row: Any) -> bool:
            if not (wanted and isinstance(row, Mapping) and row.get("field") == "position" and row.get("op") == "eq"):
                return False
            value = row.get("value")
            got = {value} if isinstance(value, str) else (
                set(value) if isinstance(value, list) and all(isinstance(v, str) for v in value) else None)
            return got == wanted

        kept = [row for row in selection["population"] if not redundant(row)]
        if len(kept) != len(selection["population"]):
            selection = {**selection, "population": kept}
            spec["selection"] = selection
            entry("population", "deduped_position")

    # A zone is an area of the computation, never a row filter: v1's parser would turn one into computation.area.
    population = selection.get("population") if isinstance(selection, dict) else None
    if isinstance(population, list) and any(isinstance(f, Mapping) and f.get("field") == "zone"
                                            for f in population):
        return part, log, "bad_value"
    return part, log, None


def compile_measures(raw: Any) -> tuple[Any, list[dict[str, str]]]:
    """Complete a fresh ask without changing the input. Follow-ups inherit axes from the card."""
    if not isinstance(raw, dict):
        return raw, []
    selection, comp = raw.get("selection", {}), raw.get("computation")
    if not isinstance(selection, dict) or not isinstance(comp, dict):
        return raw, []
    subject = selection.get("subject", {})
    if not isinstance(subject, dict) or comp.get("shape", "comparison") != "comparison":
        return raw, []

    # A list of subjects alone can be an ordinary ranking. Never turn it into a comparison.
    # With compare_to, subjects filter both periods (see query_spec_v2.comparison_axes).
    players, clubs = subject.get("players", []), subject.get("clubs", [])
    if not isinstance(players, list) or not isinstance(clubs, list):
        return raw, []
    axes = sum(("compare_to" in selection, "metrics" in comp, "split_by" in comp,
                "compare_to" not in selection and len(players or clubs) > 1))
    if axes != 1 or "versus" in selection:
        return raw, []

    changes = []
    updated = dict(comp)
    if "metrics" in comp:
        extras, primary = comp["metrics"], comp.get("metric")
        if not isinstance(extras, list) or not extras or len(extras) > MAX_EXTRA_METRICS:
            return raw, []
        if any(not isinstance(m, str) or m not in cat.METRICS for m in [primary, *extras]):
            return raw, []
        unique = list(dict.fromkeys([primary, *extras]))[1:]
        if not unique:
            return raw, []  # no distinct measure left to compare
        if unique != extras:
            updated["metrics"] = unique
            changes.append({"code": "dedup_metrics", "path": "computation.metrics"})
    if "shape" not in comp and ("metrics" in comp or "split_by" in comp or "compare_to" in selection):
        updated["shape"] = "comparison"
        changes.append({"code": "infer_comparison", "path": "computation.shape"})
    return ({**raw, "computation": updated}, changes) if changes else (raw, [])


def _parse(raw: Any, context: Any) -> QuerySpecV2:
    """A part's spec. *context* (the card on screen) makes it a follow-up: only what changes is applied."""
    if not isinstance(raw, dict):
        raise QuerySpecError("missing", "spec")
    stated = {k: v for k, v in raw.items() if k not in ("cleared", "v")}
    cleared = raw.get("cleared", [])
    if not isinstance(cleared, list) or not all(isinstance(p, str) for p in cleared):
        raise QuerySpecError("bad_type", "cleared")
    if context is not None:
        if not isinstance(context, dict):
            raise QuerySpecError("bad_type", "query_context")
        return followup(context, stated, tuple(cleared))
    if cleared:
        raise QuerySpecError("conflict", "cleared")
    return parse_spec_v2({**stated, "v": SPEC_VERSION})


# ----------------------------------------------------------------------------------------------------------- chips

def _chip(label: str, spec: QuerySpecV2) -> dict[str, Any]:
    return {"label": label, "spec": spec.to_dict()}


def _tapped(label: str, spec: QuerySpecV2, path: str, value: Any) -> list[dict[str, Any]]:
    """One chip: *spec* with the tap applied. None when the tap does not fit the spec."""
    try:
        return [_chip(label, apply_tap_v2(spec, path, value))]
    except QuerySpecError:
        return []


def _area_chips(raw: Mapping[str, Any], context: Any, labelled: list[tuple[str, str]]) -> list[dict[str, Any]]:
    """Chips that settle an area: the part's spec with each candidate area filled in. A map takes the in-box zone
    of that side."""
    out = []
    for label, area in labelled:
        candidate = dict(raw)
        if isinstance(candidate.get("computation"), dict):
            candidate["computation"] = {**candidate["computation"], "area": area}
        else:
            selection = dict(candidate.get("selection") or {})
            zone = cat.ZONE_AREAS["box_left" if area == "flank_left" else "box_right"][0]
            selection["events"] = {**(selection.get("events") or {}), "zone": zone}
            candidate["selection"] = selection
        try:
            out.append(_chip(label, _parse(candidate, context)))
        except QuerySpecError:
            continue
    return out


def _club_chips(spec: QuerySpecV2 | None, clubs: list[str]) -> list[dict[str, Any]]:
    if spec is None:
        return []
    return [c for name in clubs[:MAX_CHIPS] for c in _tapped(name, spec, "selection.subject.clubs", [name])]


def _unclear(part: _Part, unclear: Any, context: Any, raw_text: str, bootstrap: Mapping[str, Any],
             lang: str) -> bool:
    """The model's own question about a field with no default. Any other field is ignored (defaults apply)."""
    if not isinstance(unclear, dict) or unclear.get("field") not in UNCLEAR_FIELDS:
        return False
    name, w = unclear["field"], WORDS[lang]
    try:
        part.spec = _parse(part.raw.get("spec"), context)
    except QuerySpecError:
        part.spec = None                          # the missing field may be why it does not parse
    raw = part.raw.get("spec") if isinstance(part.raw.get("spec"), dict) else {}
    chips: list[dict[str, Any]] = []
    if name == "flank":
        side = unclear.get("side") if unclear.get("side") in ("left", "right") else "right"
        mirrored = "flank_left" if side == "right" else "flank_right"      # the defence's right is the attack's left
        chips = _area_chips(raw, context, [(w["flank_defence"][side], mirrored),
                                           (w["flank_attack"][side], f"flank_{side}")])
    elif name == "zone":
        chips = _area_chips(raw, context, [(w["zone_left"], "flank_left"), (w["zone_right"], "flank_right")])
    else:
        teams = {int(t["id"]): t for t in bootstrap.get("teams") or []}
        ids = [i for m in brakes.club_mentions(raw_text, bootstrap)
               if name == "subject" or m.kind == "club_ambiguous" for i in m.ids]
        chips = _club_chips(part.spec, [str(teams[i]["name"]) for i in dict.fromkeys(ids)])
    part.end(CLARIFICATION, f"unclear_{name}", w["ask"][name], chips)
    return True


def _lacks_subject(spec: QuerySpecV2) -> bool:
    """A data view of nobody: there is no default club or player to show."""
    sel = spec.selection
    return (spec.computation is None and not sel.subject.clubs and not sel.subject.players and not sel.versus
            and not sel.subject.my_squad and (sel.events is None or sel.events.shooter is None))


def _unsupported_template(part: _Part, lang: str) -> None:
    """The view asked for is not one the composer can draw. No card: another view would answer another question."""
    part.card = None
    part.end(NOT_SUPPORTED, f"template_{part.spec.presentation.template_hint}",
             WORDS[lang]["not_supported"].format(what=WORDS[lang]["view"]), kind=UNSUPPORTED_TEMPLATE)


def _name_question(part: _Part, mention: Any, bootstrap: Mapping[str, Any], lang: str) -> None:
    """B2: a name the part's own words hold and its spec does not use."""
    w, spec, chips = WORDS[lang], part.spec, []
    teams = {int(t["id"]): t for t in bootstrap.get("teams") or []}
    if mention.kind == "club_ambiguous":
        chips = _club_chips(spec, [str(teams[i]["name"]) for i in mention.ids])
    elif mention.kind == "club":
        club = str(teams[mention.ids[0]]["name"])
        chips = (_tapped(w["vs"].format(name=club), spec, "selection.match_set.opponent", [club])
                 + _tapped(w["only"].format(name=club), spec, "selection.subject.clubs", [club]))
    elif not spec.selection.match_set.players:
        for label, condition in (("with", "played_60"), ("without", "absent")):
            chips += _tapped(w[label].format(name=mention.written), spec, "selection.match_set.players",
                             [{"condition": condition, "player": mention.written}])
    reason = ("club_ambiguous" if mention.kind == "club_ambiguous"
              else "missing_player_in_spec" if mention.kind == "player" else "missing_club_in_spec")
    ask = w["ask"]["club"] if reason == "club_ambiguous" else w["ask"]["name"].format(written=mention.written)
    part.end(CLARIFICATION, reason, ask, chips)


# ------------------------------------------------------------------------------------------------------------ run

def _check(part: _Part, index: int, reports: list[dict], raw_text: str, bootstrap: Mapping[str, Any],
           context: Any, today: dt.date, count: int, lang: str) -> None:
    """Everything before the card: parse the part and end it if it must not run."""
    w = WORDS[lang]
    if context is None:
        compiled, part.defaults = compile_measures(part.raw.get("spec"))
        if part.defaults:
            part.raw = {**part.raw, "spec": compiled}
    if _unclear(part, part.raw.get("unclear"), context, raw_text, bootstrap, lang):
        return
    try:
        part.spec = _parse(part.raw.get("spec"), context)
    except QuerySpecError as error:
        part.error_path = _safe_path(error.path)
        if error.code == "missing" and error.path == "filters.zone":
            raw = part.raw.get("spec") if isinstance(part.raw.get("spec"), dict) else {}
            part.end(CLARIFICATION, "unclear_zone", w["ask"]["zone"], _area_chips(
                raw, context, [(w["zone_left"], "flank_left"), (w["zone_right"], "flank_right")]))
        else:
            part.end(PENDING, f"invalid_spec:{error.code}", w["pending"])
        return
    # Only a number this call sends is checked: one the card on screen already had was settled before.
    if "top_n" in ((part.raw["spec"].get("computation")) or {}):
        part.spec = brakes.stated_top_n(part.spec, raw_text)
    blocked = not_executable(part.spec)
    if blocked:
        part.end(NOT_SUPPORTED, blocked[0],
                 w["not_supported"].format(what=", ".join(w["what"].get(b, b) for b in blocked)),
                 kind=UNSUPPORTED_BASE)
        return
    held = [str(r["kind"]) for r in reports
            if r.get("part") == index or (r.get("part") is None and count == 1)]
    if brakes.asks_ownership(part.spec) and brakes.said_then(raw_text):
        held.insert(0, "ownership_then")
    part.spec, date_problem = brakes.date_part(part.spec, raw_text, bootstrap, today)
    if date_problem == "past_season":
        held.append("past_season")
    if held:
        names = contract.WORDS[lang]["kinds"]
        part.end(NOT_SUPPORTED, held[0], w["not_supported"].format(
            what=", ".join(names.get(k, k) for k in dict.fromkeys(held))),
            kind=PAST_SEASON if held[0] == "past_season" else NOT_EXPRESSIBLE)
        return
    if date_problem:
        part.end(CLARIFICATION, date_problem, w["ask"]["date"])
        return
    if part.spec.computation is None and part.spec.presentation.template_hint not in (None, "map"):
        _unsupported_template(part, lang)
        return
    if _lacks_subject(part.spec):
        teams = {int(t["id"]): t for t in bootstrap.get("teams") or []}
        ids = [i for m in brakes.club_mentions(" ".join(part.quotes), bootstrap) for i in m.ids]
        part.end(CLARIFICATION, "unclear_subject", w["ask"]["subject"],
                 _club_chips(part.spec, [str(teams[i]["name"]) for i in dict.fromkeys(ids)]))


def _compose(part: _Part, data: ComposeData, lang: str) -> None:
    card = compose(part.spec, data, lang)
    part.card = card
    level, reason = card["fallback_level"], card["reason"]
    hint = part.spec.presentation.template_hint
    if level <= LEVEL_EMPTY and hint is not None and card["template"] != hint:
        _unsupported_template(part, lang)
        return
    if level == LEVEL_ERROR:
        part.end(PENDING, reason or "composer_error", WORDS[lang]["pending"])
    elif level == LEVEL_UNSUPPORTED:
        text = next((b["fallback_text"] for b in card["blocks"] if b["id"] == "SummaryLine"), None)
        if reason == "not_expressible":              # a stated field this card cannot apply
            part.end(NOT_SUPPORTED, reason, text, card["chips"], kind=NOT_EXPRESSIBLE)
        elif reason == "player_minutes_source":
            part.end(NOT_SUPPORTED, reason, text, card["chips"], kind=UNSUPPORTED_BASE)
        elif reason == "metric_over_v2_selection":
            part.end(NOT_SUPPORTED, reason, text, card["chips"], kind=UNSUPPORTED_METRIC)
        elif reason in SHOT_REFUSALS:                # C12b: a shot computation this data cannot run (reason exact)
            part.end(NOT_SUPPORTED, reason, text, card["chips"], kind=SHOT_REFUSALS[reason])
        elif str(reason).endswith("_ambiguous"):
            part.end(CLARIFICATION, reason, text, card["chips"])
        else:
            part.end(PENDING, reason or "unresolved", text, card["chips"])
    elif level == LEVEL_EMPTY and reason != "no_matches":
        part.end(PENDING, reason or "empty", None, card["chips"])
    else:
        part.state, part.reason = ANSWERED, reason


def _today(bootstrap: Mapping[str, Any]) -> dt.date:
    from fpl_grounded_assistant.query_tool import _today as v1_today  # noqa: PLC0415

    return v1_today(dict(bootstrap))


def _data(bootstrap: Mapping[str, Any], lang: str) -> ComposeData:
    return bootstrap.get(DATA_KEY) or server_data(bootstrap, lang)


def answer_call_v2(args: Any, bootstrap: dict[str, Any], lang: str) -> dict[str, Any]:
    """One v2 ``query`` call -> the tool output ``{status, query, query_audit}``. Never raises."""
    try:
        return _answer(args, bootstrap, lang)
    except QuerySpecError as error:
        raw = args.get("parts") if isinstance(args, dict) else None
        return _output(lang, [], [], [], [], False, bootstrap, detail=error.code,
                       emitted=len(raw) if isinstance(raw, list) else 0, error_path=_safe_path(error.path))
    except Exception:  # noqa: BLE001 -- an honest "no data" beats any other tool answering in its place
        _LOG.exception("query v2 call failed")
        return _output(lang, [], [], [], [], False, bootstrap, detail="internal_error")


def _answer(args: Any, bootstrap: dict[str, Any], lang: str) -> dict[str, Any]:
    raw_parts, ignored, reports, is_followup, envelope, held = _shape(args)
    raw_text = str(bootstrap.get(RAW_QUESTION_KEY) or bootstrap.get("_question") or "")
    context = bootstrap.get(CONTEXT_KEY) if is_followup else None
    today = _today(bootstrap)
    dropped = len(raw_parts) > MAX_PARTS
    parts = []
    for raw_part in raw_parts[:MAX_PARTS]:
        normalized, log, problem = _normalize_part(raw_part)
        part = _Part(normalized, _quotes(normalized.get("quotes")), normalized_keys=log)
        if problem:
            part.end(PENDING, f"invalid_spec:{problem}", WORDS[lang]["pending"])
        elif len(parts) in held:
            part.end(PENDING, held[len(parts)], WORDS[lang]["pending"])
        parts.append(part)

    for index, part in enumerate(parts):
        if part.state is not None:
            continue
        try:
            if is_followup and index == 0 and context is None:
                part.end(PENDING, "no_card_on_screen", WORDS[lang]["pending"])
                continue
            _check(part, index, reports, raw_text, bootstrap, context if index == 0 else None, today,
                   len(parts), lang)
        except Exception:  # noqa: BLE001 -- one part never sinks the rest
            _LOG.exception("query v2: part %d failed its checks", index)
            part.end(PENDING, "internal_error", WORDS[lang]["pending"])

    # B2 over every part at once: a name one part uses, or a report quotes, is not missing from the others.
    unread: list[str] = []
    try:
        specs = [p.spec for p in parts if p.spec is not None]
        if context is not None:
            specs.append(parse_spec_v2(dict(context)))
        # A part already ended may not have parsed: its own words count as read.
        quoted = list(ignored) + reports + [{"quote": p.quotes} for p in parts if p.state is not None]
        for mention in brakes.unused_names(specs, raw_text, bootstrap, quoted):
            owners = [p for p in parts if p.state is None
                      and (len(parts) == 1 or brakes.quoted_by(mention, raw_text, p.quotes))]
            if len(owners) == 1:
                _name_question(owners[0], mention, bootstrap, lang)
            else:
                unread.append(mention.written)
    except Exception:  # noqa: BLE001
        _LOG.exception("query v2: the name check failed")

    data = None
    for index, part in enumerate(parts):
        if part.state is not None:
            continue
        try:
            data = data or _data(bootstrap, lang)
            _compose(part, data, lang)
        except Exception:  # noqa: BLE001
            _LOG.exception("query v2: part %d failed to compose", index)
            part.end(PENDING, "internal_error", WORDS[lang]["pending"])
    _read(parts, data, lang, bootstrap)
    return _output(lang, parts, ignored, reports, list(dict.fromkeys(unread)), is_followup, bootstrap,
                   dropped=dropped, emitted=len(raw_parts), envelope=envelope)


def _read(parts: list[_Part], data: ComposeData | None, lang: str, bootstrap: Mapping[str, Any]) -> None:
    """The short reading, for the first answered part that asks for one and has something to read. A reading that
    fails leaves every card as it was."""
    reader, budget = bootstrap.get(READER_KEY), bootstrap.get(READING_BUDGET_KEY)
    if data is None or reader is None or budget is None or not reading_enabled():
        return
    for part in parts:
        if part.state != ANSWERED or not wants_reading(part.spec):
            continue
        try:
            if add_reading(part.card, part.spec, data, lang, budget, reader):
                return
        except Exception:  # noqa: BLE001 -- the answer never depends on its reading
            _LOG.exception("query v2: the short reading failed")
            return


# ------------------------------------------------------------------------------------------------------ the block

def _overall(parts: list[_Part]) -> str:
    """The answer's state for the v1 projection: the best any part reached."""
    states = {p.state for p in parts}
    if ANSWERED in states:
        return contract.COMPLETE
    if CLARIFICATION in states or not states:
        return contract.NEEDS_CLARIFICATION
    return contract.DATA_UNAVAILABLE if PENDING in states else contract.UNSUPPORTED


def _schema_paths(schema, prefix=""):
    for key, child in schema.get("properties", {}).items():
        path = prefix + key
        yield path
        yield from _schema_paths(child.get("items", child), path + ".")


# Only the fixed tool schema and known internal parser paths can reach the log.
_SPEC_SCHEMA = QUERY_V2_PARAMETERS["properties"]["parts"]["items"]["properties"]["spec"]
_PATHS = frozenset(_schema_paths(_SPEC_SCHEMA)) | {
    "call", "parts", "spec", "v", "query_context", "computation.comparison_axis",
    "filters", "filters.zone", "grain", "metric", "metric_minus", "metric_plus", "operator", "top_n", "order",
}


def _safe_path(path: str) -> str:
    return path if path in _PATHS else "other"


def _output(lang: str, parts: list[_Part], ignored: list[dict], reports: list[dict], unread: list[str],
            is_followup: bool, bootstrap: Mapping[str, Any], *, detail: str | None = None,
            error_path: str = "other", emitted: int = 0, dropped: bool = False, envelope: list[dict[str, str]] | None = None) -> dict[str, Any]:
    state = _overall(parts)
    message = None
    if not parts:
        message = WORDS[lang]["nothing"]
        if reports:                                       # nothing to compute: say what was reported
            kinds = dict.fromkeys(str(r["kind"]) for r in reports)
            state = contract.UNSUPPORTED
            message = WORDS[lang]["not_supported"].format(
                what=", ".join(contract.WORDS[lang]["kinds"][k] for k in kinds))
    elif unread:
        message = WORDS[lang]["unread"].format(names=", ".join(unread))
    reason = detail or next((p.reason for p in parts if p.state != ANSWERED), None)
    block = {"v": BLOCK_VERSION, "state": state, "reason": reason, "lang": lang, "message": message,
             "parts": [p.to_dict() for p in parts],
             "context_ignored": [str(i.get("quote") or "") for i in ignored],
             "not_expressible": [{"kind": r["kind"], "quote": r.get("quote"), "part": r.get("part")} for r in reports],
             "unread": unread, "followup_of_card": is_followup, "parts_dropped": dropped}
    audit: dict[str, Any] = {
        "state": state, "reason": reason, "brake": None, "door": BLOCK_VERSION, "followup": is_followup,
        "parts": [{"state": p.state, "reason": p.reason, "reason_kind": p.reason_kind,
                   "fallback_level": p.card["fallback_level"] if p.card else None,
                   "normalized_keys": list(p.normalized_keys)} for p in parts],
    }
    # The two budgets are counted apart: what it cost to read the question, and what it cost to write a reading.
    budget: dict[str, Any] = {"interpretation_calls": 1, "reading_calls": 0}
    reading = bootstrap.get(READING_BUDGET_KEY)
    if reading and reading["reading_outcome"] is not None:     # the turn's totals: counts and an outcome, no text
        budget.update(reading)
    preroute = bootstrap.get(PREROUTE_KEY)
    if preroute:
        budget["preroute"] = dict(preroute)
    # Reasons here are internal enums or report kinds validated by _shape. Never copy raw keys or quotes.
    from .query_split_v2 import candidates

    facts = bootstrap.get("_query_split_facts")
    if facts is None:
        facts = {"candidates": len(candidates(str(bootstrap.get(RAW_QUESTION_KEY) or bootstrap.get("_question") or ""))),
                 "plan": "disabled", "fallback": False, "spans": []}
    terminals = [{"outcome": ANSWERED if p.state == ANSWERED else p.reason, "state": p.state,
                  "kind": p.reason_kind or "none", "path": p.error_path, "emitted": True,
                  "defaults": p.defaults} for p in parts]
    if detail:
        terminals = [{"outcome": "invalid_spec:" + detail, "path": error_path, "emitted": True}
                     for _ in range(emitted)]
    else:
        terminals.extend({"outcome": "dropped", "emitted": True} for _ in range(emitted - len(parts)))
    trace = {**facts, "parts": terminals, "emitted": len(terminals), "truncated": dropped}
    if not parts:
        trace.update(empty=detail or (reports[0]["kind"] if reports else "empty_parts"), path=error_path)
    budget["trace"] = trace
    audit["budget"] = budget
    if detail:
        audit["detail"] = detail
    if envelope:
        audit["envelope"] = list(envelope)
    return {"status": "ok" if state == contract.COMPLETE else state, "query": block, "query_audit": audit}


def final_text_v2(block: Mapping[str, Any]) -> str:
    """The whole answer for the text surface: per part, its reading line and then its card or its message."""
    chunks = []
    for part in block["parts"]:
        card, lines = part.get("card"), []
        carried = part.get("carried")
        if carried:                                   # C12c: an ask another tool answered, its own text
            chunks.append(str(carried.get("text") or WORDS[block["lang"]]["pending"]))
            continue
        if card and card["reading"]["text"]:
            lines.append(contract.PREFIX[block["lang"]] + card["reading"]["text"])
        if part["state"] == ANSWERED:
            lines += [b["fallback_text"] for b in card["blocks"] if b["id"] not in ("ReadingLine", "ShotMap")]
        elif part["message"]:
            lines.append(part["message"])
        elif card:
            lines += [b["fallback_text"] for b in card["blocks"] if b["id"] == "CoverageLine"]
        chunks.append("\n".join(lines or [WORDS[block["lang"]]["pending"]]))
    if block["message"]:
        chunks.append(block["message"])
    return "\n\n".join(chunks)
