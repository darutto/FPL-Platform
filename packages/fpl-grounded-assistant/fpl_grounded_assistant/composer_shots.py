"""Computed cards over the owned shot store (C12b): shots, xG and goals for or against a club, with the shot filter.

    shots_card(spec, data, selected, lang) -> a compose card, or None when the spec is not a shot computation

A spec is one when its computation states ``selection.side`` or ``selection.events``, or names a shot-only metric
(``cat.COMPOSER_METRICS``: ``team_shots``). Without side or events, ``team_goals`` / ``team_expected_goals`` keep
the v1 path and FPL's numbers; with them the numbers are the shot store's, and the card's stamp says so.

Source: ``ComposeData.shots`` (the store, through ``dataset_grains.shot_dataset``) over the selector's matches: the
same data and the same per-match coverage as the shot map, no other fetch. Per match: covered, confirmed zero,
missing (the store lacks it: drawn «—», never 0, never counted) or pending (never played, never counted).
``per_match`` divides by the covered and confirmed-zero matches only.

What cannot run keeps its own reason (never ``not_expressible``): ``shot_filter_player_grain``,
``shot_metric_unsupported``, ``operator_on_shots``, ``side_conflict``, ``area_conflict``, ``shots_<field>``
(subject_players, subject_positions, population, compare_to). ``versus`` is refused before, as ``versus``.
"""
from __future__ import annotations

from dataclasses import replace
from typing import Any

from fpl_grounded_assistant import query_catalogue as cat
from fpl_grounded_assistant.block_contract import Block, formatted
from fpl_grounded_assistant.dataset_grains import (CONFIRMED_ZERO, COVERED, MISSING, PENDING, ShotRow,
                                                   shot_dataset)
from fpl_grounded_assistant.match_selection import Selected
from fpl_grounded_assistant.query_reading import gameweeks_text
from fpl_grounded_assistant.query_spec_v2 import QuerySpecV2

#: metric -> (what a shot row adds, the side it means when none is stated)
SHOT_METRICS: dict[str, tuple[str, str]] = {
    "team_shots": ("shots", "for"),
    "team_goals": ("goals", "for"), "team_goals_conceded": ("goals", "against"),
    "team_expected_goals": ("xg", "for"), "team_expected_goals_conceded": ("xg", "against"),
}
OPERATORS = ("sum", "per_match")

WORDS = {
    "es": {"shots": "Tiros", "goals": "Goles", "xg": "xG", "against": "en contra", "per_match": "por partido",
           "club": "Equipo", "matches": "Partidos", "per_gw": "por partido", "stamp": "Datos de tiros: {label}",
           "stamp_bare": "Datos de tiros", "no_data": "Sin datos de tiros: {clubs}",
           "reasons": {"shot_filter_player_grain": "tiros a favor o en contra, o el filtro de tiros, para jugadores",
                       "shot_metric_unsupported": "esa métrica con tiros a favor o en contra o con el filtro de tiros",
                       "operator_on_shots": "esa operación sobre tiros (solo total o por partido)",
                       "side_conflict": "una métrica en contra pedida a favor",
                       "area_conflict": "la zona dos veces (en la métrica y en el filtro de tiros)",
                       "shots_subject_players": "un jugador como sujeto de un conteo de tiros",
                       "shots_subject_positions": "la posición en un conteo de tiros de equipo",
                       "shots_population": "el filtro de filas en un conteo de tiros",
                       "shots_compare_to": "dos tramos de partidos en un conteo de tiros"}},
    "en": {"shots": "Shots", "goals": "Goals", "xg": "xG", "against": "against", "per_match": "per match",
           "club": "Team", "matches": "Matches", "per_gw": "per match", "stamp": "Shot data: {label}",
           "stamp_bare": "Shot data", "no_data": "No shot data: {clubs}",
           "reasons": {"shot_filter_player_grain": "shots for or against, or the shot filter, for players",
                       "shot_metric_unsupported": "that metric with shots for or against or with the shot filter",
                       "operator_on_shots": "that operation on shots (total or per match only)",
                       "side_conflict": "an against metric asked for",
                       "area_conflict": "the area twice (in the metric and in the shot filter)",
                       "shots_subject_players": "a player as the subject of a shot count",
                       "shots_subject_positions": "the position in a team shot count",
                       "shots_population": "the row filter in a shot count",
                       "shots_compare_to": "two sets of matches in a shot count"}},
}


