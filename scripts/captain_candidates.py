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

from fpl_tool_contract.scoring_core import captain_pool_elements  # noqa: E402
from fpl_tool_runner import run_tool  # noqa: E402

TOP_N_TABLE = 6
#: FPL element_type of the players the poll offers: midfielders and forwards. The chatbot tool does not filter by
#: position on purpose (anyone can be captained); the poll does, because it is about the real captain choices.
POLL_ELEMENT_TYPES = (3, 4)
#: Of the table's rows, how many are filled by score alone; the rest go to the most-owned players of the pool.
SCORE_SLOTS = 4
#: Only the best POOL_SIZE by score compete for the ownership slots, so a popular player with no case stays out.
POOL_SIZE = 12
#: Ownership (FPL selected_by_percent) from which a player keeps the poll "in the conversation".
CONVERSATION_MIN_OWNERSHIP = 30.0
#: A flagged player below this chance of playing is not offered as a captain; above it he stays with a marker.
MIN_CHANCE_TO_OFFER = 75
#: Flagged players owned by at least this share are listed under the table even when they are not candidates.
RELEVANT_OWNERSHIP = 5.0
MAX_UNAVAILABLE_LISTED = 10
#: Inside this window the file asks for a last look at the injury news before the poll goes out.
STALE_WARNING_HOURS = 48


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


def availability(el: dict[str, Any]) -> dict[str, Any]:
    """FPL's own word on whether the player will be on the pitch: ``ok``, ``doubt`` or ``out``.

    ``chance`` is FPL's chance of playing next round (None when FPL gives none). Injured (i), suspended (s),
    unavailable (u) and not-in-squad (n) players are out; so is anyone FPL gives a 0 % chance.
    """
    status = el.get("status") or "a"
    chance = el.get("chance_of_playing_next_round")
    chance = int(chance) if chance is not None else None
    news = (el.get("news") or "").strip()
    if status in ("i", "s", "u", "n") or chance == 0:
        state = "out"
    elif status != "a" or (chance is not None and chance < 100):
        state = "doubt"
    else:
        state = "ok"
    return {"state": state, "chance": chance, "status": status, "news": news}


def _availability_label(av: dict[str, Any]) -> str:
    if av["state"] == "ok":
        return "ok"
    if av["state"] == "out":
        return "suspendido" if av["status"] == "s" else "fuera"
    return f"duda {av['chance']}%" if av["chance"] is not None else "duda"


def offered(av: dict[str, Any], tier: str | None = None) -> bool:
    """Whether the player can be put in a poll as a captain option.

    A caller-provided list is never split into ``held_back``, so the tool's "avoid" tier (minutes risk) is
    applied here: such a player is not offered.
    """
    if tier == "avoid" or av["state"] == "out":
        return False
    return av["state"] == "ok" or (av["chance"] is not None and av["chance"] >= MIN_CHANCE_TO_OFFER)


def pick_table(candidates: list[dict[str, Any]], top_n: int = TOP_N_TABLE) -> list[dict[str, Any]]:
    """The poll's rows: ``SCORE_SLOTS`` by score, the rest by ownership, then by score if ownership runs short.

    Ownership slots go to players of the best ``POOL_SIZE`` by score who are owned by at least
    ``CONVERSATION_MIN_OWNERSHIP`` %. Each row says why it is there (``score`` or ``posesión``). No weights: a
    blend of score and ownership would need coefficients nobody has calibrated.
    """
    pool = candidates[:POOL_SIZE]
    chosen = [{**r, "pick_reason": "score"} for r in pool[:min(SCORE_SLOTS, top_n)]]
    taken = {r["player_id"] for r in chosen}
    popular = sorted(
        (r for r in pool if r["player_id"] not in taken and r["selected_by_percent"] >= CONVERSATION_MIN_OWNERSHIP),
        key=lambda r: -r["selected_by_percent"],
    )
    for r in popular[: top_n - len(chosen)]:
        chosen.append({**r, "pick_reason": "posesión"})
        taken.add(r["player_id"])
    for r in pool:
        if len(chosen) >= top_n:
            break
        if r["player_id"] not in taken:
            chosen.append({**r, "pick_reason": "score"})
            taken.add(r["player_id"])
    return chosen


