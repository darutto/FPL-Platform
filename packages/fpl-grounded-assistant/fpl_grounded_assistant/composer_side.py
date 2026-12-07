"""Side-by-side cards without ``compare_to`` (C11b): ``shape: comparison`` along one of three new axes.

    subjects   two or more clubs, the same matches      -> StatTable (one row per club) + PairedBars for two
    metrics    the metric plus computation.metrics      -> StatTable (one row per metric) + PairedBars when every
                                                           metric has the same unit (goals vs xG would not)
    split_by   one metric split by a shot category      -> StatTable (one row per category) + CoverageLine

Clubs and metrics run on the v1 engine, as a list per metric (the same numbers a ranking gives). A split reads
the shot rows of the selected matches (``shot_dataset``, the map's own path), so a split and a map of the same
selection count the same shots. Named players never reach this module: the player-subject path (C11a) answers
them first. Anything that cannot run is refused with a precise reason, never drawn as zero.
"""
from __future__ import annotations

from dataclasses import replace
from typing import Any

from fpl_grounded_assistant import query_catalogue as cat
from fpl_grounded_assistant.block_contract import Block, formatted
from fpl_grounded_assistant.dataset_grains import CONFIRMED_ZERO, COVERED, MISSING, PENDING, Dataset, shot_dataset
from fpl_grounded_assistant.match_selection import Selected
from fpl_grounded_assistant.query_spec import QuerySpecError
from fpl_grounded_assistant.query_spec_v2 import (BODY_PARTS, SHOT_OUTCOMES, QuerySpecV2, comparison_axis, to_v1)

#: Metrics a split can count from shot rows: what each one adds per shot.
SPLIT_METRICS = {"goals_scored": "goals", "team_goals": "goals", "expected_goals": "xg",
                 "team_expected_goals": "xg"}

WORDS = {
    "es": {"club": "Equipo", "metric": "Dato", "matches": "PJ", "category": "Tipo",
           "body_part": {"head": "Cabeza", "left_foot": "Pie izquierdo", "right_foot": "Pie derecho",
                         "other": "Otra"},
           "outcome": {"goal": "Gol", "on_target": "A puerta", "off_target": "Fuera", "blocked": "Bloqueado"},
           "split_label": "{metric} por {by}", "by": {"body_part": "parte del cuerpo", "outcome": "resultado del tiro"},
           "no_rows": "Sin datos de {clubs} en esa selección.",
           "one_subject": "comparar varios datos de más de un sujeto a la vez",
           "split_metric": "repartir {metric} por tipo de tiro",
           "split_operator": "repartir por tipo de tiro algo que no es un total"},
    "en": {"club": "Club", "metric": "Stat", "matches": "MP", "category": "Type",
           "body_part": {"head": "Head", "left_foot": "Left foot", "right_foot": "Right foot", "other": "Other"},
           "outcome": {"goal": "Goal", "on_target": "On target", "off_target": "Off target", "blocked": "Blocked"},
           "split_label": "{metric} by {by}", "by": {"body_part": "body part", "outcome": "shot outcome"},
           "no_rows": "No data for {clubs} in that selection.",
           "one_subject": "several stats for more than one subject at once",
           "split_metric": "splitting {metric} by shot type",
           "split_operator": "splitting something that is not a total by shot type"},
}


def _decimals(metric: str, operator: str) -> int:
    return 2 if cat.METRICS[metric].unit in ("xg", "gbp_m", "percent") or operator != "sum" else 0


def _name(metric: str, lang: str) -> str:
    return str(cat.METRICS[metric].name.get(lang) or metric)


def _run(spec: QuerySpecV2, data: Any) -> Any:
    """The engine's result for a v1-sayable list spec, on the card's batch or a freshly loaded one."""
    from fpl_grounded_assistant.query_engine import run_query  # noqa: PLC0415

    v1 = to_v1(spec)
    if data.batch is not None:
        return run_query(v1, data.bootstrap, data.batch)
    from fpl_grounded_assistant.query_tool import CACHE_KEY, default_cache, needed_gameweeks  # noqa: PLC0415

    bootstrap = dict(data.bootstrap)
    wanted = needed_gameweeks(v1, bootstrap)
    cache = bootstrap.get(CACHE_KEY) or (default_cache() if wanted else None)
    batch = cache.load(wanted, bootstrap) if wanted else None
    return run_query(v1, bootstrap, batch)


