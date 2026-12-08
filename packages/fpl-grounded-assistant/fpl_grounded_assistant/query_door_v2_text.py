"""The query door v2's texts: the wire schema the model is offered and the prompt that points to it (composable
answers, PR 6). Offered only with ``FPL_QUERY_DOOR_V2``; the v1 texts (``query_door_text``) are frozen and untouched.

One call reads a whole message:

    {parts: [{spec, quotes[], unclear?}], context_ignored[], not_expressible[], followup_of_card?}

``spec`` is the v2 spec of ``query_spec_v2`` (``v`` may be left out). With ``followup_of_card`` the first part's
``spec`` holds only what the message changes on the card on screen.

Pure data: this module imports only the catalogue and the v2 vocabulary.
"""
from __future__ import annotations

from typing import Any

from fpl_grounded_assistant import query_catalogue as cat
from fpl_grounded_assistant import query_spec_v2 as v2
from fpl_grounded_assistant.query_door_text import PROMPT_REPLACEMENTS, _OVERRIDE_END, _OVERRIDE_START
from fpl_grounded_assistant.query_taps_v2 import PILL_PATHS

MAX_PARTS = 5
#: Fields with no default: the only ones a part may ask about.
UNCLEAR_FIELDS = ("subject", "zone", "club", "flank")


def _enum(values: Any, desc: str | None = None) -> dict[str, Any]:
    out: dict[str, Any] = {"type": "string", "enum": list(values)}
    if desc:
        out["description"] = desc
    return out


def _object(properties: dict[str, Any], desc: str | None = None, required: tuple[str, ...] = ()) -> dict[str, Any]:
    out: dict[str, Any] = {"type": "object", "properties": properties}
    if desc:
        out["description"] = desc
    if required:
        out["required"] = list(required)
    return out


def _array(items: dict[str, Any], desc: str | None = None) -> dict[str, Any]:
    out: dict[str, Any] = {"type": "array", "items": items}
    if desc:
        out["description"] = desc
    return out


_TEXT = {"type": "string"}
_NAMES = _array(_TEXT)
_ZONES = tuple(sorted({z for areas in cat.ZONE_AREAS.values() for z in areas}))


def _match_set(desc: str) -> dict[str, Any]:
    return _object({
        "window": _object({
            "kind": _enum(v2.WINDOW_KINDS),
            "value": {"description": "season: leave out; last_n/gw: integer; gw_range: [from,to]; since_date: MM-DD "
                                     "(YYYY-MM-DD only if the user wrote the year); date_range: [YYYY-MM-DD, "
                                     "YYYY-MM-DD] (a month is a range)."}}, required=("kind",)),
        "last_matches": _object({"n": {"type": "integer", "description": "Leave out for 'form' / 'lately'."},
                                 "of": _enum(v2.LAST_OF, "all: the last n matches, then the other filters ('of the "
                                             "last 5, those v X'); filtered: the filters, then the last n ('the last "
                                             "5 v X').")}),
        "opponent": _array(_TEXT, "Rival clubs as written (any of them). With no period stated this means the last "
                                  "meeting."),
        "group": _object({"name": _enum(v2.GROUP_NAMES),
                          "basis": _enum(v2.GROUP_BASES, "Only if the user said which table."),
                          "on": _enum(v2.GROUP_ON, "opponent: matches against that group; subject: clubs in it.")},
                         required=("name",)),
        "venue": _enum(v2.VENUES),
        "result": _enum(v2.RESULTS),
        "players": _array(_object({"condition": _enum(v2.PLAYER_CONDITIONS), "player": _TEXT},
                                  required=("condition", "player")), "Matches with or without a player."),
    }, desc)


