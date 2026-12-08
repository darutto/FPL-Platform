"""``compose``: a v2 spec and its data -> one card of blocks, never empty (composable answers, PR 4).

    compose(spec, data, lang) -> {v, kind: "compose", template, fallback_level, spec, reading, blocks[],
                                  coverage}

Code picks the template from the spec's shape and grain; ``presentation.template_hint`` is used only when it
fits. Templates in this PR: ``map`` (a club's or a selection's shots) and the v1 engine's ``ranking`` /
``comparison`` (same numbers as today, through ``to_v1``).

The fallback ladder (``fallback_level``, an audit enum); every level renders something:

    1  a template fits
    2  composed by shape: team-match rows -> MatchBars + StatGrid (score metrics only); shots -> ShotMap
    3  the selection is empty or not covered -> ReadingLine + CoverageLine (what is missing) + a nearby chip
    4  not executable yet -> a refusal card naming the braked part + the nearest chip
    5  the composer failed -> the reading line as code text

Numbers are formatted on the server (``block_contract.formatted``: dot decimals in ES and EN). Every block passes
``block_errors``. Presentation never changes a number: the StatGrid is computed on the stated selection (events
included) and says which subset it is when the selection names one («xG de los tiros que acabaron en gol»).
Visual toggles are card state on the UI side and never reach this function.

Shot detail (player, minute, opponent, xG, outcome) goes out per view only: the shots of this card's selection,
never a season dump, never an export (StrikerAPI terms, read 2026-11-29).

``presentation.extras``: this PR adds no extra block (each extra needs props the UI draws, PR 5); the card lists
them in ``extras_unused`` so nothing asked for is dropped without a trace.

Behind ``FPL_COMPOSER`` (``POST /card`` kind ``compose`` is off without it).
"""
from __future__ import annotations

import logging
from dataclasses import dataclass, replace
from typing import Any, Callable, Mapping

from fpl_grounded_assistant import query_catalogue as cat
from fpl_grounded_assistant.block_contract import Block, block_errors, formatted
from fpl_grounded_assistant.dataset_grains import (CONFIRMED_ZERO, COVERED, MISSING, PENDING, Dataset, ShotSource,
                                                   shot_dataset, team_match_dataset)
from fpl_grounded_assistant.match_selection import BatchMinutes, Context, MinutesSource, Selected, select_matches
from fpl_grounded_assistant.query_reading import WORDS as READING_WORDS, gameweeks_text
from fpl_grounded_assistant.query_alternatives_v2 import alternatives, chip
from fpl_grounded_assistant.query_reading_v2 import ReadingPart, reading_line, reading_parts
from fpl_grounded_assistant.query_spec import QuerySpecError
from fpl_grounded_assistant.shooter_names import AMBIGUOUS, NO_PROFILE, ShooterMatch, resolve_shooter, roster_of
from fpl_grounded_assistant.query_spec_v2 import (Events, MatchSet, QuerySpecV2, Window, map_events, not_executable,
                                                  unsayable)

_LOG = logging.getLogger(__name__)

COMPOSE_VERSION = 1
LEVEL_TEMPLATE, LEVEL_SHAPE, LEVEL_EMPTY, LEVEL_UNSUPPORTED, LEVEL_ERROR = 1, 2, 3, 4, 5
SCORE_METRICS = ("team_goals", "team_goals_conceded", "team_clean_sheets")

WORDS: dict[str, dict[str, str]] = {
    "es": {"shots": "Tiros", "goals": "Goles", "xg": "xG", "per_match": "Tiros por partido",
           "of_goal": "de los tiros que acabaron en gol", "of_on_target": "de los tiros a puerta",
           "of_off_target": "de los tiros fuera", "of_blocked": "de los tiros bloqueados",
           "of_events": "de los tiros elegidos",
           "covered": "Con datos: {gws}", "missing": "{gws} sin datos aún", "pending": "{gws} por jugar",
           "zero": "{gws} sin tiros", "nothing": "Sin partidos en esa selección.",
           "not_yet": "Aún no disponible: {what}", "error": "No pude armar la tarjeta.",
           "unresolved": "No encuentro: {names}",
           "player_minutes_source": "partidos con o sin un jugador (aquí no tengo sus minutos)",
           "cannot_apply": "Todavía no puedo aplicar aquí: {what}",
           "fields": {"subject.players": "un jugador como sujeto", "subject.positions": "la posición",
                      "subject.my_squad": "tu equipo", "versus": "dos sujetos cara a cara",
                      "side": "tiros a favor o en contra", "events": "el filtro de tiros",
                      "population": "el filtro de filas", "compare_to": "la comparación",
                      "computation.area": "la zona", "subject.clubs": "un total que no es de un solo equipo"},
           "chip.ranking": "Clasificación de equipos (temporada)",
           "shooter_not_found": "No encuentro tiros con ese nombre: {name}",
           "shooter_no_profile": "No encuentro tiros registrados con el nombre {name} en estas jornadas",
           "shooter_moved": "{name} cambió de club y aún no tengo tiros suyos con el actual, así que no puedo "
                            "emparejarlo",
           "shooter_unmatched": "No puedo saber qué tiros son de {name}",
           "shooter_ambiguous": "¿Qué jugador es «{name}»?",
           "map_label": "Mapa de tiros: {n} tiros", "goals_for": "Goles", "conceded": "Goles en contra",
           "clean_sheets": "Porterías a cero", "per_gw": "por partido", "stamp": "Datos de tiros: {label}",
           "player": {"player_comparison": "comparar dos tramos de un jugador",
                      "template_not_built": "esa tarjeta de jugador",
                      "metric_grain": "esa métrica para un jugador",
                      "snapshot_no_window": "un valor de hoy en otro periodo (solo lo tengo para hoy)",
                      "snapshot_no_series": "una serie de un valor que solo tengo para hoy",
                      "series_several_players": "una serie de varios jugadores a la vez",
                      "no_minutes": "{name} no tiene minutos en esos partidos",
                      "no_matches": "{name} no tiene partidos en esa selección",
                      "low_minutes": "Pocos minutos: {minutes}' (una lista pide al menos {floor}')",
                      "minutes": "{minutes}' en {matches} partidos", "today": "hoy",
                      "per_gw": "por jornada"}},
    "en": {"shots": "Shots", "goals": "Goals", "xg": "xG", "per_match": "Shots per match",
           "of_goal": "of the shots that ended in a goal", "of_on_target": "of the shots on target",
           "of_off_target": "of the shots off target", "of_blocked": "of the blocked shots",
           "of_events": "of the chosen shots",
           "covered": "With data: {gws}", "missing": "{gws} no data yet", "pending": "{gws} to be played",
           "zero": "{gws} no shots", "nothing": "No matches in that selection.",
           "not_yet": "Not available yet: {what}", "error": "I could not build the card.",
           "unresolved": "Not found: {names}",
           "player_minutes_source": "matches with or without a player (I have no minutes for him here)",
           "cannot_apply": "I can't apply this here yet: {what}",
           "fields": {"subject.players": "a player as the subject", "subject.positions": "the position",
                      "subject.my_squad": "your squad", "versus": "two subjects head to head",
                      "side": "shots for or against", "events": "the shot filter",
                      "population": "the row filter", "compare_to": "the comparison",
                      "computation.area": "the area", "subject.clubs": "a total that is not one club's"},
           "chip.ranking": "Team ranking (season)",
           "shooter_not_found": "I find no shots under that name: {name}",
           "shooter_no_profile": "I can't find shots on record under the name {name} in these gameweeks",
           "shooter_moved": "{name} changed clubs and I have no shot of his for the current one yet, so I cannot "
                            "match him",
           "shooter_unmatched": "I cannot tell which shots are {name}'s",
           "shooter_ambiguous": "Which player is “{name}”?",
           "map_label": "Shot map: {n} shots", "goals_for": "Goals", "conceded": "Goals conceded",
           "clean_sheets": "Clean sheets", "per_gw": "per match", "stamp": "Shot data: {label}",
           "player": {"player_comparison": "comparing two spells of one player",
                      "template_not_built": "that player card",
                      "metric_grain": "that metric for a player",
                      "snapshot_no_window": "today's value over another period (I only have it for today)",
                      "snapshot_no_series": "a series of a value I only have for today",
                      "series_several_players": "a series of several players at once",
                      "no_minutes": "{name} has no minutes in those matches",
                      "no_matches": "{name} has no matches in that selection",
                      "low_minutes": "Few minutes: {minutes}' (a list asks for at least {floor}')",
                      "minutes": "{minutes}' in {matches} matches", "today": "today",
                      "per_gw": "per gameweek"}},
}
_OUTCOME_WORD = {"goal": "goal", "on_target": "on target", "off_target": "off target", "blocked": "blocked"}
_OUTCOME_ES = {"goal": "Gol", "on_target": "A puerta", "off_target": "Fuera", "blocked": "Bloqueado"}
_OUTCOME_EN = {"goal": "Goal", "on_target": "On target", "off_target": "Off target", "blocked": "Blocked"}


