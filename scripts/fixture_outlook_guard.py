#!/usr/bin/env python3
"""Guards for the /fixtures bundle PR (regenerate-fixture-outlook.yml).

Two small, stdlib-only checks the workflow calls, kept here so they can be
tested without running a workflow:

  diff-guard   Exit 0 only when EVERY file a PR touches is a bundle file
               (packages/fpl-ui/lib/data/fixture-outlook-*.json). The bundle PR
               is allowed to merge itself; a PR that carries anything else is
               not a bundle PR and must wait for a person.

  staleness    Print one line per problem when the board is going stale:
                 * the bot PR has been open for 48 h or more, or
                 * main's bundle `gameweeks_played` is 2 or more behind the
                   gameweeks the live league has finished.
               Exit 0 always (the workflow decides what to do with the output);
               no output means fresh. This runs even when the regeneration
               itself succeeded, because that is how the bundle sat stale for
               six weeks: every run was green and nobody merged the PR.
"""
from __future__ import annotations

import argparse
import fnmatch
import json
import sys
from datetime import datetime, timezone

BUNDLE_PATTERN = "packages/fpl-ui/lib/data/fixture-outlook-*.json"
PR_MAX_AGE_HOURS = 48
MAX_GW_BEHIND = 2


def disallowed_files(files: list[str]) -> list[str]:
    """Files outside the bundle pattern. An empty PR is also not a bundle PR."""
    # fnmatch's "*" also matches "/", so require the directory part to be exact.
    prefix = BUNDLE_PATTERN.rsplit("/", 1)[0] + "/"

    def ok(path: str) -> bool:
        return (
            path.startswith(prefix)
            and "/" not in path[len(prefix):]
            and fnmatch.fnmatchcase(path, BUNDLE_PATTERN)
        )

    bad = [f for f in files if not ok(f)]
    return bad if files else ["(no files)"]


def staleness_findings(
    *,
    pr_opened_at: str | None,
    bundle_played: int | None,
    live_finished: int | None,
    now: datetime,
) -> list[str]:
    findings: list[str] = []
    if pr_opened_at:
        opened = datetime.fromisoformat(pr_opened_at.replace("Z", "+00:00"))
        age_h = (now - opened).total_seconds() / 3600
        if age_h >= PR_MAX_AGE_HOURS:
            findings.append(
                f"The bundle PR has been open for {age_h:.0f} h (limit {PR_MAX_AGE_HOURS} h). "
                "Merging it is the only thing that refreshes the board."
            )
    if bundle_played is None or live_finished is None:
        findings.append(
            "Could not compare the bundle with the live league "
            f"(bundle gameweeks_played={bundle_played}, live finished={live_finished})."
        )
    elif live_finished - bundle_played >= MAX_GW_BEHIND:
        findings.append(
            f"main's bundle has gameweeks_played={bundle_played} but the live league has "
            f"finished {live_finished} ({live_finished - bundle_played} behind; "
            f"{MAX_GW_BEHIND} or more raises this alert)."
        )
    return findings


def _bundle_played(path: str) -> int | None:
    try:
        with open(path, encoding="utf-8") as fh:
            value = json.load(fh).get("generation", {}).get("gameweeks_played")
        return int(value) if value is not None else None
    except (OSError, ValueError, TypeError):
        return None


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="cmd", required=True)

    d = sub.add_parser("diff-guard")
    d.add_argument("files", nargs="*", help="paths the PR touches (one per arg)")

    s = sub.add_parser("staleness")
    s.add_argument("--pr-opened-at", default="", help="ISO time the open bot PR was created; blank = none open")
    s.add_argument("--bundle", required=True, help="main's bundle JSON")
    s.add_argument("--live-finished", type=int, default=None)

    args = parser.parse_args(argv)
    if args.cmd == "diff-guard":
        bad = disallowed_files(args.files)
        if bad:
            print("PR touches files outside the bundle pattern:")
            for f in bad:
                print(f"  - {f}")
            return 1
        print("diff guard OK: bundle files only")
        return 0

    for line in staleness_findings(
        pr_opened_at=args.pr_opened_at or None,
        bundle_played=_bundle_played(args.bundle),
        live_finished=args.live_finished,
        now=datetime.now(timezone.utc),
    ):
        print(line)
    return 0


if __name__ == "__main__":
    sys.exit(main())