def _spec() -> dict[str, Any]:
    selection = _object({
        "subject": _object({"kind": _enum(v2.SUBJECT_KINDS), "clubs": _NAMES, "players": _NAMES,
                            "positions": _array(_enum(cat.POSITIONS)), "my_squad": {"type": "boolean"}},
                           "Who the card is about, as written."),
        "match_set": _match_set("Which matches. Leave out what the user did not say."),
        "compare_to": _match_set("The SECOND set of matches, only with computation.shape comparison when the user "
                                 "compares two periods or conditions."),
        "versus": _array(_TEXT, "Two subjects side by side on the same matches."),
        "side": _enum(v2.SIDES, "Shots for the subject or against it."),
        "events": _object({"zone": _enum(_ZONES, "The attacker's side."),
                           "outcome": _array(_enum(v2.SHOT_OUTCOMES)), "body_part": _array(_enum(v2.BODY_PARTS)),
                           "penalty": {"type": "boolean"}, "minute_range": _array({"type": "integer"}),
                           "xg_range": _array({"type": "number"}), "shooter": _TEXT}, "Which shots count."),
        "population": _array(_object({"field": _enum(f for f in cat.FILTER_FIELDS if f != "zone"),
                                      "op": _enum(cat.OPS),
                                      "value": {"description": "position GKP|DEF|MID|FWD; price in millions; club "
                                                               "as written; owned_now percent or \"low\"; "
                                                               "minutes_in_window integer; set_piece "
                                                               + "|".join(cat.SET_PIECES) + "."}},
                                     required=("field", "op", "value")),
                             "Row filters of a ranking or a comparison. Only with computation."),
    })
    metrics = list(cat.METRICS)
    computation = _object({
        "metric": _enum(metrics, "The statistic asked for; team_ ids at team grain. If no id means it, do not pick "
                                 "the nearest: report it in not_expressible. team_shots = a club's shots; with "
                                 "selection.side against = the shots it concedes."),
        "operator": _enum(cat.OPERATORS), "metric_minus": _enum(metrics), "metric_plus": _enum(metrics),
        "area": _enum(cat.ZONE_AREAS, "Only with the team_zone_ metrics; left and right are the ATTACKER's."),
        "metrics": _array(_enum(metrics), "Other statistics shown beside metric for the same subject and matches "
                                          "('goals vs xG'). Only with shape comparison."),
        "split_by": _enum(v2.SPLIT_BY, "One metric split by shot type ('goals by body part'). Only with shape "
                                       "comparison."),
        "shape": _enum(cat.SHAPES), "order": _enum(("asc", "desc")), "top_n": {"type": "integer"},
    }, "The arithmetic. Leave the whole object out for a view that only shows data (a shot map).", ("metric",))
    presentation = _object({"template_hint": _enum(v2.TEMPLATES), "extras": _NAMES,
                            "reading": _enum(v2.READINGS, "short only when the user asks for an opinion.")})
    spec = _object({"selection": selection, "computation": computation, "presentation": presentation,
                    "cleared": _array(_enum(PILL_PATHS), "Follow-up only: dimensions the user removed.")},
                   "Only these four keys. Every selection key (side, match_set, events, compare_to, population, "
                   "versus) goes INSIDE selection; quotes and unclear belong to the part, not here.", ("selection",))
    spec["additionalProperties"] = False
    return spec


#: C6h: one rule per family of interpretation errors the card does not reveal. Examples are synthetic.
READING_RULES = (
    "Reading rules. "
    "(1) Bounds: 'up to / at most / hasta / no more than' = le; 'under / less than / below / menos de' = lt; "
    "'over / more than' = gt; 'at least / minimum / mínimo' = ge ('keepers at most 4.5m' -> price le 4.5). "
    "(2) 'scorers / top scorers / goleadores' = goals_scored; total_points only for points. "
    "(3) 'last N matches / games / partidos' = last_matches.n; 'last N gameweeks / jornadas' = window last_n; "
    "with a venue the N counts matches at that venue ('last 3 home games' -> venue home, last_matches "
    "{n: 3, of: filtered}). "
    "(4) An edit that names a new period changes match_set.window or last_matches ('now GW2 to GW6' -> window "
    "gw_range [2, 6]); 'flip it / al revés / what they concede' flips side. "
    "(5) 'lately / recently / últimamente' with no number = last_matches with n left out, never the season. "
    "(6) 'with him playing' = played_60 unless the user says started; a with/without comparison uses operator "
    "per_match. "
    "(7) Every filter the user names (a minute range, 'without X', a flank) goes in the spec, or in "
    "not_expressible; never drop one. "
    "(8) A club name that fits two clubs (a shared city name) sets unclear club; never guess."
)