@dataclass
class ComposeData:
    bootstrap: Mapping[str, Any]
    calendar: list[Mapping[str, Any]]
    shots: ShotSource | None = None
    minutes: MinutesSource | None = None
    stamp: str | None = None                      # the shot store's provenance, already in words
    batch: Any = None                             # the v1 engine's per-GW batch (ranking / comparison)
    roster: Mapping[str, Any] | None = None       # every shooter in the store (shooter_names.roster_of)
    #: gameweeks -> a minutes source (the engine's own batch as ``BatchMinutes``). Called only for a card that has
    #: a player condition and stands on its own selection.
    load_minutes: Callable[[tuple[int, ...]], MinutesSource] | None = None


# ----------------------------------------------------------------------------------------------------- helpers

def _codes(bootstrap: Mapping[str, Any]) -> dict[int, str]:
    return {int(t["id"]): str(t.get("short_name") or "") for t in bootstrap.get("teams") or []}


def _current_open_gw(bootstrap: Mapping[str, Any]) -> int | None:
    for e in bootstrap.get("events") or []:
        if e.get("is_current") and not e.get("finished"):
            return int(e["id"])
    return None


def _reading(spec: QuerySpecV2, selected: Selected | None, data: ComposeData, lang: str) -> dict[str, Any]:
    parts = reading_parts(spec, selected)
    open_gw = _current_open_gw(data.bootstrap)
    # Only when this selection has a match in the open gameweek still to come: otherwise there is nothing to wait for.
    if (open_gw is not None and selected is not None and spec.selection.match_set.window.kind not in ("gw", "gw_range")
            and any(m.gameweek == open_gw for m in selected.pending)):
        parts.append(ReadingPart("open_gw", {"gws": (open_gw,)}))
    return {"parts": [{"key": p.key, "text": reading_line([p], lang), "alternatives": alternatives(spec, p.key, lang)}
                      for p in parts],
            "text": reading_line(parts, lang)}


def _gws_text(fixture_ids: set[int], by_fixture: Mapping[int, int], lang: str) -> str:
    return gameweeks_text(sorted({by_fixture[f] for f in fixture_ids if f in by_fixture}), lang)


def _coverage(dataset: Dataset, selected: Selected, lang: str) -> tuple[dict[str, Any], Block]:
    w = WORDS[lang]
    gw_of = {m.fixture_id: m.gameweek for m in selected.matches + selected.pending + selected.unknown}
    covered = {**{m.fixture_id: MISSING for m in selected.unknown}, **dataset.coverage}
    states = {state: {f for f, s in covered.items() if s == state}
              for state in (COVERED, CONFIRMED_ZERO, MISSING, PENDING)}
    lines = []
    if states[COVERED]:
        lines.append(w["covered"].format(gws=_gws_text(states[COVERED], gw_of, lang)))
    if states[CONFIRMED_ZERO]:
        lines.append(w["zero"].format(gws=_gws_text(states[CONFIRMED_ZERO], gw_of, lang)))
    if states[MISSING]:
        lines.append(w["missing"].format(gws=_gws_text(states[MISSING], gw_of, lang)))
    if states[PENDING]:
        lines.append(w["pending"].format(gws=_gws_text(states[PENDING], gw_of, lang)))
    text = " · ".join(lines) or w["nothing"]
    props = {state: _gws_text(ids, gw_of, lang) for state, ids in
             (("covered", states[COVERED] | states[CONFIRMED_ZERO]), ("missing", states[MISSING]),
              ("pending", states[PENDING]))}
    summary = {state: sorted(ids) for state, ids in states.items()}
    return summary, Block("CoverageLine", props, text)


def _subset_phrase(spec: QuerySpecV2, lang: str) -> str:
    events = spec.selection.events
    if events is None or events.to_dict() == {}:
        return ""
    w = WORDS[lang]
    if events.outcome and len(events.outcome) == 1 and set(events.to_dict()) == {"outcome"}:
        return w[f"of_{events.outcome[0]}"]
    return w["of_events"]