def is_shot_computation(spec: QuerySpecV2) -> bool:
    c, sel = spec.computation, spec.selection
    if c is None:
        return False
    return sel.side is not None or sel.events is not None or c.metric in cat.COMPOSER_METRICS


def _refusal_reason(spec: QuerySpecV2) -> str | None:
    c, sel = spec.computation, spec.selection
    if sel.subject.kind != "team":
        return "shot_filter_player_grain"
    if c.area is not None and sel.events is not None and sel.events.zone is not None:
        return "area_conflict"                     # checked first: it names the clash, whatever the metric
    if c.metric not in SHOT_METRICS:
        return "shot_metric_unsupported"
    if c.operator not in OPERATORS or c.metric_minus is not None or c.metric_plus is not None:
        return "operator_on_shots"
    meaning = SHOT_METRICS[c.metric][1]
    if meaning == "against" and sel.side == "for":
        return "side_conflict"
    if c.area is not None:
        return "shot_metric_unsupported"
    for field, stated in (("subject_players", bool(sel.subject.players)),
                          ("subject_positions", bool(sel.subject.positions)),
                          ("population", bool(sel.population)), ("compare_to", sel.compare_to is not None)):
        # (versus never reaches here: not_executable refuses it first, with its own reason "versus")
        if stated:
            return f"shots_{field}"
    return None


def _add(kind: str, rows: list[ShotRow]) -> float:
    if kind == "shots":
        return float(len(rows))
    if kind == "goals":
        return float(sum(1 for r in rows if r.outcome == "goal"))
    return round(sum(r.xg for r in rows), 2)


def _decimals(kind: str, operator: str) -> int:
    return 2 if kind == "xg" or operator == "per_match" else 0