def build_query_v2_parameters() -> tuple[str, dict[str, Any]]:
    """(description, parameters) of the v2 ``query`` tool."""
    desc = (
        "The one tool for questions that show, rank, list, total or compare players or teams on statistics or "
        "shots, over any set of matches. Read the WHOLE message in this one call. Make one part per separate "
        f"analysis the user asks for (at most {MAX_PARTS}), each complete on its own, with `quotes`: words copied "
        "from the message that state it. Fill a field only with what the user stated; code applies the defaults and "
        "shows them. Background the user gives that asks for nothing (their own squad, their mood) goes in "
        "context_ignored, never in a spec. A constraint the form cannot state goes in not_expressible with its kind "
        "and the index of the part it restricts. Set `unclear` on a part only when it needs one of these and the "
        "message does not settle it: subject (no club or player to look at), zone (which area), club (a name that "
        "fits two clubs), flank (a side said from the defence's point of view, such as 'their right'; give the side "
        "word in unclear.side). Every other gap has a default: do not ask. "
        "If the message changes the card on screen instead of asking something new, set followup_of_card and put in "
        "the first part's spec ONLY what changes (selection: {} when the selection does not change). "
        "Nesting, for 'defenders up to 5m with the most xA at home': {\"spec\": {\"selection\": {\"subject\": "
        "{\"positions\": [\"DEF\"]}, \"match_set\": {\"venue\": \"home\"}, \"population\": [{\"field\": \"price\", "
        "\"op\": \"le\", \"value\": 5.0}]}, \"computation\": {\"metric\": \"expected_assists\"}}, \"quotes\": "
        "[\"defenders up to 5m\", \"most xA at home\"]}. "
        "A side-by-side (shape comparison) says what is compared in exactly ONE way: two match sets "
        "(selection.compare_to), two or more clubs or players in subject, computation.metrics, or "
        "computation.split_by. "
        "Ownership as it was AT THAT TIME is not_expressible with kind ownership_then. "
        + READING_RULES + " "
        "Phrases that name one metric: " + "; ".join(f"'{k}' = {t}" for k, t in cat.METRIC_PHRASES.items()) + "."
    )
    part = _object({
        "spec": _spec(),
        "quotes": _array(_TEXT, "Words copied from the message, at most 12 each."),
        "unclear": _object({"field": _enum(UNCLEAR_FIELDS), "side": _enum(("left", "right")), "quote": _TEXT},
                           required=("field",)),
    }, required=("spec", "quotes"))
    parameters = {
        "type": "object",
        "properties": {
            "parts": _array(part, "One per analysis asked for, in the order asked."),
            "context_ignored": _array(_object({"quote": _TEXT}, required=("quote",))),
            "not_expressible": _array(_object({"kind": _enum(cat.UNSUPPORTED_KINDS), "quote": _TEXT,
                                               "part": {"type": "integer", "description": "Index of the part, from 0."}},
                                              required=("kind", "quote"))),
            "followup_of_card": {"type": "boolean"},
        },
        "required": ["parts"],
        "additionalProperties": False,
    }
    return desc, parameters


QUERY_V2_DESCRIPTION, QUERY_V2_PARAMETERS = build_query_v2_parameters()

OVERRIDE_BLOCK_V2 = (
    "QUERY OVERRIDE (highest tool-routing priority):\n"
    "  - Any request to show, rank, order, list, total or compare players OR teams on a statistic or on shots,\n"
    "    over any set of matches, and any change to the card on screen\n"
    "    → call query FIRST and as the ONLY tool, ONCE for the whole message: one part per analysis asked for.\n"
    "    Fill only what the user stated; each part quotes the words that state it.\n"
    "  - Never choose another tool from keyword overlap in the metric (for example, do\n"
    "    not choose a gameweek tool because the requested metric mentions gameweek/jornada).\n"
    "  - If the metric is unfamiliar or no listed id means it, do not pick the nearest id: report it in\n"
    "    not_expressible. Do not synthesize an answer from other data or fail silently.\n"
)

#: Put before the question when the UI sent the card on screen (``query_context``).
CARD_ON_SCREEN_NOTE = "[Card on screen, as a query spec: {spec}]\n"
#: Put before the question when the pre-route says the message asks for several things.
SPLIT_NOTE = "[This message asks for several things: one query call, one part for each.]\n"


def rewrite_prompt_v2(base: str) -> str:
    """The orchestrator prompt with door v2 on. Raises if an anchor moved, as v1's rewrite does."""
    start = base.index(_OVERRIDE_START)
    end = base.index(_OVERRIDE_END, start) + len(_OVERRIDE_END)
    out = base[:start] + OVERRIDE_BLOCK_V2 + base[end:]
    for old, new in PROMPT_REPLACEMENTS:
        if out.count(old) != 1:
            raise RuntimeError(f"query door v2: prompt anchor not found exactly once: {old[:40]!r}")
        out = out.replace(old, new)
    if "rank_players_by_metric" in out:
        raise RuntimeError("query door v2: the prompt still names the withdrawn ranking tool")
    return out