def _card(template: str, level: int, spec: QuerySpecV2, reading: dict[str, Any], blocks: list[Block],
          coverage: Mapping[str, Any] | None = None, reason: str | None = None,
          chips: list[dict[str, Any]] | None = None) -> dict[str, Any]:
    errors = [(b.id, e) for b in blocks for e in block_errors(b)]
    if errors:
        raise AssertionError(f"block contract broken: {errors}")
    return {"v": COMPOSE_VERSION, "kind": "compose", "template": template, "fallback_level": level,
            "reason": reason, "spec": spec.to_dict(), "reading": reading,
            "blocks": [b.to_dict() for b in blocks], "coverage": dict(coverage or {}), "chips": chips or [],
            "extras_unused": list(spec.presentation.extras)}


def _pinned(spec: QuerySpecV2, template: str) -> QuerySpecV2:
    """*spec* as a card echoes it back: with its template. A tap edits that spec and keeps its presentation, so the
    edited card stays the same kind of card, or refuses; it never turns into another."""
    return replace(spec, presentation=replace(spec.presentation, template_hint=template))


def _reading_block(reading: Mapping[str, Any]) -> Block:
    # Alternatives travel on the card's ``reading`` (taps hold spec values); the block keeps its words only.
    parts = [{k: v for k, v in p.items() if k != "alternatives"} for p in reading["parts"]]
    return Block("ReadingLine", {"parts": parts}, reading["text"] or "·")


def _wider_chip(spec: QuerySpecV2, lang: str) -> dict[str, Any]:
    """The nearest wider selection: the whole season, other dimensions kept."""
    ms = replace(spec.selection.match_set, window=Window("season"), last_matches=None)
    return chip("wider", replace(spec, selection=replace(spec.selection, match_set=ms), defaults_applied=()), lang)


# ------------------------------------------------------------------------------------------------- templates

def _club_ids(spec: QuerySpecV2, data: ComposeData) -> set[int]:
    ctx = Context(data.bootstrap, data.calendar, data.minutes)
    return {ctx.club_id(name) for name in spec.selection.subject.clubs}


def _with_shooter(spec: QuerySpecV2, shooter: str | None) -> QuerySpecV2:
    """*spec* with its player filter set to *shooter* (None: nobody's), wherever the player was stated."""
    sel = spec.selection
    events = replace(sel.events or Events(), shooter=shooter)
    return replace(spec, selection=replace(sel, subject=replace(sel.subject, players=()),
                                           events=events if events.to_dict() else None), defaults_applied=())


def _no_shooter(spec: QuerySpecV2, shooter: ShooterMatch, data: ComposeData, selected: Selected,
                reading: dict[str, Any], lang: str) -> dict[str, Any]:
    """Level 4: no shot can be said to be his. Said, and never drawn as «0 shots»."""
    text = WORDS[lang][shooter.reason].format(name=shooter.name)
    blocks = [_reading_block(reading), Block("SummaryLine", {"text": text}, text)]
    coverage: dict[str, Any] = {}
    if shooter.reason == NO_PROFILE:              # the matches «these gameweeks» means, named
        coverage, coverage_block = _coverage(shot_dataset(selected, data.shots, spec.selection.side), selected, lang)
        blocks.append(coverage_block)
    if shooter.reason == AMBIGUOUS:               # each chip holds the player's id: the one unambiguous spelling
        chips = [{"label": label, "spec": _with_shooter(spec, str(element_id)).to_dict()}
                 for element_id, label in shooter.candidates[:2]]
    else:
        chips = [chip("without_unapplied", _with_shooter(spec, None), lang)]
    return _card("refusal", LEVEL_UNSUPPORTED, spec, reading, blocks, coverage, reason=shooter.reason, chips=chips)


def _map(spec: QuerySpecV2, data: ComposeData, selected: Selected, lang: str) -> dict[str, Any]:
    w = WORDS[lang]
    reading = _reading(spec, selected, data, lang)
    events = map_events(spec)
    if data.shots is None:
        dataset = Dataset("shot", (), {**{m.fixture_id: MISSING for m in selected.matches},
                                       **{m.fixture_id: PENDING for m in selected.pending}})
    else:
        if events is not None and events.shooter is not None:
            known = {r.shooter.casefold() for r in data.shots.rows()}
            if known:                             # an empty store says its matches are missing, further down
                shooter = resolve_shooter(events.shooter, _club_ids(spec, data), data.bootstrap, known, data.roster)
                if shooter.reason is not None:
                    return _no_shooter(spec, shooter, data, selected, reading, lang)
                events = replace(events, shooter=shooter.store_name)
        dataset = shot_dataset(selected, data.shots, spec.selection.side, events)
    coverage, coverage_block = _coverage(dataset, selected, lang)
    stand_on = set(dataset.in_state(COVERED)) | set(dataset.in_state(CONFIRMED_ZERO))
    if not stand_on:                                           # level 3: nothing to draw, and it says why
        return _card("map", LEVEL_EMPTY, spec, reading, [_reading_block(reading), coverage_block], coverage,
                     reason="not_covered" if selected.matches or selected.unknown else "no_matches",
                     chips=[_wider_chip(spec, lang)])

    codes = _codes(data.bootstrap)
    opponent = {(m.fixture_id, m.team): m.opponent for m in selected.matches}
    side_team = {m.fixture_id: m.team for m in selected.matches}
    rows = dataset.rows
    names = _OUTCOME_ES if lang == "es" else _OUTCOME_EN
    shots = []
    for r in rows:
        opp = opponent.get((r.fixture_id, r.team)) or opponent.get((r.fixture_id, side_team.get(r.fixture_id)))
        shots.append({"x": formatted(r.x, 3), "y": formatted(r.y, 3), "xg": formatted(r.xg, 2),
                      "outcome": r.outcome, "player": r.shooter,
                      "minute": formatted(r.minute) if r.minute is not None else None,
                      "opponent_short": codes.get(opp, ""), "outcome_label": names[r.outcome]})
    goals = sum(1 for r in rows if r.outcome == "goal")
    xg = round(sum(r.xg for r in rows), 2)
    subset = _subset_phrase(replace(spec, selection=replace(spec.selection, events=map_events(spec))), lang)

    def label(word: str) -> str:
        return f"{word} {subset}".strip()

    stats = [{"label": label(w["shots"]), "value": formatted(len(rows))},
             {"label": label(w["goals"]), "value": formatted(goals)},
             {"label": label(w["xg"]), "value": formatted(xg, 2)}]
    stat_text = " · ".join(f"{s['label']} {s['value'].display}" for s in stats)

    per_match = []
    gw_of = {m.fixture_id: m for m in selected.matches + selected.pending + selected.unknown}
    for fixture_id in sorted(gw_of, key=lambda f: (gw_of[f].kickoff, f)):
        m = gw_of[fixture_id]
        state = dataset.coverage.get(fixture_id, MISSING)
        n = sum(1 for r in rows if r.fixture_id == fixture_id)
        per_match.append({"label": codes.get(m.opponent, ""), "gameweek": gameweeks_text((m.gameweek,), lang),
                          "status": state, "size": formatted(n if state in (COVERED, CONFIRMED_ZERO) else 0),
                          "text": str(n) if state in (COVERED, CONFIRMED_ZERO) else "—"})
    blocks = [
        _reading_block(reading),
        Block("StatGrid", {"columns": formatted(3), "stats": stats}, stat_text),
        Block("ShotMap", {"shots": shots, "frame": "attack", "label": w["map_label"].format(n=len(rows))},
              w["map_label"].format(n=len(rows))),
        Block("MatchBars", {"label": f"{w['shots']} · {w['per_gw']}", "points": per_match},
              " · ".join(f"{p['gameweek']} {p['label']} {p['text']}" for p in per_match)),
        coverage_block,
    ]
    if data.stamp:
        blocks.append(Block("ProvenanceStamp", {"provenance": {"label": data.stamp}},
                            w["stamp"].format(label=data.stamp)))
    return _card("map", LEVEL_TEMPLATE, spec, reading, blocks, coverage)