def _as_list(spec: QuerySpecV2, metric: str | None = None) -> QuerySpecV2:
    c = spec.computation
    return replace(spec, computation=replace(c, shape="list", metrics=(), split_by=None,
                                             top_n=cat.LIMITS["top_n_max"], metric=metric or c.metric))


def _refusal(spec: QuerySpecV2, data: Any, selected: Selected | None, what: str, reason: str,
             lang: str) -> dict[str, Any]:
    from fpl_grounded_assistant import composer as cp  # noqa: PLC0415

    reading = cp._reading(spec, selected, data, lang)
    text = cp.WORDS[lang]["not_yet"].format(what=what)
    return cp._card("refusal", cp.LEVEL_UNSUPPORTED, spec, reading,
                    [cp._reading_block(reading), Block("SummaryLine", {"text": text}, text)],
                    reason=reason, chips=[cp._wider_chip(spec, lang)])


def _empty(spec: QuerySpecV2, data: Any, reading: dict[str, Any], result: Any, lang: str,
           text: str | None = None, reason: str | None = None) -> dict[str, Any]:
    from fpl_grounded_assistant import composer as cp  # noqa: PLC0415

    text = text or reading["text"] or cp.WORDS[lang]["nothing"]
    return cp._card("comparison", cp.LEVEL_EMPTY, cp._pinned(spec, "comparison"), reading,
                    [cp._reading_block(reading), Block("SummaryLine", {"text": text}, text)],
                    reason=reason or getattr(result, "reason", None) or "empty",
                    chips=[cp._wider_chip(spec, lang)])


def _bars(label: str, pairs: list[tuple[str, float, int]]) -> Block:
    props = {"label": label, "pairs": [{"label": name, "value": formatted(value, dec)} for name, value, dec in pairs]}
    return Block("PairedBars", props, " · ".join(f"{n} {formatted(v, d).display}" for n, v, d in pairs))


def _table(columns: list[str], rows: list[list[str]]) -> Block:
    return Block("StatTable", {"columns": columns, "rows": rows}, "\n".join(" | ".join(r) for r in rows))


# ------------------------------------------------------------------------------------------------------ axes

def _subjects(spec: QuerySpecV2, data: Any, lang: str) -> dict[str, Any]:
    from fpl_grounded_assistant import composer as cp  # noqa: PLC0415

    w, c = WORDS[lang], spec.computation
    result = _run(_as_list(spec), data)
    reading = cp._reading(spec, None, data, lang)
    by_code = {row.club: row for row in result.rows}
    picked = [(written, by_code.get(result.clubs.get(written, ""))) for written in spec.selection.subject.clubs]
    if result.state != "complete":
        return _empty(spec, data, reading, result, lang)
    absent = [written for written, row in picked if row is None]
    if absent:                                   # named, never a bare "empty"
        return _empty(spec, data, reading, result, lang, w["no_rows"].format(clubs=", ".join(absent)),
                      "comparison_club_no_rows")
    dec = _decimals(c.metric, c.operator)
    rows = [[row.name, formatted(row.value, dec).display, str(row.matches)] for _, row in picked]
    blocks = [cp._reading_block(reading), _table([w["club"], _name(c.metric, lang), w["matches"]], rows)]
    if len(picked) == 2:
        blocks.append(_bars(_name(c.metric, lang), [(row.name, row.value, dec) for _, row in picked]))
    return cp._card("comparison", cp.LEVEL_TEMPLATE, cp._pinned(spec, "comparison"), reading, blocks)


