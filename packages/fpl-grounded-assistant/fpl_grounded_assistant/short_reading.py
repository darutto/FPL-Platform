"""The short reading of a composed card: one model call over the card and its context pack, checked fail-closed
(composable answers, PR 8). Behind ``FPL_CARD_READING`` and ``FPL_COMPOSER``, both off by default.

    write_reading(card, facts, lang, reader) -> (text | None, outcome, usage)

The model sees the card's own words and the pack's facts. It never sees what the user typed, and it gets no tools.
It writes **no number and no name**: it quotes a fact as ``{f3}`` and code puts the fact's whole phrase there.

Rejected (no reading, the card stays as it is, no retry): an unknown fact id; no fact at all; any digit or number
word of its own; a club or player name of its own; a capitalised word inside a sentence that is not a chip name;
too many sentences or too long; markup. What code cannot catch, and the readings' own probe must measure: an
invented name from outside FPL at the start of a sentence, and a wrong judgement about a true fact.
"""
from __future__ import annotations

import json
import logging
import os
import re
from dataclasses import dataclass
from typing import Any, Callable, Mapping, Sequence

from fpl_grounded_assistant import query_brakes as v1
from fpl_grounded_assistant.context_pack import Fact
from fpl_grounded_assistant.query_spec_v2 import composer_enabled

_LOG = logging.getLogger(__name__)

FLAG = "FPL_CARD_READING"
MAX_SENTENCES = 3
MAX_RAW_CHARS = 420                     # the model's own text, placeholders included
MAX_TEXT_CHARS = 700                    # with the phrases in
MAX_OUTPUT_TOKENS = 600
TIMEOUT_S = 8.0

#: Outcomes, for the audit (never any text).
OK, ERROR, TIMEOUT, OVER_CAP = "ok", "error", "timeout", "over_cap"
REJECT_EMPTY, REJECT_UNKNOWN_FACT, REJECT_NO_FACT, REJECT_DIGIT, REJECT_NUMBER_WORD, REJECT_NAME = (
    "rejected_empty", "rejected_unknown_fact", "rejected_no_fact", "rejected_digit", "rejected_number_word",
    "rejected_name")
REJECT_CAPITALISED, REJECT_LENGTH, REJECT_MARKUP = "rejected_capitalised", "rejected_length", "rejected_markup"

#: Chip names stay in English in both languages.
CHIP_NAMES = ("Wildcard", "Bench Boost", "Free Hit", "Triple Captain")
_ALLOWED_CAPITALS = frozenset(w for chip in CHIP_NAMES for w in chip.split()) | {"FPL"}

#: Number words, accent-folded. Spanish "un / una / uno" are left out (articles); "once" is eleven in Spanish and a
#: count in English, so it is in.
NUMBER_WORDS = frozenset("""
cero dos tres cuatro cinco seis siete ocho nueve diez once doce trece catorce quince dieciseis diecisiete
dieciocho diecinueve veinte treinta cuarenta cincuenta cien ciento mil primero primer primera segundo segunda
tercero tercer tercera cuarto cuarta quinto quinta sexto septimo octavo noveno decimo doble triple docena mitad
par ambos ambas solitario
zero one two three four five six seven eight nine ten eleven twelve thirteen fourteen fifteen sixteen seventeen
eighteen nineteen twenty thirty forty fifty hundred thousand first second third fourth fifth sixth seventh eighth
ninth tenth twice thrice double treble dozen half couple both single brace hattrick
""".split())

_PLACEHOLDER = re.compile(r"\{(f[0-9]{1,3})\}")
_SENTENCE_END = re.compile(r"[.!?…]+(?=\s|$)")
_WORD = re.compile(r"[^\W\d_]+")

SYSTEM: Mapping[str, str] = {
    "es": (
        "Escribes una lectura corta de una tarjeta de Fantasy Premier League, en español.\n"
        "Recibes la tarjeta y una lista de datos con identificador. Elige los datos que más importan y escribe de "
        "una a tres frases.\n"
        "REGLAS:\n"
        "- Para citar un dato escribe SOLO su identificador entre llaves, por ejemplo {f3}. El sistema pone ahí la "
        "frase completa del dato, así que tu texto debe leerse bien con esa frase dentro.\n"
        "- NUNCA escribas por tu cuenta un número (ni en cifras ni en palabras) ni un nombre de club, jugador o "
        "persona.\n"
        "- No afirmes nada que los datos no digan.\n"
        "- Plantéalo siempre como oportunidad: qué se puede aprovechar.\n"
        "- Los nombres de los chips van en inglés: Wildcard, Bench Boost, Free Hit, Triple Captain.\n"
        "- Solo texto: sin listas, sin títulos, sin formato."),
    "en": (
        "You write a short reading of a Fantasy Premier League card, in British English.\n"
        "You get the card and a list of facts, each with an id. Pick the facts that matter most and write one to "
        "three sentences.\n"
        "RULES:\n"
        "- To quote a fact write ONLY its id in braces, for example {f3}. The system puts the fact's whole phrase "
        "there, so your text must read well with that phrase in it.\n"
        "- NEVER write a number of your own (digits or words), nor the name of a club, a player or a person.\n"
        "- Claim nothing the facts do not say.\n"
        "- Always frame it as an opportunity: what there is to make use of.\n"
        "- Use \"he\" for a player.\n"
        "- Chip names stay as they are: Wildcard, Bench Boost, Free Hit, Triple Captain.\n"
        "- Plain text: no lists, no headings, no formatting."),
}