def _team_series(spec: QuerySpecV2, data: ComposeData, selected: Selected, lang: str) -> dict[str, Any]:
    """Level 2: a score metric over team-match rows (no v1 equivalent, e.g. vs a group)."""
    w = WORDS[lang]
    spec = _pinned(spec, "series")
    reading = _reading(spec, selected, data, lang)
    dataset = team_match_dataset(selected)
    coverage, coverage_block = _coverage(dataset, selected, lang)
    if not selected.matches:
        return _card("series", LEVEL_EMPTY, spec, reading, [_reading_block(reading), coverage_block], coverage,
                     reason="not_covered" if selected.unknown else "no_matches", chips=[_wider_chip(spec, lang)])
    metric = spec.computation.metric
    value_of = {"team_goals": lambda m: m.goals_for, "team_goals_conceded": lambda m: m.goals_against,
                "team_clean_sheets": lambda m: int(m.goals_against == 0)}[metric]
    word = {"team_goals": w["goals_for"], "team_goals_conceded": w["conceded"],
            "team_clean_sheets": w["clean_sheets"]}[metric]
    codes = _codes(data.bootstrap)
    points = [{"label": codes.get(m.opponent, ""), "gameweek": gameweeks_text((m.gameweek,), lang),
               "status": COVERED, "size": formatted(value_of(m)), "text": str(value_of(m))}
              for m in selected.matches]
    points += [{"label": codes.get(m.opponent, ""), "gameweek": gameweeks_text((m.gameweek,), lang),
                "status": PENDING, "size": formatted(0), "text": "—"} for m in selected.pending]
    points += [{"label": codes.get(m.opponent, ""), "gameweek": gameweeks_text((m.gameweek,), lang),
                "status": MISSING, "size": formatted(0), "text": "—"} for m in selected.unknown]
    total = sum(value_of(m) for m in selected.matches)
    blocks = [_reading_block(reading),
              Block("StatGrid", {"columns": formatted(1), "stats": [{"label": word, "value": formatted(total)}]},
                    f"{word} {total}"),
              Block("MatchBars", {"label": f"{word} · {w['per_gw']}", "points": points},
                    " · ".join(f"{p['gameweek']} {p['label']} {p['text']}" for p in points)),
              coverage_block]
    return _card("series", LEVEL_SHAPE, spec, reading, blocks, coverage)


def _selector_reading(spec: QuerySpecV2, result: Any, block: Mapping[str, Any], data: ComposeData,
                      lang: str) -> dict[str, Any]:
    """The reading line of a ranking over a v2 set. Which matches: the v2 parts, over what the ENGINE selected (so
    the line names the matches behind the numbers, with every default). What was computed: v1's other parts."""
    matches = _reading(spec, result.selected, data, lang)["parts"]
    if result.provisional:
        matches.append({"key": "provisional", "text": READING_WORDS[lang]["provisional"], "alternatives": []})
    parts: list[dict[str, Any]] = []
    for part in block["reading"]["parts"]:
        if part["kind"] == "window":                      # v1's placeholder window gives way to the v2 parts
            parts += matches
        elif part["kind"] != "condition":                 # said by the v2 parts
            parts.append({"key": part["kind"], "text": part["label"],
                          "alternatives": alternatives(spec, part["kind"], lang)})
    return {"parts": parts, "text": " · ".join(p["text"] for p in parts)}


def _v1(spec: QuerySpecV2, data: ComposeData, lang: str) -> dict[str, Any] | None:
    """Ranking / comparison through the v1 engine: the same numbers as today. None when v1 cannot say it."""
    from fpl_grounded_assistant.query_contract import build  # noqa: PLC0415
    from fpl_grounded_assistant.query_engine import run_query, selector_gameweeks  # noqa: PLC0415
    from fpl_grounded_assistant.query_spec_v2 import over_selector, to_v1  # noqa: PLC0415

    try:
        v1, over = to_v1(spec), None
    except QuerySpecError:
        found = over_selector(spec)                       # a ranking whose matches the selector chooses
        if found is None:
            return None
        v1, over = found
    if over is not None:
        if data.batch is None:
            from fpl_grounded_assistant.query_tool import run_over_selector  # noqa: PLC0415

            result = run_over_selector(v1, over, dict(data.bootstrap), data.calendar)
        else:
            wanted = selector_gameweeks(over, data.bootstrap, data.calendar)
            result = run_query(v1, data.bootstrap, data.batch, match_set=over, gameweeks=wanted)
        block = build(v1, result, data.bootstrap, lang)["query"]
        reading = _selector_reading(spec, result, block, data, lang)
    else:
        if data.batch is None:                            # the server: the query tool loads its own batch
            from fpl_grounded_assistant.query_tool import run_spec  # noqa: PLC0415

            block = run_spec(v1, dict(data.bootstrap), lang)["query"]
            result = None
        else:
            result = run_query(v1, data.bootstrap, data.batch)
            block = build(v1, result, data.bootstrap, lang)["query"]
        reading = {"parts": [{"key": p["kind"], "text": p["label"],
                              "alternatives": alternatives(spec, p["kind"], lang)}
                             for p in block["reading"]["parts"]],
                   "text": block["reading"]["text"]}
    template = "comparison" if spec.computation.shape == "comparison" else "ranking"
    spec = _pinned(spec, template)
    if block.get("table"):
        table = block["table"]
        blocks = [_reading_block(reading),
                  Block("StatTable", {"columns": [c["header"] for c in table["columns"]], "rows": table["rows"]},
                        "\n".join(" | ".join(r) for r in table["rows"]) or reading["text"])]
        return _card(template, LEVEL_TEMPLATE, spec, reading, blocks)
    if block.get("comparison"):
        sides = block["comparison"]["sides"]
        rows = [[s["label"], s["value_text"], str(s["n"])] for s in sides]
        blocks = [_reading_block(reading),
                  Block("StatTable", {"columns": ["", "", "n"], "rows": rows},
                        " · ".join(f"{r[0]} {r[1]}" for r in rows))]
        return _card(template, LEVEL_TEMPLATE, spec, reading, blocks)
    reason = block.get("reason") or (result.reason if result is not None else None) or "empty"
    return _card(template, LEVEL_EMPTY, spec, reading,
                 [_reading_block(reading), Block("SummaryLine", {"text": block.get("message") or reading["text"]},
                                                 block.get("message") or reading["text"])],
                 reason=reason, chips=[_wider_chip(spec, lang)])