def _metrics(spec: QuerySpecV2, data: Any, lang: str) -> dict[str, Any]:
    from fpl_grounded_assistant import composer as cp  # noqa: PLC0415

    w, c, sub = WORDS[lang], spec.computation, spec.selection.subject
    if sub.kind != "team" or len(sub.clubs) != 1:                 # one subject; named players are C11a's
        return _refusal(spec, data, None, w["one_subject"], "comparison_metrics_one_subject", lang)
    reading = cp._reading(spec, None, data, lang)
    values: list[tuple[str, float, int]] = []
    for metric in (c.metric, *c.metrics):
        result = _run(_as_list(spec, metric), data)
        if result.state != "complete" or len(result.rows) != 1:
            return _empty(spec, data, reading, result, lang)
        values.append((metric, result.rows[0].value, _decimals(metric, c.operator)))
    rows = [[_name(m, lang), formatted(v, d).display] for m, v, d in values]
    blocks = [cp._reading_block(reading), _table([w["metric"], sub.clubs[0]], rows)]
    if len({cat.METRICS[m].unit for m, _, _ in values}) == 1:     # bars only on one scale
        blocks.append(_bars(sub.clubs[0], [(_name(m, lang), v, d) for m, v, d in values]))
    return cp._card("comparison", cp.LEVEL_TEMPLATE, cp._pinned(spec, "comparison"), reading, blocks)


def _split(spec: QuerySpecV2, data: Any, selected: Selected, lang: str) -> dict[str, Any]:
    from fpl_grounded_assistant import composer as cp  # noqa: PLC0415

    w, c = WORDS[lang], spec.computation
    adds = SPLIT_METRICS.get(c.metric)
    if adds is None:
        return _refusal(spec, data, selected, w["split_metric"].format(metric=_name(c.metric, lang)),
                        "split_metric_not_shot", lang)
    if c.operator != "sum":
        return _refusal(spec, data, selected, w["split_operator"], "split_operator", lang)
    if selected.not_executable:
        return cp._no_source(spec, selected, data, lang)
    reading = cp._reading(spec, selected, data, lang)
    if data.shots is None:
        dataset = Dataset("shot", (), {**{m.fixture_id: MISSING for m in selected.matches},
                                       **{m.fixture_id: PENDING for m in selected.pending}})
    else:
        dataset = shot_dataset(selected, data.shots, spec.selection.side, spec.selection.events)
    coverage, coverage_block = cp._coverage(dataset, selected, lang)
    if not (set(dataset.in_state(COVERED)) | set(dataset.in_state(CONFIRMED_ZERO))):
        return cp._card("comparison", cp.LEVEL_EMPTY, cp._pinned(spec, "comparison"), reading,
                        [cp._reading_block(reading), coverage_block], coverage,
                        reason="not_covered" if selected.matches or selected.unknown else "no_matches",
                        chips=[cp._wider_chip(spec, lang)])
    categories = BODY_PARTS if c.split_by == "body_part" else SHOT_OUTCOMES
    dec = 2 if adds == "xg" else 0
    totals = {k: 0.0 for k in categories}
    for r in dataset.rows:
        key = getattr(r, c.split_by)
        if key in totals:
            totals[key] += r.xg if adds == "xg" else (1.0 if r.outcome == "goal" else 0.0)
    labels = w[c.split_by]
    rows = [[labels[k], formatted(round(totals[k], 2), dec).display] for k in categories]
    title = w["split_label"].format(metric=_name(c.metric, lang), by=w["by"][c.split_by])
    blocks = [cp._reading_block(reading), _table([w["category"], _name(c.metric, lang)], rows),
              _bars(title, [(labels[k], round(totals[k], 2), dec) for k in categories]), coverage_block]
    return cp._card("comparison", cp.LEVEL_TEMPLATE, cp._pinned(spec, "comparison"), reading, blocks, coverage)


def side_by_side(spec: QuerySpecV2, data: Any, selected: Selected, lang: str) -> dict[str, Any] | None:
    """The card for a comparison along a new axis; None for any other spec (compose goes on as before)."""
    axis = comparison_axis(spec)
    if axis in (None, "compare_to") or spec.selection.subject.players:
        return None
    if axis == "split_by":
        return _split(spec, data, selected, lang)
    try:
        return _subjects(spec, data, lang) if axis == "subjects" else _metrics(spec, data, lang)
    except QuerySpecError as exc:                 # a match set or field v1 cannot say: named, never guessed
        from fpl_grounded_assistant import composer as cp  # noqa: PLC0415

        field_name = exc.path.removeprefix("v1.")
        what = cp.WORDS[lang]["fields"].get(field_name, field_name)
        return _refusal(spec, data, selected, what, f"comparison_{exc.code}", lang)
