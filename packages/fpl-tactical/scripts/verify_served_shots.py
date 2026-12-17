"""Poll /healthz until production serves the shot file that was just published.

    python scripts/verify_served_shots.py --url <.../healthz> --season 2026-2027

The expected ``ingested_at`` is read from the published pointer (the working
store's, the very bytes ``publish`` uploaded and read back), so "it changed" is
not enough: production must serve THAT file. A match needs, under
``tactical_store_sync``: ok true, source_serving strikerapi, the season, and the
same ingested_at. Errors and 502s while the service restarts are waited out.

Exit codes: 0 served, 1 not served within the timeout, 2 no usable pointer.
The URL is never printed.
"""

from __future__ import annotations

import argparse
import json
import sys
import time
import urllib.request
from pathlib import Path

from fpl_tactical.paths import SOURCE_STRIKERAPI, source_pointer_path


def fetch_json(url: str) -> dict:
    req = urllib.request.Request(url, headers={"User-Agent": "python-client"})
    with urllib.request.urlopen(req, timeout=30) as resp:  # noqa: S310 - URL comes from a repository secret
        return json.loads(resp.read().decode("utf-8"))


def expected_ingested_at(pointer: Path) -> str:
    """The published pointer's ``ingested_at``; ValueError when there is none to compare with."""
    try:
        data = json.loads(Path(pointer).read_text(encoding="utf-8"))
        value = data.get("ingested_at")
    except (OSError, ValueError, AttributeError) as exc:
        raise ValueError(f"cannot read the published pointer: {type(exc).__name__}") from None
    if data.get("source") != SOURCE_STRIKERAPI or not value:
        raise ValueError("the published pointer carries no strikerapi ingested_at")
    return str(value)


def mismatches(body: object, season: str, ingested_at: str) -> list[str]:
    """Why this /healthz body does not show the published file (empty = it does)."""
    block = body.get("tactical_store_sync") if isinstance(body, dict) else None
    if not isinstance(block, dict):
        return ["no tactical_store_sync block"]
    out = []
    if block.get("ok") is not True:
        out.append(f"ok={block.get('ok')!r}")
    for key, want in (("source_serving", SOURCE_STRIKERAPI), ("season", season), ("ingested_at", ingested_at)):
        if block.get(key) != want:
            out.append(f"{key}={block.get(key)!r} expected {want!r}")
    return out


def wait_until_served(
    url: str, season: str, ingested_at: str, *, timeout: float, interval: float,
    fetch=fetch_json, clock=time.monotonic, sleep=time.sleep,
) -> bool:
    start = clock()
    while True:
        try:
            why = mismatches(fetch(url), season, ingested_at)
        except Exception as exc:  # noqa: BLE001 - restarting service: keep polling until the timeout
            why = [f"no answer ({type(exc).__name__})"]
        elapsed = clock() - start
        if not why:
            print(f"[served] production serves ingested_at={ingested_at} after {elapsed:.0f}s", flush=True)
            return True
        print(f"[served t={elapsed:.0f}s] {'; '.join(why)}", flush=True)
        if elapsed >= timeout:
            print(f"[served] TIMEOUT after {elapsed:.0f}s", file=sys.stderr, flush=True)
            return False
        sleep(min(interval, timeout - elapsed))


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--url", required=True)
    ap.add_argument("--season", required=True)
    ap.add_argument("--pointer", help="published pointer file (default: the strikerapi working store's)")
    ap.add_argument("--timeout", type=float, default=900)
    ap.add_argument("--interval", type=float, default=30)
    args = ap.parse_args(argv)
    pointer = Path(args.pointer) if args.pointer else source_pointer_path(args.season, SOURCE_STRIKERAPI)
    try:
        ingested_at = expected_ingested_at(pointer)
    except ValueError as exc:
        print(f"[served] {exc}", file=sys.stderr)
        return 2
    ok = wait_until_served(args.url, args.season, ingested_at, timeout=args.timeout, interval=args.interval)
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