# ---------------------------------------------------------------------------------- player subject (C11a)
#
# Named players (``selection.subject.players``) over the v1 engine's own rows: the same batch, floors-as-notes,
# pending and double-gameweek rules as a ranking. Value (one player, the default), a table (several, or a ranking
# hint) and a series per gameweek. A name is resolved by the deterministic resolver; a miss or a tie is a
# clarification with one chip per candidate, never a guess. What is not executable keeps its own reason.

_PLAYER_TEMPLATES = (None, "value", "ranking", "series")


def _player_subject(spec: QuerySpecV2) -> bool:
    """A computation whose subject is named players (player grain). A team-grain spec that names a player still
    refuses the field, as before."""
    sel = spec.selection
    return (spec.computation is not None and sel.subject.kind == "player" and bool(sel.subject.players)
            and not _wants_map(spec))


def _player_refusal(spec: QuerySpecV2, data: ComposeData, reason: str, lang: str,
                    chips: list[dict[str, Any]] | None = None) -> dict[str, Any]:
    reading = _reading(spec, None, data, lang)
    text = WORDS[lang]["cannot_apply"].format(what=WORDS[lang]["player"][reason])
    return _card("refusal", LEVEL_UNSUPPORTED, spec, reading,
                 [_reading_block(reading), Block("SummaryLine", {"text": text}, text)],
                 reason=reason, chips=chips if chips is not None else [_wider_chip(spec, lang)])


def _current_gw(bootstrap: Mapping[str, Any]) -> int | None:
    for e in bootstrap.get("events") or []:
        if e.get("is_current"):
            return int(e["id"])
    return None


def _snapshot_today(spec: QuerySpecV2, data: ComposeData) -> bool:
    """A snapshot metric is today's value: no window, the season, or the current gameweek all mean today."""
    ms = spec.selection.match_set
    if replace(ms, window=Window("season")) != MatchSet():
        return False
    w = ms.window
    # "season" is the default window, so stating it is the same as stating none: today's value.
    return w.kind == "season" or (w.kind == "gw" and w.value == _current_gw(data.bootstrap))


def _as_today(spec: QuerySpecV2) -> QuerySpecV2:
    return replace(spec, selection=replace(spec.selection, match_set=MatchSet()), defaults_applied=())


def _named_v1(spec: QuerySpecV2) -> tuple[Any, MatchSet | None]:
    """(v1's spec for the arithmetic, a v2 match set for the selector or None). The players are the engine's
    ``named``; a stated club stays v1's club filter (it settles a tie between two players of one name)."""
    from fpl_grounded_assistant.query_spec_v2 import over_selector, to_v1  # noqa: PLC0415

    bare = replace(spec, selection=replace(spec.selection, subject=replace(spec.selection.subject, players=())))
    try:
        return to_v1(bare), None
    except QuerySpecError:
        found = over_selector(bare)
        if found is None:
            raise
        return found


def named_player_result(spec: QuerySpecV2, data: ComposeData) -> Any:
    """The v1 engine's result for the subject's named players over the spec's match set (``QueryResult``).

    Rows: one per resolved player that has a value, in the order named, never cut by ``top_n`` and never dropped
    by a minutes floor (``min_minutes`` still says the floor a list would apply). ``Row.per_gw``: one entry per
    gameweek of the window: (gw, value or None, covered | pending | missing). For C11b: one side of a comparison
    goes in as a ``shape: list`` spec."""
    from fpl_grounded_assistant.query_engine import run_query, selector_gameweeks  # noqa: PLC0415

    v1, over = _named_v1(spec)
    named = spec.selection.subject.players
    if data.batch is None:                           # the server: the query tool loads its own batch
        from fpl_grounded_assistant.query_tool import run_named  # noqa: PLC0415

        return run_named(v1, over, named, dict(data.bootstrap), data.calendar)
    if over is not None:
        wanted = selector_gameweeks(over, data.bootstrap, data.calendar)
        return run_query(v1, data.bootstrap, data.batch, match_set=over, gameweeks=wanted, named=named)
    return run_query(v1, data.bootstrap, data.batch, named=named)


def _player_chips(spec: QuerySpecV2, clarify: Mapping[str, Any]) -> list[dict[str, Any]]:
    """One chip per candidate: the whole spec with the unclear name replaced by the player's id (the one spelling
    the resolver cannot find ambiguous)."""
    written = clarify.get("written")
    chips = []
    for candidate in clarify.get("candidates") or ():
        players = tuple(str(candidate["id"]) if p == written else p for p in spec.selection.subject.players)
        chosen = replace(spec, selection=replace(spec.selection, subject=replace(spec.selection.subject,
                                                                                 players=players)),
                         defaults_applied=())
        chips.append({"label": f"{candidate['web_name']} ({candidate['team_short']})", "spec": chosen.to_dict()})
    return chips


def _metric_word(spec: QuerySpecV2, block: Mapping[str, Any]) -> str:
    return next((p["label"] for p in block["reading"]["parts"] if p["kind"] == "metric"),
                cat.METRICS[spec.computation.metric].name.get("es", spec.computation.metric))


def _player_reading(spec: QuerySpecV2, result: Any, block: Mapping[str, Any], over: Any, data: ComposeData,
                    lang: str) -> dict[str, Any]:
    if over is not None:
        return _selector_reading(spec, result, block, data, lang)
    return {"parts": [{"key": p["kind"], "text": p["label"], "alternatives": alternatives(spec, p["kind"], lang)}
                      for p in block["reading"]["parts"]],
            "text": block["reading"]["text"]}


