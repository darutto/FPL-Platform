"""Which league and gameweek a message asks about, read by CODE from the user's own words.

A league id is taken only from the user's text (an FPL league link, an id after "league"/"liga", or a
message that is just the number) or from the configured public leagues. It is never a model argument,
and a league is never looked up by searching for its name.

Configured public leagues: env ``FPL_PUBLIC_LEAGUES``, comma-separated ``id:name`` pairs.
"""
from __future__ import annotations

import os
import re
from typing import Any

from .league_eo import _fold
from .orch_config import _TRUTHY

PUBLIC_LEAGUES_ENV = "FPL_PUBLIC_LEAGUES"

#: Whether ANY private league named by link or id can be read, member or not: env, default OFF until the owner
#: decides. While off, a link or id works only for a configured public league or one of the user's own.
OPEN_LINK_ENV = "FPL_LEAGUE_EO_OPEN_LINK"

_ID = r"(\d{3,10})(?!\d)"
_URL = re.compile(r"(?:fantasy\.premierleague\.com(?:/[a-z]{2})?/leagues|leagues-classic)/" + _ID
                  + r"(?:/standings/([a-z]))?", re.IGNORECASE)
_WORD_ID = re.compile(r"\b(?:liga|league)(?:\s+id)?\s*[#:=]?\s*" + _ID
                      + r"|\bid(?:\s+(?:de\s+la\s+liga|of\s+the\s+league))?\s*[#:=]?\s*" + _ID, re.IGNORECASE)
_BARE = re.compile(r"^\s*" + _ID + r"\s*$")
_GW = re.compile(r"\b(?:gw|gameweek|game\s+week|jornada|fecha)\s*[#.]?\s*(\d{1,2})(?!\d)", re.IGNORECASE)


def parse_league_id(text: str) -> int | None:
    """The classic league id written in *text*, or None. A head-to-head link is not a classic league."""
    url = _URL.search(text or "")
    if url:
        return None if (url.group(2) or "").lower() == "h" else int(url.group(1)) or None
    match = _WORD_ID.search(_fold(text or "")) or _BARE.match(text or "")
    if not match:
        return None
    return int(next(g for g in match.groups() if g)) or None


def parse_gameweek(text: str) -> int | None:
    """The gameweek *text* names ("fecha 12", "GW12"), only when it names exactly one."""
    found = {int(n) for n in _GW.findall(_fold(text or ""))}
    gw = found.pop() if len(found) == 1 else None
    return gw if gw is not None and 1 <= gw <= 38 else None


def _words(text: Any) -> str:
    return " ".join(re.findall(r"[a-z0-9]+", _fold(str(text or ""))))


def public_leagues() -> dict[int, str]:
    """The configured public leagues ``{id: name}``; a malformed pair is skipped."""
    out: dict[int, str] = {}
    for pair in os.environ.get(PUBLIC_LEAGUES_ENV, "").split(","):
        ident, _, name = pair.partition(":")
        if ident.strip().isdecimal() and int(ident) > 0 and _words(name):
            out[int(ident)] = name.strip()
    return out


def configured_league(*texts: Any) -> int | None:
    """The one configured league whose whole name appears in one of *texts* (the longest name wins)."""
    for text in texts:
        folded = f" {_words(text)} "
        hits = [(len(_words(name)), ident) for ident, name in public_leagues().items()
                if f" {_words(name)} " in folded]
        if hits:
            best = max(length for length, _ in hits)
            top = [ident for length, ident in hits if length == best]
            return top[0] if len(top) == 1 else None
    return None


def open_link_lookup() -> bool:
    return os.environ.get(OPEN_LINK_ENV, "").strip().lower() in _TRUTHY


def allowed_without_membership(league_id: int) -> bool:
    return open_link_lookup() or league_id in public_leagues()
