"""
generic_card.py
===============
Additive, renderable ``generic_card`` structured payload (Track A).

Some supported intents answer today only as plain text.  This module composes
a **deterministic, renderable card payload** (``GenericCardMeta``) for a
curated subset of those intents so a UI can render a consistent card instead of
parsing free text.

Grounding invariant (non-negotiable)
------------------------------------
Every ``GenericCardMeta`` here is composed **only** from already-built
deterministic metadata (the frozen ``*Meta`` dataclasses produced by
``final_response._extract_structured_meta``) or the raw deterministic tool
output for intents that have no metadata dataclass (``current_gameweek``).
No value ever comes from LLM-generated text.  The ``llm_review`` parity gate is
never touched by this module.

Spanish-first
-------------
All titles / labels are Spanish micro-labels.  No buy/sell imperatives appear
anywhere; FDR is surfaced as neutral difficulty text (colours are UI-side).

Schema (as implemented — the UI builds against this)
----------------------------------------------------
``GenericCardMeta``
    accent   : str   — one of turquoise|cyan|coral|gold|purple|gray
    title    : str   — uppercase micro-label
    subtitle : str | None
    hero     : HeroStat | None
    pills    : tuple[Pill, ...]
    columns  : tuple[Column, ...]
    rows     : tuple[tuple[str, ...], ...]   — each row len == len(columns)
    footer   : str | None

``HeroStat``  {value: str, label: str, tone: str | None}
``Pill``      {label: str, tone: good|warn|bad|neutral}
``Column``    {header: str, align: left|right, kind: text|mono|badge}
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from .catalogue import t
from .locale_types import DEFAULT_LOCALE, Locale

if TYPE_CHECKING:  # pragma: no cover — type hints only; avoids a runtime import cycle
    from .final_response import (
        PlayerFormMeta,
        PriceChangesMeta,
        TeamFixtureCalendarMeta,
        TeamScheduleMeta,
        PositionFixtureRunMeta,
        InjuryListMeta,
    )

# ---------------------------------------------------------------------------
# Accent / tone / kind vocabularies (documented constants; not enforced at
# runtime so composition never raises — the UI treats unknown values as gray).
# ---------------------------------------------------------------------------

ACCENTS: tuple[str, ...] = ("turquoise", "cyan", "coral", "gold", "purple", "gray")
PILL_TONES: tuple[str, ...] = ("good", "warn", "bad", "neutral")
COLUMN_ALIGNS: tuple[str, ...] = ("left", "right")
COLUMN_KINDS: tuple[str, ...] = ("text", "mono", "badge")


# ---------------------------------------------------------------------------
# Frozen payload dataclasses
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class HeroStat:
    """A single prominent stat rendered at the top of a card."""
    value: str
    label: str
    tone:  "str | None" = field(default=None)


@dataclass(frozen=True)
class Pill:
    """A small labelled chip.  ``tone`` is one of good|warn|bad|neutral."""
    label: str
    tone:  str = field(default="neutral")


@dataclass(frozen=True)
class Column:
    """A table column header.

    ``align`` is one of left|right.  ``kind`` is one of text|mono|badge and
    tells the UI how to render the cells in this column.
    """
    header: str
    align:  str = field(default="left")
    kind:   str = field(default="text")


@dataclass(frozen=True)
class GenericCardMeta:
    """A deterministic, renderable card payload.

    Composed only from already-built deterministic metadata — never from LLM
    text.  ``rows`` is a tuple of tuples of cell strings; every row has exactly
    ``len(columns)`` cells.
    """
    accent:   str
    title:    str
    subtitle: "str | None"
    hero:     "HeroStat | None"
    pills:    tuple[Pill, ...]
    columns:  tuple[Column, ...]
    rows:     tuple[tuple[str, ...], ...]
    footer:   "str | None" = field(default=None)
    #: R6 two-player comparison: the structured payload the UI draws as its own card (bars per 90 and the per-match
    #: series). ``None`` everywhere else; when set, ``columns``/``rows`` still hold a plain per-90 table for any client
    #: that draws only the table. Built deterministically from tool output (atomic_tool_cards), never from LLM text.
    involvement_compare: "dict[str, Any] | None" = field(default=None, compare=False, hash=False)
    #: Position changes: the mini-pitch (old -> new starting role, or FPL listing -> played role) and its per-90 table.
    #: ``None`` everywhere else. Built deterministically from tool output (atomic_tool_cards), never from LLM text.
    position_pitch: "dict[str, Any] | None" = field(default=None, compare=False, hash=False)
    #: One figure per match, oldest first: {label, points: [{label, value_text, size}]}. Null on every other card.
    match_bars: "dict[str, Any] | None" = field(default=None, compare=False, hash=False)
    #: Optional badge text -> tone (good|warn|bad|neutral): a badge cell whose text is a key is drawn in that tone
    #: instead of the tone the UI infers from status words. ``None`` on every card
    #: that does not need it.
    badge_tones: "dict[str, str] | None" = field(default=None, compare=False, hash=False)


# ---------------------------------------------------------------------------
# Shared helpers
# ---------------------------------------------------------------------------

#: Spanish, neutral FDR difficulty labels keyed by rounded FDR band (1..5).
#: Descriptive only — no colour, no imperative.  Colours are applied UI-side.
_FDR_LABELS_ES: dict[int, str] = {
    1: "Muy favorable",
    2: "Favorable",
    3: "Media",
    4: "Exigente",
    5: "Muy exigente",
}


def _fdr_label_es(value: "float | int | None", locale: Locale = DEFAULT_LOCALE) -> str:
    """Map an FDR value (int rating or float average) to a text label (es by default)."""
    if value is None:
        return "-"
    try:
        band = int(round(float(value)))
    except (TypeError, ValueError):
        return "-"
    band = max(1, min(5, band))
    return t(f"gcard.fdr.{band}", locale)


def _venue_label_es(is_home: bool, locale: Locale = DEFAULT_LOCALE) -> str:
    """Home/away label (es by default)."""
    return t("gcard.venue.home" if is_home else "gcard.venue.away", locale)


# ---------------------------------------------------------------------------
# Per-intent composers.  Each is pure and takes an already-built metadata
# dataclass (duck-typed) and returns a GenericCardMeta.
# ---------------------------------------------------------------------------

def compose_player_form(meta: "PlayerFormMeta", locale: Locale = DEFAULT_LOCALE) -> GenericCardMeta:
    """Compose a FORMA RECIENTE card.

    hero = total points over the window; one mono per-gameweek row.
    """
    history = tuple(meta.history)
    total_points = sum(int(e.total_points) for e in history)
    total_goals  = sum(int(e.goals_scored) for e in history)
    total_assists = sum(int(e.assists) for e in history)

    subtitle = " · ".join(
        p for p in (meta.web_name, meta.team_short, meta.position) if p
    ) or None

    hero = HeroStat(
        value=str(total_points),
        label=t("gcard.form.hero", locale, n=meta.n_games),
        tone="good" if total_points > 0 else "neutral",
    )

    pills = (
        Pill(label=f"{total_goals} G", tone="good" if total_goals else "neutral"),
        Pill(label=f"{total_assists} A", tone="good" if total_assists else "neutral"),
    )

    columns = (
        Column(header=t("gcard.form.col_gw", locale), align="left",  kind="text"),
        Column(header="MIN", align="right", kind="mono"),
        Column(header="G",   align="right", kind="mono"),
        Column(header="A",   align="right", kind="mono"),
        Column(header="BON", align="right", kind="mono"),
        Column(header="PTS", align="right", kind="mono"),
    )

    rows = tuple(
        (
            f"GW{int(e.gameweek)}",
            str(int(e.minutes)),
            str(int(e.goals_scored)),
            str(int(e.assists)),
            str(int(e.bonus)),
            str(int(e.total_points)),
        )
        for e in history
    )

    # The same figures as the PTS column, in the order they were played (the table is newest first).
    match_bars = {
        "label": t("gcard.form.bars", locale),
        "points": [{"label": f"GW{int(e.gameweek)}", "value_text": str(int(e.total_points)),
                    "size": int(e.total_points)} for e in reversed(history)],
    } if history else None

    return GenericCardMeta(
        match_bars=match_bars,
        accent="turquoise",
        title=t("gcard.form.title", locale),
        subtitle=subtitle,
        hero=hero,
        pills=pills,
        columns=columns,
        rows=rows,
        footer=None,
    )


def compose_price_changes(meta: "PriceChangesMeta", locale: Locale = DEFAULT_LOCALE) -> GenericCardMeta:
    """Compose a CAMBIOS DE PRECIO card.

    Risers first then fallers; the CAMBIO column carries a signed delta, and
    riser/faller counts appear as good/bad tone pills.
    """
    risers  = tuple(meta.risers)
    fallers = tuple(meta.fallers)

    pills = (
        Pill(label=t("gcard.price.rising", locale, n=len(risers)),   tone="good"),
        Pill(label=t("gcard.price.falling", locale, n=len(fallers)), tone="bad"),
    )

    columns = (
        Column(header=t("gcard.col.player", locale), align="left",  kind="text"),
        Column(header=t("gcard.col.team", locale),   align="left",  kind="text"),
        Column(header=t("gcard.col.price", locale),  align="right", kind="mono"),
        Column(header=t("gcard.col.change", locale), align="right", kind="badge"),
    )

    def _row(e: Any) -> tuple[str, ...]:
        delta_tenths = int(e.cost_change_event)
        sign = "+" if delta_tenths > 0 else ("-" if delta_tenths < 0 else "")
        change = f"{sign}£{abs(delta_tenths) / 10:.1f}"
        return (
            e.web_name,
            e.team_short,
            f"£{float(e.now_cost_m):.1f}",
            change,
        )

    rows = tuple(_row(e) for e in (risers + fallers))

    return GenericCardMeta(
        accent="gold",
        title=t("gcard.price.title", locale),
        subtitle=None,
        hero=None,
        pills=pills,
        columns=columns,
        rows=rows,
        footer=None,
    )


#: The two modes the ranked fixture-calendar intents know (labels: ``gcard.cal.mode.*``).
_CALENDAR_MODES: tuple[str, ...] = ("easiest", "hardest")


def _calendar_mode_label(mode: Any, locale: Locale = DEFAULT_LOCALE) -> "str | None":
    return t(f"gcard.cal.mode.{mode}", locale) if mode in _CALENDAR_MODES else None


def _ranked_calendar_rows(
    teams: tuple[Any, ...], locale: Locale = DEFAULT_LOCALE,
) -> tuple[tuple[str, ...], ...]:
    """Shared row builder for the ranked team-list calendar cards."""
    return tuple(
        (
            str(int(tm.rank)),
            tm.team_short,
            str(int(tm.fixture_count)),
            f"{float(tm.avg_fdr):.1f}",
            _fdr_label_es(tm.avg_fdr, locale),
        )
        for tm in teams
    )


def _ranked_calendar_columns(locale: Locale = DEFAULT_LOCALE) -> tuple[Column, ...]:
    return (
        Column(header="#",                                      align="left",  kind="text"),
        Column(header=t("gcard.col.team", locale),              align="left",  kind="text"),
        Column(header=t("gcard.cal.col_fixtures", locale),      align="right", kind="mono"),
        Column(header=t("gcard.cal.col_avg_fdr", locale),       align="right", kind="mono"),
        Column(header=t("gcard.cal.col_difficulty", locale),    align="left",  kind="badge"),
    )


def compose_team_fixture_calendar(
    meta: "TeamFixtureCalendarMeta", locale: Locale = DEFAULT_LOCALE,
) -> GenericCardMeta:
    """Compose a CALENDARIO card ranking teams by fixture difficulty."""
    subtitle = _calendar_mode_label(meta.mode, locale)
    pills = (Pill(label=t("gcard.cal.horizon", locale, n=int(meta.horizon)), tone="neutral"),)
    return GenericCardMeta(
        accent="cyan",
        title=t("gcard.cal.title", locale),
        subtitle=subtitle,
        hero=None,
        pills=pills,
        columns=_ranked_calendar_columns(locale),
        rows=_ranked_calendar_rows(tuple(meta.teams), locale),
        footer=None,
    )


def compose_position_fixture_run(
    meta: "PositionFixtureRunMeta", locale: Locale = DEFAULT_LOCALE,
) -> GenericCardMeta:
    """Compose a CALENDARIO POR POSICIÓN card (position-filtered team ranking)."""
    mode_es = _calendar_mode_label(meta.mode, locale) or ""
    label   = meta.position_label or meta.position
    subtitle = " · ".join(p for p in (label, mode_es) if p) or None
    pills = (Pill(label=t("gcard.cal.horizon", locale, n=int(meta.horizon)), tone="neutral"),)
    return GenericCardMeta(
        accent="purple",
        title=t("gcard.cal.title_position", locale),
        subtitle=subtitle,
        hero=None,
        pills=pills,
        columns=_ranked_calendar_columns(locale),
        rows=_ranked_calendar_rows(tuple(meta.teams), locale),
        footer=None,
    )


def compose_team_schedule(meta: "TeamScheduleMeta", locale: Locale = DEFAULT_LOCALE) -> GenericCardMeta:
    """Compose a single-team CALENDARIO card.

    hero = average FDR over the horizon; one fixture row per gameweek with the
    FDR surfaced as a neutral difficulty text label.
    """
    subtitle = meta.team_name or meta.team_short or None

    hero = HeroStat(
        value=f"{float(meta.avg_fdr):.1f}",
        label=t("gcard.cal.col_avg_fdr", locale),
        tone=None,
    )

    pills_list: list[Pill] = [
        Pill(label=t("gcard.sched.fixtures", locale, n=int(meta.fixture_count)), tone="neutral"),
    ]
    if getattr(meta, "has_dgw", False):
        pills_list.append(Pill(label=t("gcard.sched.dgw", locale), tone="good"))
    if getattr(meta, "has_bgw", False):
        pills_list.append(Pill(label=t("gcard.sched.bgw", locale), tone="warn"))

    columns = (
        Column(header=t("gcard.sched.col_gw", locale),    align="left", kind="text"),
        Column(header=t("gcard.sched.col_opp", locale),   align="left", kind="text"),
        Column(header=t("gcard.sched.col_venue", locale), align="left", kind="badge"),
        Column(header="FDR",                              align="left", kind="badge"),
    )

    rows = tuple(
        (
            f"GW{int(fx.gameweek)}",
            fx.opponent_short,
            _venue_label_es(bool(fx.is_home), locale),
            _fdr_label_es(fx.difficulty, locale),
        )
        for fx in meta.fixtures
    )

    return GenericCardMeta(
        accent="cyan",
        title="CALENDARIO",
        subtitle=subtitle,
        hero=hero,
        pills=tuple(pills_list),
        columns=columns,
        rows=rows,
        footer=None,
    )


def compose_current_gameweek(gameweek: int, locale: Locale = DEFAULT_LOCALE) -> GenericCardMeta:
    """Compose a JORNADA ACTUAL card.

    hero = the gameweek number.  This intent has no metadata dataclass and its
    deterministic tool output (``{status, gameweek}``) carries no deadline, so
    the deadline footer is intentionally omitted rather than sourced from LLM
    text (see module grounding invariant).
    """
    return GenericCardMeta(
        accent="coral",
        title=t("gcard.gw.title", locale),
        subtitle=None,
        hero=HeroStat(value=f"GW{int(gameweek)}", label=t("gcard.gw.hero", locale), tone=None),
        pills=(),
        columns=(),
        rows=(),
        footer=None,
    )


#: Column headers for the LESIONES card.  The UI adapter maps these string
#: rows back onto rich injury rows by **case-insensitive substring match on the
#: header** (first match wins), so each header intentionally contains exactly
#: one keyword from the adapter's vocabulary and none of the others:
#:   Jugador · Equipo · Pos · Estado · Probabilidad/% · Noticia · Fecha
def _injury_columns(locale: Locale = DEFAULT_LOCALE) -> tuple[Column, ...]:
    return (
        Column(header=t("gcard.col.player", locale),        align="left",  kind="text"),
        Column(header=t("gcard.col.team", locale),          align="left",  kind="text"),
        Column(header="POS",                                align="left",  kind="text"),
        Column(header=t("gcard.inj.col_status", locale),    align="left",  kind="badge"),
        Column(header=t("gcard.inj.col_chance", locale),    align="right", kind="mono"),
        Column(header=t("gcard.inj.col_news", locale),      align="left",  kind="text"),
        Column(header=t("gcard.inj.col_date", locale),      align="left",  kind="text"),
    )


def compose_injury_list(meta: "InjuryListMeta", locale: Locale = DEFAULT_LOCALE) -> GenericCardMeta:
    """Compose a LESIONES card from an ``InjuryListMeta``.

    One row per player across the injured / doubtful / other lists (in that
    order).  Column headers deliberately match the UI adapter's keyword
    vocabulary so it can re-map the string cells onto rich injury rows.
    ``chance_of_playing`` is a number string or an em dash when null;
    ``news_added`` is an ISO date string or empty; ``status`` is the label text.
    """
    from .news_es import news_label  # noqa: PLC0415
    from .renderer import _localized_status_label  # noqa: PLC0415 — deferred, as above

    injured  = tuple(meta.injured)
    doubtful = tuple(meta.doubtful)
    other    = tuple(meta.other)

    pills_list: list[Pill] = []
    if injured:
        pills_list.append(Pill(label=t("gcard.inj.injured", locale, n=len(injured)), tone="bad"))
    if doubtful:
        pills_list.append(Pill(label=t("gcard.inj.doubtful", locale, n=len(doubtful)), tone="warn"))
    if other:
        pills_list.append(Pill(label=t("gcard.inj.unavailable", locale, n=len(other)), tone="bad"))

    def _row(e: Any) -> tuple[str, ...]:
        chance = getattr(e, "chance_of_playing", None)
        chance_cell = str(int(chance)) if chance is not None else "—"
        news_added = getattr(e, "news_added", None)
        return (
            e.web_name,
            e.team_short,
            e.position,
            _localized_status_label(e.status_label, locale),  # i151b: badge text in the locale
            chance_cell,
            news_label(getattr(e, "news", "") or "", locale),  # i151c
            news_added if news_added else "",
        )

    rows = tuple(_row(e) for e in (injured + doubtful + other))

    return GenericCardMeta(
        accent="coral",
        title=t("gcard.inj.title", locale),
        subtitle=None,
        hero=None,
        pills=tuple(pills_list),
        columns=_injury_columns(locale),
        rows=rows,
        footer=None,
    )


# ---------------------------------------------------------------------------
# Dispatch
# ---------------------------------------------------------------------------
#
# Intents WITH a composer here (plain-text-today intents that gain a card):
#   player_form, price_changes, team_fixture_calendar, team_schedule,
#   position_fixture_run, current_gameweek, injury_list
#
# injury_list note: the UI adapter re-maps the generic_card string rows back
# onto rich injury rows by matching column headers, so a card IS emitted (the
# earlier "skip injury_list" decision was reversed by the UI track).
#
# Intents intentionally EXCLUDED (return None):
#   - transfer_suggestion  — bespoke card owned by another track
#   - every intent that already has a bespoke UI card: captain_score,
#     compare_players, rank_candidates, transfer_advice, chip_advice,
#     player_fixture_run, differential_picks, fixture_outlook, zonal_opportunity
# ---------------------------------------------------------------------------

def build_generic_card(
    intent: str,
    meta: "dict[str, Any]",
    raw_output: "dict[str, Any]",
    outcome: str,
    locale: Locale = DEFAULT_LOCALE,
) -> "GenericCardMeta | None":
    """Return a ``GenericCardMeta`` for composer-backed intents, else ``None``.

    Parameters
    ----------
    intent:
        The ``INTENT_*`` constant for the turn.
    meta:
        The dict returned by ``_extract_structured_meta`` (already-built
        deterministic metadata dataclasses keyed by ``FinalResponse`` field).
    raw_output:
        The raw deterministic tool output (used only for ``current_gameweek``,
        which has no metadata dataclass).
    outcome:
        The ``OUTCOME_*`` constant.  A card is only composed on ``"ok"``.

    Returns
    -------
    GenericCardMeta | None
        ``None`` for non-ok outcomes, excluded intents, or when the backing
        metadata is missing/malformed.  Never raises.
    """
    if outcome != "ok":
        return None

    try:
        # Deferred import of intent constants — dispatcher never imports this
        # module, so there is no cycle; kept inside the function to keep the
        # module import-light.
        from .dispatcher import (
            INTENT_PLAYER_FORM,
            INTENT_PRICE_CHANGES,
            INTENT_TEAM_FIXTURE_CALENDAR,
            INTENT_TEAM_SCHEDULE,
            INTENT_POSITION_FIXTURE_RUN,
            INTENT_CURRENT_GAMEWEEK,
            INTENT_INJURY_LIST,
        )

        if intent == INTENT_INJURY_LIST:
            m = meta.get("injury_list")
            return compose_injury_list(m, locale) if m is not None else None
        if intent == INTENT_PLAYER_FORM:
            m = meta.get("player_form")
            return compose_player_form(m, locale) if m is not None else None
        if intent == INTENT_PRICE_CHANGES:
            m = meta.get("price_changes")
            return compose_price_changes(m, locale) if m is not None else None
        if intent == INTENT_TEAM_FIXTURE_CALENDAR:
            m = meta.get("team_calendar")
            return compose_team_fixture_calendar(m, locale) if m is not None else None
        if intent == INTENT_TEAM_SCHEDULE:
            m = meta.get("team_schedule")
            return compose_team_schedule(m, locale) if m is not None else None
        if intent == INTENT_POSITION_FIXTURE_RUN:
            m = meta.get("position_fixture_run")
            return compose_position_fixture_run(m, locale) if m is not None else None
        if intent == INTENT_CURRENT_GAMEWEEK:
            gw = raw_output.get("gameweek")
            return compose_current_gameweek(int(gw), locale) if gw is not None else None
    except Exception:  # noqa: BLE001 — composition must never raise into the caller
        return None

    return None


def generic_card_to_dict(card: "GenericCardMeta | None") -> "dict[str, Any] | None":
    """Serialise a ``GenericCardMeta`` to a JSON-safe dict (or ``None``).

    Mirrors the per-meta serializer pattern in ``fpl_server.py``.  ``rows`` is
    emitted as a list of lists of strings; ``hero``/``pills``/``columns`` as
    plain dicts.
    """
    if card is None:
        return None
    return {
        "accent":   card.accent,
        "title":    card.title,
        "subtitle": card.subtitle,
        "hero": (
            None if card.hero is None
            else {
                "value": card.hero.value,
                "label": card.hero.label,
                "tone":  card.hero.tone,
            }
        ),
        "pills": [
            {"label": p.label, "tone": p.tone} for p in card.pills
        ],
        "columns": [
            {"header": c.header, "align": c.align, "kind": c.kind}
            for c in card.columns
        ],
        "rows": [list(r) for r in card.rows],
        "footer": card.footer,
        # R6 two-player payload; null on every other card (same key set as the dataclass serializer, _to_dict).
        "involvement_compare": card.involvement_compare,
        "position_pitch": card.position_pitch,
        "match_bars": card.match_bars,
        # badge text -> tone, set by the EO cards only; null on every other card (same key set as _to_dict)
        "badge_tones": dict(card.badge_tones) if card.badge_tones else None,
    }
