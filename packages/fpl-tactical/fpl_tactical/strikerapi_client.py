"""
fpl_tactical.strikerapi_client
==============================
Thin HTTP client for the StrikerAPI shot source.

    POST https://mcp.strikerapi.com/v1/{tool}   header x-api-key, JSON body
    reply {"data": ...}; headers x-credits-used / x-credits-remaining

Costs (measured by the reviewer, not re-measured here): ``get_shot_map`` 10,
``list_games`` 2. The key comes from ``STRIKERAPI_KEY`` and is never logged
or echoed; every error message is built without it.

The transport is injectable so tests never touch the network: ``transport``
is ``callable(url, headers, body_bytes) -> (status, response_headers, text)``.
"""

from __future__ import annotations

import json
import os
import time
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from typing import Callable

BASE_URL = "https://mcp.strikerapi.com/v1/"
ENV_KEY = "STRIKERAPI_KEY"

COST_LIST_GAMES = 2
COST_SHOT_MAP = 10

#: The source's documented limits: 60 requests a minute, but 10 a minute while the balance is under 100 credits.
#: Under the threshold the calls are spaced PACE_SECONDS apart (a margin over 6 s). On HTTP 429 the call waits
#: and is retried at most RETRY_429_MAX times (the docs do not say whether a 429 is billed, so no hard retry),
#: then stops as any other error.
LOW_BALANCE = 100
PACE_SECONDS = 7.0
RETRY_429_MAX = 3
RETRY_429_WAIT = 61.0
RETRY_429_WAIT_CAP = 120.0

Transport = Callable[[str, dict, bytes], "tuple[int, dict, str]"]


class StrikerApiError(RuntimeError):
    """The source answered with an error, or could not be reached."""


def _urllib_transport(url: str, headers: dict, body: bytes) -> tuple[int, dict, str]:
    req = urllib.request.Request(url, data=body, method="POST", headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=60) as resp:  # noqa: S310 - fixed https host
            return resp.status, dict(resp.headers.items()), resp.read().decode("utf-8")
    except urllib.error.HTTPError as exc:
        return exc.code, dict(exc.headers.items()), exc.read().decode("utf-8", "replace")
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        raise StrikerApiError(f"shot source unreachable: {type(exc).__name__}") from None


@dataclass
class StrikerApiClient:
    api_key: str | None = None
    transport: Transport = _urllib_transport
    credits_remaining: int | None = None
    credits_spent: int = 0
    #: ``callable(tool, request_body, response_text)``, run for every HTTP 200
    #: BEFORE the text is parsed: the paid response is kept first.
    on_response: Callable[[str, dict, str], None] | None = None
    #: injected so that tests never wait
    sleep: Callable[[float], None] = time.sleep
    clock: Callable[[], float] = time.monotonic
    _calls: list = field(default_factory=list)
    _last_call_at: float | None = None

    def __post_init__(self) -> None:
        if self.api_key is None:
            self.api_key = os.environ.get(ENV_KEY, "").strip() or None

    def _pace(self) -> None:
        """Space the calls while the reported balance is under LOW_BALANCE (10 requests a minute there)."""
        if self.credits_remaining is None or self.credits_remaining >= LOW_BALANCE or self._last_call_at is None:
            return
        wait = self._last_call_at + PACE_SECONDS - self.clock()
        if wait > 0:
            self.sleep(wait)

    def _send(self, tool: str, body: dict) -> tuple[int, dict, str]:
        headers = {
            "Content-Type": "application/json",
            "x-api-key": self.api_key,
            "User-Agent": "python-client",
        }
        self._pace()
        try:
            return self.transport(BASE_URL + tool, headers, json.dumps(body).encode("utf-8"))
        finally:
            self._last_call_at = self.clock()

    def call(self, tool: str, body: dict) -> dict:
        if not self.api_key:
            raise StrikerApiError(f"{ENV_KEY} is not set")
        for attempt in range(RETRY_429_MAX + 1):
            status, resp_headers, text = self._send(tool, body)
            low = {k.lower(): v for k, v in resp_headers.items()}
            try:
                if "x-credits-remaining" in low:
                    self.credits_remaining = int(float(low["x-credits-remaining"]))
                if "x-credits-used" in low:
                    self.credits_spent += int(float(low["x-credits-used"]))
            except ValueError:
                pass
            self._calls.append(tool)
            if status == 429 and attempt < RETRY_429_MAX:
                self.sleep(_retry_wait(low))
                continue
            break
        if status == 429:
            raise StrikerApiError(f"{tool} answered HTTP 429 (rate limit) after {RETRY_429_MAX} waits")
        if status == 402:
            raise StrikerApiError(f"{tool} answered HTTP 402: the source's credits are exhausted")
        if status != 200:
            raise StrikerApiError(f"{tool} answered HTTP {status}")
        if self.on_response is not None:
            self.on_response(tool, body, text)
        return parse_data(tool, text)

    def list_games(self, season: int) -> list[dict]:
        """Finished games of the season (PL is the default league), paged 200 at a time."""
        games: list[dict] = []
        offset = 0
        for _ in range(10):  # a season is 380 games: 2 pages; the bound only stops a runaway
            body: dict = {"season": season, "status": "final", "limit": 200}
            if offset:
                body["offset"] = offset
            data = self.call("list_games", body)
            page, nxt = games_page(data)
            games.extend(page)
            if not nxt:
                return games
            offset = int(nxt)
        raise StrikerApiError("list_games kept paging")

    def competition_games_page(self, league: str, season: int, offset: int = 0) -> tuple[list[dict], object]:
        """One page (up to 200) of another competition's games, any status, and the next offset (falsy at the end)."""
        body: dict = {"league": league, "season": season, "limit": 200}
        if offset:
            body["offset"] = offset
        return games_page(self.call("list_games", body))

    def shot_map_for_game(self, game_id: str) -> list[dict]:
        data = self.call("get_shot_map", {"game_id": str(game_id)})
        return shots_of(data)

    def shot_map_for_team(self, team_code: str, season: int) -> list[dict]:
        data = self.call("get_shot_map", {"team": team_code, "season": season})
        return shots_of(data)


def _retry_wait(low_headers: dict) -> float:
    try:
        asked = float(low_headers.get("retry-after", ""))
    except ValueError:
        return RETRY_429_WAIT
    return min(max(asked, 1.0), RETRY_429_WAIT_CAP)


def parse_data(tool: str, text: str) -> dict:
    """The ``data`` field of a 200 response's text."""
    try:
        payload = json.loads(text)
    except ValueError:
        raise StrikerApiError(f"{tool} answered with a non-JSON body") from None
    if not isinstance(payload, dict) or "data" not in payload:
        raise StrikerApiError(f"{tool} answered without a data field")
    return payload["data"]


def games_page(data: object) -> tuple[list[dict], object]:
    page = data.get("games") if isinstance(data, dict) else None
    if not isinstance(page, list):
        raise StrikerApiError("list_games answered without a games list")
    return page, data.get("next_offset")  # type: ignore[union-attr]


def shots_of(data: object) -> list[dict]:
    shots = data.get("shots") if isinstance(data, dict) else None
    if not isinstance(shots, list):
        raise StrikerApiError("get_shot_map answered without a shots list")
    return shots