def unavailable_relevant(bootstrap: dict[str, Any]) -> list[dict[str, Any]]:
    """Owned players FPL flags (out or in doubt), whether or not they made the ranking, most owned first."""
    teams = {int(t["id"]): t for t in bootstrap.get("teams", [])}
    found = []
    for el in bootstrap.get("elements", []):
        own = float(el.get("selected_by_percent") or 0)
        av = availability(el)
        if own < RELEVANT_OWNERSHIP or av["state"] == "ok":
            continue
        found.append({
            "player_id": el["id"], "web_name": el.get("web_name"),
            "team_short": (teams.get(int(el["team"])) or {}).get("short_name"),
            "selected_by_percent": own, "availability": av,
        })
    found.sort(key=lambda r: -r["selected_by_percent"])
    return found[:MAX_UNAVAILABLE_LISTED]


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

    # An explicit list is ranked whole (the derived pool is cut to its best 12 across all positions before we could
    # filter it), so the poll's midfielders and forwards are chosen here from the same eligible pool.
    pool = [{"query": int(el["id"])} for el in captain_pool_elements(bootstrap)
            if el.get("element_type") in POLL_ELEMENT_TYPES]
    out = run_tool("rank_captain_candidates", {"gameweek": gameweek, "candidates": pool}, bootstrap)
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
            "availability": availability(el),
        }

    scored = [row(c) for c in out.get("ranked_candidates", []) if c.get("status", "ok") == "ok" and c.get("player_id")]
    # Not offered as captains: out, or doubtful below MIN_CHANCE_TO_OFFER. They stay visible under "Bajas".
    ranked = [r for r in scored if offered(r["availability"], r.get("tier"))]
    for i, r in enumerate(ranked, start=1):
        r["rank"] = i
    # Only the ones people could ask about: the explicit pool holds every fringe player of the league.
    not_offered = [r for r in scored if not offered(r["availability"], r.get("tier"))
                   and r["selected_by_percent"] >= RELEVANT_OWNERSHIP]
    held_count = len([c for c in out.get("held_back", []) if c.get("player_id")])

    kickoffs = sorted(
        k for k in (
            f.get("kickoff_time")
            for rows in team_fixtures.values()
            for f in rows
            if f.get("gameweek") == gameweek
        ) if k
    )
    now = _now()
    deadline = _parse(ev.get("deadline_time"))
    hours_to_deadline = round((deadline - now).total_seconds() / 3600, 1) if deadline else None
    return {
        "generated_at": now.isoformat().replace("+00:00", "Z"),
        "gameweek": gameweek,
        "deadline_time": ev.get("deadline_time"),
        "hours_to_deadline": hours_to_deadline,
        "first_kickoff_time": kickoffs[0] if kickoffs else None,
        "last_kickoff_time": kickoffs[-1] if kickoffs else None,
        "source": "rank_captain_candidates (derived pool, same tool as the chatbot)",
        "time_context": out.get("time_context"),
        "table": pick_table(ranked),
        "candidates": ranked[:POOL_SIZE],
        "not_offered": [{k: r[k] for k in ("player_id", "web_name", "team_short", "position", "selected_by_percent", "captain_score", "availability", "tier")} for r in not_offered],
        "unavailable": unavailable_relevant(bootstrap),
        "held_back_count": held_count,
    }


def _fx(r: dict[str, Any]) -> str:
    parts = []
    for f in r["fixtures"]:
        venue = "local" if f["is_home"] else "visita"
        parts.append(f"vs {f['opponent']} {venue} ({f['difficulty']})")
    return " + ".join(parts) or "sin partido"


def _not_offered_reason(r: dict[str, Any]) -> str:
    av = r["availability"]
    return "riesgo de minutos" if offered(av) else _availability_label(av)


def _unavailable_line(r: dict[str, Any]) -> str:
    av = r["availability"]
    note = f": {av['news']}" if av["news"] else ""
    return f"- {r['web_name']} ({r['team_short']}) {r['selected_by_percent']:.1f}% · {_availability_label(av)}{note}"


def to_markdown(data: dict[str, Any], top_n: int = TOP_N_TABLE) -> str:
    lines = [
        f"# Candidatos a capitán · Jornada {data['gameweek']}",
        "",
        f"Cierre FPL: {data['deadline_time']} · generado {data['generated_at']}",
    ]
    hours = data.get("hours_to_deadline")
    if hours is not None and hours < STALE_WARNING_HOURS:
        lines += ["", f"Cierre en {hours:.0f} h: revisar bajas y dudas antes de publicar la encuesta."]
    lines += [
        "",
        "| # | Jugador | Partido (dificultad) | Forma | Posesión | Score | Estado | Motivo |",
        "|---|---|---|---|---|---|---|---|",
    ]
    for r in data["table"][:top_n]:
        lines.append(
            f"| {r['rank']} | {r['web_name']} ({r['team_short']}) | {_fx(r)} | "
            f"{r['form']:.1f} | {r['selected_by_percent']:.1f}% | {r['captain_score']} | "
            f"{_availability_label(r['availability'])} | {r['pick_reason']} |"
        )
    lines += [
        "",
        f"Motivo: {SCORE_SLOTS} filas por score; las demás por posesión (FPL, no el % real de capitanía) "
        f"entre los {POOL_SIZE} mejores por score con al menos {CONVERSATION_MIN_OWNERSHIP:.0f}%.",
    ]
    shown = {r["player_id"] for r in data["table"][:top_n]}
    rest = [r for r in data["candidates"] if r["player_id"] not in shown]
    if rest:
        lines += ["", "Siguientes: " + ", ".join(f"{r['web_name']} ({r['team_short']})" for r in rest)]
    if data.get("not_offered"):
        lines += ["", f"No se ofrecen (fuera, con menos de {MIN_CHANCE_TO_OFFER} % de jugar o riesgo de minutos alto): " + ", ".join(
            f"{r['web_name']} ({r['team_short']}, {_not_offered_reason(r)})" for r in data["not_offered"])]
    if data.get("unavailable"):
        lines += ["", f"Bajas y dudas de jugadores con al menos {RELEVANT_OWNERSHIP:.0f}% de posesión:"]
        lines += [_unavailable_line(r) for r in data["unavailable"]]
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