def reading_enabled() -> bool:
    return composer_enabled() and os.environ.get(FLAG, "").strip().lower() in ("1", "true", "on", "yes")


@dataclass(frozen=True)
class Reply:
    """What one reading call returned. ``text`` None: it failed (``timed_out`` says how)."""

    text: str | None
    input_tokens: int = 0
    output_tokens: int = 0
    cache_read_tokens: int = 0
    timed_out: bool = False


#: (system prompt, user message) -> Reply.
Reader = Callable[[str, str], Reply]


def user_message(card: Mapping[str, Any], facts: Sequence[Fact]) -> str:
    """The card's own words and the facts. Nothing the user typed, and no shot-by-shot detail."""
    shown = [b["fallback_text"] for b in card["blocks"] if b["id"] not in ("ReadingLine", "ShotMap", "ReadingSlot")]
    return json.dumps({"card": {"selection": card["reading"]["text"], "shows": shown},
                       "facts": [f.to_dict() for f in facts]}, ensure_ascii=False)


# ------------------------------------------------------------------------------------------------------ the check

def _name_vocabulary(bootstrap: Mapping[str, Any]) -> set[str]:
    out = set(v1._name_words(bootstrap))
    for team in bootstrap.get("teams") or []:
        for key in ("name", "short_name"):
            out.update(v1._key(str(team.get(key) or "")))
    return out


def check(raw: str, facts: Sequence[Fact], bootstrap: Mapping[str, Any]) -> tuple[str | None, str]:
    """(the reading with its phrases in, ``ok``) or (None, why it is refused)."""
    raw = (raw or "").strip()
    if not raw:
        return None, REJECT_EMPTY
    by_id = {f.id: f.text for f in facts}
    used = _PLACEHOLDER.findall(raw)
    if any(fact_id not in by_id for fact_id in used):
        return None, REJECT_UNKNOWN_FACT
    if not used:
        return None, REJECT_NO_FACT
    own = _PLACEHOLDER.sub(" \u0000 ", raw)                     # the model's own words, facts marked
    if re.search(r"[{}\[\]<>*#|_`]", own) or "\n" in raw:
        return None, REJECT_MARKUP
    if len(raw) > MAX_RAW_CHARS or len([s for s in _SENTENCE_END.split(raw) if s.strip()]) > MAX_SENTENCES:
        return None, REJECT_LENGTH
    if any(c.isnumeric() or c in "%£€$" for c in own):
        return None, REJECT_DIGIT
    if any(v1._fold(w) in NUMBER_WORDS for w in _WORD.findall(own)):
        return None, REJECT_NUMBER_WORD
    names = _name_vocabulary(bootstrap)
    if v1._club_mentions(own, v1._words(own), bootstrap):
        return None, REJECT_NAME
    for match in _WORD.finditer(own):
        word = match.group(0)
        if not word[0].isupper() or word in _ALLOWED_CAPITALS or word == "I":
            continue
        if v1._fold(word) in names:                              # a name, wherever it stands
            return None, REJECT_NAME
        before = own[:match.start()].rstrip(" \"'«“(¿¡")
        if before and before[-1] not in ".!?…":                  # inside a sentence (after a fact too)
            return None, REJECT_CAPITALISED
    text = _PLACEHOLDER.sub(lambda m: by_id[m.group(1)], raw)
    # A sentence that opens with a fact opens with a capital.
    text = re.sub(r"(^|[.!?…]\s+)([a-záéíóúñ])", lambda m: m.group(1) + m.group(2).upper(), text)
    if len(text) > MAX_TEXT_CHARS:
        return None, REJECT_LENGTH
    return text, OK


def write_reading(card: Mapping[str, Any], facts: Sequence[Fact], lang: str, reader: Reader,
                  bootstrap: Mapping[str, Any]) -> tuple[str | None, str, Reply]:
    """One call, then the check. Never raises: any failure is no reading."""
    try:
        reply = reader(SYSTEM[lang], user_message(card, facts))
        if reply.text is None:
            return None, TIMEOUT if reply.timed_out else ERROR, reply
        text, outcome = check(reply.text, facts, bootstrap)
        return text, outcome, reply
    except Exception:  # noqa: BLE001 -- the card never depends on its reading
        _LOG.exception("short reading failed")
        return None, ERROR, Reply(None)