def shots_card(spec: QuerySpecV2, data: Any, selected: Selected, lang: str) -> dict[str, Any] | None:
    """The card, or None when *spec* is not a shot computation (the caller goes on as before)."""
    from fpl_grounded_assistant import composer as cm  # noqa: PLC0415 -- the composer's helpers; no cycle at import

    if not is_shot_computation(spec):
        return None
    w = WORDS[lang]
    reason = _refusal_reason(spec)
    if reason is not None:
        reading = cm._reading(spec, None, data, lang)
        text = cm.WORDS[lang]["cannot_apply"].format(what=w["reasons"][reason])
        return cm._card("refusal", cm.LEVEL_UNSUPPORTED, spec, reading,
                        [cm._reading_block(reading), Block("SummaryLine", {"text": text}, text)],
                        reason=reason, chips=[cm._wider_chip(spec, lang)])
    if selected.not_executable:
        return cm._no_source(spec, selected, data, lang)

    c = spec.computation
    kind, meaning = SHOT_METRICS[c.metric]
    side = spec.selection.side or meaning
    clubs = cm._club_ids(spec, data)
    template = "series" if len(clubs) == 1 else "ranking"
    spec = cm._pinned(spec, template)
    reading = cm._reading(spec, selected, data, lang)
    events = spec.selection.events
    label = w[kind] + (f" {w['against']}" if side == "against" else "")
    if c.operator == "per_match":
        label += f" {w['per_match']}"
    subset = cm._subset_phrase(spec, lang)
    if subset:
        label = f"{label} {subset}"

    if data.shots is None:                                       # no store: every match missing, said
        dataset_of = None
    else:
        def dataset_of(sub: Selected):
            return shot_dataset(sub, data.shots, side, events)
    codes = cm._codes(data.bootstrap)

    def per_club(team: int) -> tuple[Selected, dict[int, str], list[ShotRow]]:
        sub = Selected(tuple(m for m in selected.matches if m.team == team),
                       tuple(m for m in selected.pending if m.team == team), (), selected.gameweeks,
                       selected.last_gameweeks, tuple(m for m in selected.unknown if m.team == team))
        if dataset_of is None:
            coverage = {**{m.fixture_id: MISSING for m in sub.matches + sub.unknown},
                        **{m.fixture_id: PENDING for m in sub.pending}}
            return sub, coverage, []
        ds = dataset_of(sub)
        coverage = {**{m.fixture_id: MISSING for m in sub.unknown}, **ds.coverage}
        return sub, coverage, list(ds.rows)

    def value(coverage: dict[int, str], rows: list[ShotRow]) -> tuple[float | None, int]:
        counted = [f for f, s in coverage.items() if s in (COVERED, CONFIRMED_ZERO)]
        if not counted:
            return None, 0
        total = _add(kind, [r for r in rows if r.fixture_id in counted])
        return (round(total / len(counted), 2) if c.operator == "per_match" else total), len(counted)

    blocks = [cm._reading_block(reading)]
    if template == "series":
        team = next(iter(clubs))
        sub, coverage, rows = per_club(team)
        total, n = value(coverage, rows)
        points = []
        for m in sorted(sub.matches + sub.pending + sub.unknown, key=lambda m: (m.kickoff, m.fixture_id)):
            state = coverage.get(m.fixture_id, MISSING)
            counted = state in (COVERED, CONFIRMED_ZERO)
            v = _add(kind, [r for r in rows if r.fixture_id == m.fixture_id]) if counted else 0.0
            points.append({"label": codes.get(m.opponent, ""), "gameweek": gameweeks_text((m.gameweek,), lang),
                           "status": state, "size": formatted(v, 2),
                           "text": formatted(v, _decimals(kind, "sum")).display if counted else "—"})
        if total is None:
            text = w["no_data"].format(clubs=codes.get(team, ""))
            blocks.append(Block("SummaryLine", {"text": text}, text))
            level, why = cm.LEVEL_EMPTY, ("not_covered" if sub.matches or sub.unknown else "no_matches")
        else:
            shown = formatted(total, _decimals(kind, c.operator))
            blocks.append(Block("StatGrid", {"columns": formatted(1), "stats": [{"label": label, "value": shown}]},
                                f"{label} {shown.display}"))
            level, why = cm.LEVEL_TEMPLATE, None
        blocks.append(Block("MatchBars", {"label": f"{w[kind]} · {w['per_gw']}", "points": points},
                            " · ".join(f"{p['gameweek']} {p['label']} {p['text']}" for p in points) or label))
        _, coverage_block = cm._coverage(cm.Dataset("shot", (), coverage), sub, lang)
        blocks.append(coverage_block)
    else:
        teams = sorted({m.team for m in selected.matches + selected.pending + selected.unknown})
        ranked, empty, every = [], [], {}
        for team in teams:
            sub, coverage, rows = per_club(team)
            every.update(coverage)
            v, n = value(coverage, rows)
            (ranked.append((v, n, team)) if v is not None else empty.append(codes.get(team, "")))
        ranked.sort(key=lambda t: (-t[0] if c.order == "desc" else t[0], codes.get(t[2], "")))
        ranked = ranked[:c.top_n]
        rows_out = [[codes.get(team, ""), formatted(v, _decimals(kind, c.operator)).display, str(n)]
                    for v, n, team in ranked]
        level, why = (cm.LEVEL_TEMPLATE, None) if rows_out else (cm.LEVEL_EMPTY, "not_covered")
        blocks.append(Block("StatTable", {"columns": [w["club"], label, w["matches"]], "rows": rows_out},
                            "\n".join(" | ".join(r) for r in rows_out) or label))
        if empty:
            text = w["no_data"].format(clubs=", ".join(e for e in empty if e))
            blocks.append(Block("FootNote", {"lines": [text]}, text))
        _, coverage_block = cm._coverage(cm.Dataset("shot", (), every), selected, lang)
        blocks.append(coverage_block)
    stamp = w["stamp"].format(label=data.stamp) if data.stamp else w["stamp_bare"]
    blocks.append(Block("ProvenanceStamp", {"provenance": {"label": data.stamp or w["stamp_bare"],
                                                           "source": "shot_store"}}, stamp))
    chips = [cm._wider_chip(spec, lang)] if level == cm.LEVEL_EMPTY else None
    return cm._card(template, level, spec, reading, blocks, reason=why, chips=chips)