def _decimals(metric: str, value: float) -> int:
    unit = cat.METRICS[metric].unit
    if unit in ("gbp_m", "percent"):
        return 1
    if unit in ("count", "order", "minutes", "points", "matches") and float(value).is_integer():
        return 0
    return 2


def _gw_coverage(points: list[tuple[int, str]], lang: str) -> Block:
    w = WORDS[lang]
    by = {state: tuple(gw for gw, s in points if s == state) for state in (COVERED, MISSING, PENDING)}
    props = {"covered": gameweeks_text(by[COVERED], lang), "missing": gameweeks_text(by[MISSING], lang),
             "pending": gameweeks_text(by[PENDING], lang)}
    lines = [w[key].format(gws=props[key]) for key in ("covered", "missing", "pending") if by[
        {"covered": COVERED, "missing": MISSING, "pending": PENDING}[key]]]
    return Block("CoverageLine", props, " · ".join(lines) or w["nothing"])


def _gw_opponents(team_code: str, gw: int, data: ComposeData) -> str:
    codes = _codes(data.bootstrap)
    team_id = next((i for i, c in codes.items() if c == team_code), None)
    out = []
    for fx in data.calendar:
        if fx.get("event") != gw or team_id not in (fx.get("team_h"), fx.get("team_a")):
            continue
        out.append(codes.get(fx["team_a"] if fx["team_h"] == team_id else fx["team_h"], ""))
    return "+".join(o for o in out if o)


def player_clarification(spec: QuerySpecV2, result: Any, block: Mapping[str, Any],
                         reading: dict[str, Any]) -> dict[str, Any] | None:
    """The pick-wizard card when a named player does not resolve to one; None otherwise. Never a guess."""
    from fpl_grounded_assistant.query_engine import NEEDS_CLARIFICATION  # noqa: PLC0415

    if result.state != NEEDS_CLARIFICATION or (result.clarify or {}).get("kind") != "player":
        return None
    text = block.get("message") or reading["text"]
    return _card("clarification", LEVEL_UNSUPPORTED, spec, reading,
                 [_reading_block(reading), Block("SummaryLine", {"text": text}, text)],
                 reason=result.reason, chips=_player_chips(spec, result.clarify))


def _player(spec: QuerySpecV2, data: ComposeData, selected: Selected, lang: str) -> dict[str, Any]:
    from fpl_grounded_assistant.query_contract import build  # noqa: PLC0415
    from fpl_grounded_assistant.query_engine import COMPLETE  # noqa: PLC0415

    c = spec.computation
    hint = spec.presentation.template_hint
    players = spec.selection.subject.players
    if c.shape == "comparison" or spec.selection.compare_to is not None:
        return _player_refusal(spec, data, "player_comparison", lang)     # compare_to; other axes: composer_side
    if hint not in _PLAYER_TEMPLATES:
        return _player_refusal(spec, data, "template_not_built", lang)
    group = cat.METRICS[c.metric].group
    if group not in ("additive", "snapshot"):
        return _player_refusal(spec, data, "metric_grain", lang)
    lost = unsayable(spec, "player")
    if lost:
        return _cannot_apply(spec, lost, data, selected, lang)
    if group == "snapshot":
        if hint == "series":
            return _player_refusal(spec, data, "snapshot_no_series", lang,
                                   [chip("without_unapplied", _pinned(_as_today(spec), "value"), lang)])
        if not _snapshot_today(spec, data):
            return _player_refusal(spec, data, "snapshot_no_window", lang,
                                   [chip("without_unapplied", _as_today(spec), lang)])
        spec = _as_today(spec)
    if hint == "series" and len(players) != 1:
        return _player_refusal(spec, data, "series_several_players", lang)
    template = hint or ("value" if len(players) == 1 else "ranking")
    spec = _pinned(spec, template)

    v1, over = _named_v1(spec)
    result = named_player_result(spec, data)
    block = build(v1, result, data.bootstrap, lang)["query"]
    reading = _player_reading(spec, result, block, over, data, lang)
    clarify = player_clarification(spec, result, block, reading)
    if clarify is not None:
        return clarify
    if result.state != COMPLETE:
        text = block.get("message") or reading["text"]
        return _card(template, LEVEL_EMPTY, spec, reading,
                     [_reading_block(reading), Block("SummaryLine", {"text": text}, text)],
                     reason=result.reason or result.state,
                     chips=block.get("chips") or [_wider_chip(spec, lang)])

    words = WORDS[lang]["player"]
    by_id = {r.id: r for r in result.rows}
    absent = [result.players[w]["name"] for w in players
              if w in result.players and result.players[w]["id"] not in by_id]
    if absent and len(players) == 1:                 # never a 0 that was not played
        why = "no_minutes" if c.operator in ("per_90", "per_match") else "no_matches"
        text = words[why].format(name=absent[0])
        return _card(template, LEVEL_EMPTY, spec, reading,
                     [_reading_block(reading), Block("SummaryLine", {"text": text}, text)],
                     reason=why, chips=[_wider_chip(spec, lang)])

    metric = _metric_word(spec, block)
    notes = []
    rate = c.operator in ("per_90", "per_match")
    for r in result.rows:
        if rate and r.minutes is not None and r.minutes < result.min_minutes:
            notes.append(f"{r.name}: " + words["low_minutes"].format(minutes=r.minutes, floor=result.min_minutes))
    for name in absent:
        notes.append(words["no_minutes" if rate else "no_matches"].format(name=name))

    blocks = [_reading_block(reading)]
    if template == "value":
        r = result.rows[0]
        value = formatted(r.value, _decimals(c.metric, r.value))
        caption = (words["today"] if group == "snapshot"
                   else words["minutes"].format(minutes=r.minutes or 0, matches=r.matches))
        blocks.append(Block("HeroStat", {"label": f"{r.name} · {metric}", "value": value, "caption": caption},
                            f"{r.name} · {metric}: {value.display}"))
    elif template == "series":
        r = result.rows[0]
        points, states = [], []
        per_gw = list(r.per_gw)
        # His club's matches the selector holds as still to play (the open gameweek): drawn pending, never 0.
        team_id = next((i for i, code in _codes(data.bootstrap).items() if code == r.club), None)
        listed = {gw for gw, _, _ in per_gw}
        pending = sorted({m.gameweek for m in getattr(result.selected, "pending", ()) or ()
                          if m.team == team_id and m.gameweek not in listed})
        per_gw = sorted(per_gw + [(gw, None, "pending") for gw in pending],
                        key=lambda t: t[0])                                    # a postponed GW sits in its place
        for gw, v, status in per_gw:
            state = {"covered": COVERED, "pending": PENDING}.get(status, MISSING)
            states.append((gw, state))
            label = _gw_opponents(r.club, gw, data)
            shown = v is not None and state == COVERED
            points.append({"label": label, "gameweek": gameweeks_text((gw,), lang), "status": state,
                           "size": formatted(v if shown else 0, 2),
                           "text": formatted(v, _decimals(c.metric, v)).display if shown else "—"})
        total = formatted(r.value, _decimals(c.metric, r.value))
        blocks += [Block("StatGrid", {"columns": formatted(1), "stats": [{"label": f"{r.name} · {metric}",
                                                                          "value": total}]},
                         f"{r.name} · {metric} {total.display}"),
                   Block("MatchBars", {"label": f"{metric} · {words['per_gw']}", "points": points},
                         " · ".join(f"{p['gameweek']} {p['label']} {p['text']}" for p in points) or metric),
                   _gw_coverage(states, lang)]
    else:
        table = block["table"]
        blocks.append(Block("StatTable", {"columns": [col["header"] for col in table["columns"]],
                                          "rows": table["rows"]},
                            "\n".join(" | ".join(row) for row in table["rows"]) or reading["text"]))
    if notes:
        blocks.append(Block("FootNote", {"lines": notes}, " · ".join(notes)))
    return _card(template, LEVEL_TEMPLATE, spec, reading, blocks)

