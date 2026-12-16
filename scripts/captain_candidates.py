"""Weekly captain-candidates table for the Bendito Fantasy captain poll.

NO LLM. Builds the same captain context the backend builds at startup
(``fpl_pipeline.assemble_captain_context``: live bootstrap-static + all
fixtures -> ``team_fixtures``) and runs the same deterministic tool the
chatbot answers "candidatos a capitán" with: ``rank_captain_candidates``
with no caller list, i.e. the derived bootstrap pool, top 12.

The target is the NEXT gameweek (the next deadline), passed explicitly, so a
Monday run never scores a gameweek whose bonus is still being confirmed.

Writes ``captain-candidates/latest.json`` and ``captain-candidates/latest.md``
(plus a copy per gameweek). The workflow ``captain-candidates.yml`` pushes
them to the machine-owned branch ``bot/captain-candidates``; nothing touches
main.

Usage:
    python scripts/captain_candidates.py                 # live FPL API
    python scripts/captain_candidates.py --bootstrap-file snap.json --gameweek 5
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import sys
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[1]
for _p in sorted((REPO_ROOT / "packages").iterdir()):
    if _p.is_dir() and str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

from fpl_tool_runner import run_tool  # noqa: E402

TOP_N_TABLE = 6


def _now() -> dt.datetime:
    return dt.datetime.now(dt.timezone.utc)


def _parse(ts: str | None) -> dt.datetime | None:
    if not ts:
        return None
    return dt.datetime.fromisoformat(ts.replace("Z", "+00:00"))


def next_event(bootstrap: dict[str, Any]) -> dict[str, Any] | None:
    """First event whose deadline is still ahead (falls back to is_next)."""
    now = _now()
    for ev in bootstrap.get("events", []):
        dl = _parse(ev.get("deadline_time"))
        if dl is not None and dl > now and not ev.get("finished"):
            return ev
    return next((ev for ev in bootstrap.get("events", []) if ev.get("is_next")), None)


def load_bootstrap(path: str | None) -> dict[str, Any]:
    if path:
        return json.loads(Path(path).read_text(encoding="utf-8"))
    from fpl_pipeline import assemble_captain_context

    return assemble_captain_context()["bootstrap"]


def build(bootstrap: dict[str, Any], gameweek: int | None) -> dict[str, Any]:
    events = {int(e["id"]): e for e in bootstrap.get("events", [])}
    if gameweek is None:
        ev = next_event(bootstrap)
        if ev is None:
            raise SystemExit("No upcoming gameweek in bootstrap (season over?)")
        gameweek = int(ev["id"])
    ev = events.get(gameweek, {})

    out = run_tool("rank_captain_candidates", {"gameweek": gameweek}, bootstrap)
    if out.get("status") != "ok":
        raise SystemExit(f"rank_captain_candidates failed: {json.dumps(out)[:500]}")

    teams = {int(t["id"]): t for t in bootstrap.get("teams", [])}
    elements = {int(e["id"]): e for e in bootstrap.get("elements", [])}
    team_fixtures = bootstrap.get("team_fixtures") or {}

    def fixtures_for(team_id: int) -> list[dict[str, Any]]:
        rows = team_fixtures.get(team_id) or team_fixtures.get(str(team_id)) or []
        res = []
        for f in rows:
            if f.get("gameweek") != gameweek:
                continue
            opp = teams.get(int(f["opponent_team"]), {})
            res.append({
                "opponent": opp.get("short_name"),
                "opponent_name": opp.get("name"),
                "is_home": bool(f.get("is_home")),
                "difficulty": f.get("difficulty"),
                "kickoff_time": f.get("kickoff_time"),
            })
        return res

    def row(c: dict[str, Any]) -> dict[str, Any]:
        el = elements.get(int(c["player_id"]), {})
        team_id = int(el.get("team")) if el.get("team") is not None else None
        return {
            "rank": c.get("rank"),
            "player_id": c["player_id"],
            "web_name": c.get("web_name"),
            "name": c.get("name"),
            "team_short": c.get("team_short"),
            "position": c.get("position"),
            "fixtures": fixtures_for(team_id) if team_id else [],
            "form": float(el.get("form") or 0),
            "selected_by_percent": float(el.get("selected_by_percent") or 0),
            "points_per_game": float(el.get("points_per_game") or 0),
            "captain_score": c.get("captain_score"),
            "tier": c.get("tier"),
            "score_inputs": c.get("score_inputs"),
            "status": el.get("status"),
            "news": el.get("news") or "",
        }

    ranked = [row(c) for c in out.get("ranked_candidates", []) if c.get("status", "ok") == "ok" and c.get("player_id")]
    held_count = len([c for c in out.get("held_back", []) if c.get("player_id")])

    kickoffs = sorted(
        k for k in (
            f.get("kickoff_time")
            for rows in team_fixtures.values()
            for f in rows
            if f.get("gameweek") == gameweek
        ) if k
    )
    return {
        "generated_at": _now().isoformat().replace("+00:00", "Z"),
        "gameweek": gameweek,
        "deadline_time": ev.get("deadline_time"),
        "first_kickoff_time": kickoffs[0] if kickoffs else None,
        "last_kickoff_time": kickoffs[-1] if kickoffs else None,
        "source": "rank_captain_candidates (derived pool, same tool as the chatbot)",
        "time_context": out.get("time_context"),
        "candidates": ranked,
        "held_back_count": held_count,
    }


def _fx(r: dict[str, Any]) -> str:
    parts = []
    for f in r["fixtures"]:
        venue = "local" if f["is_home"] else "visita"
        parts.append(f"vs {f['opponent']} {venue} ({f['difficulty']})")
    return " + ".join(parts) or "sin partido"


def to_markdown(data: dict[str, Any], top_n: int = TOP_N_TABLE) -> str:
    lines = [
        f"# Candidatos a capitán · Jornada {data['gameweek']}",
        "",
        f"Cierre FPL: {data['deadline_time']} · generado {data['generated_at']}",
        "",
        "| # | Jugador | Partido (dificultad) | Forma | Posesión | Score |",
        "|---|---|---|---|---|---|",
    ]
    for r in data["candidates"][:top_n]:
        lines.append(
            f"| {r['rank']} | {r['web_name']} ({r['team_short']}) | {_fx(r)} | "
            f"{r['form']:.1f} | {r['selected_by_percent']:.1f}% | {r['captain_score']} |"
        )
    rest = data["candidates"][top_n:]
    if rest:
        lines += ["", "Siguientes: " + ", ".join(f"{r['web_name']} ({r['team_short']})" for r in rest)]
    return "\n".join(lines) + "\n"


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--gameweek", type=int, default=None)
    ap.add_argument("--bootstrap-file", default=None, help="offline: bootstrap JSON that already carries team_fixtures")
    ap.add_argument("--out-dir", default=str(REPO_ROOT / "captain-candidates"))
    args = ap.parse_args(argv)

    data = build(load_bootstrap(args.bootstrap_file), args.gameweek)
    out = Path(args.out_dir)
    out.mkdir(parents=True, exist_ok=True)
    js = json.dumps(data, ensure_ascii=False, indent=2) + "\n"
    md = to_markdown(data)
    for stem in ("latest", f"gw-{data['gameweek']:02d}"):
        (out / f"{stem}.json").write_text(js, encoding="utf-8")
        (out / f"{stem}.md").write_text(md, encoding="utf-8")
    print(md)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