# ------------------------------------------------------------------------------------------------------ entry

def _cannot_apply(spec: QuerySpecV2, lost: tuple[str, ...], data: ComposeData, selected: Selected,
                  lang: str) -> dict[str, Any]:
    """Level 4: a stated field this card cannot apply, named. No number is shown over a spec that was not applied
    whole."""
    reading = _reading(spec, None if selected.not_executable else selected, data, lang)
    text = WORDS[lang]["cannot_apply"].format(what=", ".join(WORDS[lang]["fields"][name] for name in lost))
    if "subject.clubs" not in lost:
        chips = [chip("without_unapplied", _without(spec, lost), lang)]
    elif spec.selection.subject.clubs:             # several clubs: one chip each, named by the club
        chips = [{"label": club, "spec": _without(replace(spec, selection=replace(
            spec.selection, subject=replace(spec.selection.subject, clubs=(club,)))),
            tuple(n for n in lost if n != "subject.clubs"), ).to_dict()}
            for club in spec.selection.subject.clubs[:2]]
    else:                                          # no club: every club apart, over the season
        ranking = _without(replace(spec, selection=replace(spec.selection, match_set=MatchSet()),
                                   presentation=replace(spec.presentation, template_hint=None)),
                           tuple(n for n in lost if n != "subject.clubs"))
        chips = [{"label": WORDS[lang]["chip.ranking"], "spec": ranking.to_dict()}]
    return _card("refusal", LEVEL_UNSUPPORTED, spec, reading,
                 [_reading_block(reading), Block("SummaryLine", {"text": text}, text)],
                 reason="not_expressible", chips=chips)


def _without(spec: QuerySpecV2, lost: tuple[str, ...]) -> QuerySpecV2:
    """*spec* without the *lost* fields: the nearest question that can be answered, offered as a chip."""
    sel = spec.selection
    subject = sel.subject
    if "subject.players" in lost:
        subject = replace(subject, players=())
    if "subject.positions" in lost:
        subject = replace(subject, positions=())
    changes: dict[str, Any] = {"subject": subject}
    for name in ("side", "events", "versus", "compare_to"):
        if name in lost:
            changes[name] = None
    if "population" in lost:
        changes["population"] = ()
    computation = spec.computation
    if "computation.area" in lost:
        computation = replace(computation, area=None)
    return replace(spec, selection=replace(sel, **changes), computation=computation, defaults_applied=())


def _no_source(spec: QuerySpecV2, selected: Selected, data: ComposeData, lang: str) -> dict[str, Any]:
    """Level 4: the selector could not run this match set on these inputs. Its empty result is not «no matches»."""
    reading = _reading(spec, None, data, lang)
    blocked = selected.not_executable[0]
    text = WORDS[lang]["not_yet"].format(what=WORDS[lang].get(blocked, blocked))
    nearest = replace(spec, selection=replace(spec.selection, match_set=replace(
        spec.selection.match_set, players=())), defaults_applied=())
    return _card("refusal", LEVEL_UNSUPPORTED, spec, reading,
                 [_reading_block(reading), Block("SummaryLine", {"text": text}, text)],
                 reason=blocked, chips=[chip("without_unapplied", nearest, lang)])


def _with_minutes(spec: QuerySpecV2, data: ComposeData) -> ComposeData:
    """*data* with the engine's minutes for the gameweeks this match set can touch. A gameweek the batch could not
    load answers None, so its matches are unknown; a source that cannot be had at all leaves none."""
    from fpl_grounded_assistant.query_engine import selector_gameweeks  # noqa: PLC0415

    try:
        wanted = selector_gameweeks(spec.selection.match_set, data.bootstrap, data.calendar)
        return replace(data, minutes=data.load_minutes(wanted))
    except Exception:  # noqa: BLE001 -- no source: the card says it cannot apply the condition
        _LOG.exception("compose: no minutes source")
        return data


def _wants_map(spec: QuerySpecV2) -> bool:
    if spec.computation is not None:
        return False
    return spec.presentation.template_hint in (None, "map") or spec.selection.events is not None


def compose(spec: QuerySpecV2, data: ComposeData, lang: str = "es") -> dict[str, Any]:
    """One card for *spec*. Never raises for a valid spec and never returns a card without blocks."""
    try:
        blocked = not_executable(spec)
        if blocked:
            reading = _reading(spec, None, data, lang)
            text = WORDS[lang]["not_yet"].format(what=", ".join(blocked))
            nearest = replace(spec, selection=replace(spec.selection, match_set=replace(
                spec.selection.match_set, group=None)), defaults_applied=())
            return _card("refusal", LEVEL_UNSUPPORTED, spec, reading,
                         [_reading_block(reading), Block("SummaryLine", {"text": text}, text)],
                         reason=blocked[0], chips=[chip("without_group", nearest, lang)])
        selected = select_matches(spec.selection, Context(data.bootstrap, data.calendar, data.minutes))
        # C11b: a comparison along subjects, metrics or a shot split (no compare_to). Named players are C11a's.
        from fpl_grounded_assistant.composer_side import side_by_side  # noqa: PLC0415

        side = side_by_side(spec, data, selected, lang)
        if side is not None:
            return side
        # C12b: shots / xG / goals for or against a club, or with the shot filter, from the shot store.
        from fpl_grounded_assistant.composer_shots import shots_card  # noqa: PLC0415

        shots = shots_card(spec, data, selected, lang)
        if shots is not None:
            return shots
        lost = unsayable(spec, "map" if spec.computation is None
                         else "player" if _player_subject(spec) else "v1")
        if lost:
            return _cannot_apply(spec, lost, data, selected, lang)
        # A v1 ranking or comparison reads its minutes from its own gameweek batch; every other card stands on
        # ``selected``, so what the selector could not run is said and never drawn.
        # A card pinned as a series (its own echo, after a tap) is built as one even when v1 could now say it.
        hint = spec.presentation.template_hint
        if _player_subject(spec):
            return _player(spec, data, selected, lang)
        if spec.computation is not None and not _wants_map(spec) and hint != "series":
            card = _v1(spec, data, lang)
            if card is not None:
                return card
        if (selected.not_executable and data.minutes is None and data.load_minutes is not None
                and spec.selection.match_set.players):
            data = _with_minutes(spec, data)
            selected = select_matches(spec.selection, Context(data.bootstrap, data.calendar, data.minutes))
        if selected.not_executable:
            return _no_source(spec, selected, data, lang)
        if _wants_map(spec):
            return _map(spec, data, selected, lang)
        if spec.computation is not None:
            if (hint not in ("ranking", "comparison") and spec.computation.metric in SCORE_METRICS
                    and spec.selection.subject.kind == "team"):
                lost = unsayable(spec, "series")
                if lost:
                    return _cannot_apply(spec, lost, data, selected, lang)
                return _team_series(spec, data, selected, lang)
            reading = _reading(spec, selected, data, lang)
            text = WORDS[lang]["not_yet"].format(what=spec.computation.metric)
            return _card("refusal", LEVEL_UNSUPPORTED, spec, reading,
                         [_reading_block(reading), Block("SummaryLine", {"text": text}, text)],
                         reason="metric_over_v2_selection", chips=[_wider_chip(spec, lang)])
        return _map(spec, data, selected, lang)
    except QuerySpecError as exc:                           # a name that does not resolve: level 4, named
        try:
            reading = _reading(spec, None, data, lang)
        except Exception:  # noqa: BLE001 -- as level 5: the card still says which names did not resolve
            _LOG.exception("compose: reading line failed at level 4")
            reading = {"parts": [], "text": ""}
        text = WORDS[lang]["unresolved"].format(names=", ".join(_unresolved(spec, data)) or exc.path)
        return _card("refusal", LEVEL_UNSUPPORTED, spec, reading,
                     [_reading_block(reading), Block("SummaryLine", {"text": text}, text)],
                     reason=exc.code, chips=[chip("without_unresolved", _without_unresolved(spec, data), lang)])
    except Exception:  # noqa: BLE001 -- level 5: never an empty answer; the reading line when it can be said
        _LOG.exception("compose failed")
        try:
            reading = _reading(spec, None, data, lang)
        except Exception:  # noqa: BLE001
            reading = {"parts": [], "text": ""}
        text = " · ".join(t for t in (reading["text"], WORDS[lang]["error"]) if t)
        return {"v": COMPOSE_VERSION, "kind": "compose", "template": "error", "fallback_level": LEVEL_ERROR,
                "reason": "composer_error", "spec": spec.to_dict(), "reading": reading,
                "blocks": [Block("SummaryLine", {"text": text}, text).to_dict()], "coverage": {}, "chips": [],
                "extras_unused": list(spec.presentation.extras)}


def _unresolved(spec: QuerySpecV2, data: ComposeData) -> list[str]:
    """The club names of *spec* that do not resolve (subject clubs and opponents)."""
    ctx = Context(data.bootstrap, data.calendar, data.minutes)
    out = []
    for name in spec.selection.subject.clubs + spec.selection.match_set.opponent:
        try:
            ctx.club_id(name)
        except QuerySpecError:
            out.append(name)
    return out


def _without_unresolved(spec: QuerySpecV2, data: ComposeData) -> QuerySpecV2:
    """The nearest selection that runs: the same spec without the names that do not resolve."""
    bad = set(_unresolved(spec, data))
    subject = replace(spec.selection.subject, clubs=tuple(c for c in spec.selection.subject.clubs if c not in bad))
    ms = replace(spec.selection.match_set, opponent=tuple(o for o in spec.selection.match_set.opponent
                                                          if o not in bad))
    return replace(spec, selection=replace(spec.selection, subject=subject, match_set=ms), defaults_applied=())


def server_data(bootstrap: Mapping[str, Any], lang: str = "es") -> ComposeData:
    """The live inputs: FPL's fixture calendar and the owned shot store with its manifest. Any part that cannot be
    read is left out, and the card says so through coverage (never a zero)."""
    from fpl_grounded_assistant import zonal_weakness as zw  # noqa: PLC0415
    from fpl_grounded_assistant import zonal_weakness_tool as zonal  # noqa: PLC0415
    from fpl_grounded_assistant.dataset_grains import store_shot_source  # noqa: PLC0415
    from fpl_grounded_assistant.player_snapshot_zonal import get_fixture_states  # noqa: PLC0415

    fixtures, _ = get_fixture_states(dict(bootstrap))
    shots = stamp = roster = None
    try:
        rows = zw._load_shots(None)
        if rows is not None:
            ids = {zonal._team_to_store_name(t): int(t["id"]) for t in bootstrap.get("teams") or []}
            shots = store_shot_source(rows, zw._read_pointer(None), ids)
            roster = roster_of(rows)
            prov = zw._provenance_for(None, zonal._live_season(dict(bootstrap)), lang, zw.gw_events_of(dict(bootstrap)))
            stamp = str(prov.get("label") or "") or None
    except Exception:  # noqa: BLE001 -- no shot store: the map says its matches are missing
        _LOG.exception("compose: shot store unavailable")
    def load_minutes(gameweeks: tuple[int, ...]) -> MinutesSource:
        from fpl_grounded_assistant.gw_live_cache import default_cache  # noqa: PLC0415
        from fpl_grounded_assistant.query_tool import CACHE_KEY  # noqa: PLC0415

        cache = bootstrap.get(CACHE_KEY) or default_cache()          # the query engine's own cache: no new fetch
        return BatchMinutes(cache.load(gameweeks, bootstrap))

    return ComposeData(bootstrap, list(fixtures or []), shots=shots, stamp=stamp, roster=roster,
                       load_minutes=load_minutes)
