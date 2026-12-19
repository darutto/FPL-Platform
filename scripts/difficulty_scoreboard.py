"""Match-up difficulty scoreboard: our attack/defence colours against FPL's FDR.

For each of the next three gameweeks it saves, before the FPL deadline, a 1-5
colour per club for attackers and for defenders, plus FPL's own FDR. After the
matches it scores both. A saved gameweek may be refreshed until its deadline and
is never touched afterwards.

Public FPL API only. Run by .github/workflows/difficulty-scoreboard.yml.

    python scripts/difficulty_scoreboard.py --out difficulty-scoreboard
"""
from __future__ import annotations

import argparse
import json
import time
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

import numpy as np

API = "https://fantasy.premierleague.com/api/"
START = Path(__file__).with_name("difficulty_start_2026_27.json")
SEASON = "2026/27"
N = 20
GOALS_SHARE = 0.2      # input = 20 % goals + 80 % xG
PENALTY = 20.0         # pull towards the starting ratings, in expected goals
PUSH = 0.1             # weight of the last three matches against expectation
WEEKS_AHEAD = 3
_Q = np.linalg.qr(np.column_stack([np.ones(N), np.eye(N)[:, : N - 1]]))[0][:, 1:]
BASIS = np.block([[_Q, np.zeros_like(_Q)], [np.zeros_like(_Q), _Q]])  # zero-mean ratings


def when(text: str) -> datetime:
    return datetime.fromisoformat(text.replace("Z", "+00:00"))


# ------------------------------------------------------------------- data --

def fetch(path: str):
    for attempt in range(4):
        try:
            request = urllib.request.Request(API + path, headers={"User-Agent": "Mozilla/5.0"})
            with urllib.request.urlopen(request, timeout=40) as response:
                return json.load(response)
        except (OSError, ValueError):
            if attempt == 3:
                raise
            time.sleep(15 * (attempt + 1))


def add_xg(fixtures: list[dict], live: dict[int, dict], team_of: dict[int, int]) -> None:
    """Add team xG (xg_h, xg_a) to each finished fixture, or None when it can't be known.

    FPL gives one xG total per player and gameweek, so both matches of a double
    gameweek are left without xG rather than guessed.
    """
    sides = {f["id"]: (f["team_h"], f["team_a"]) for f in fixtures}
    total: dict[tuple[int, int], float] = {}
    double: set[int] = set()
    for payload in live.values():
        for e in payload["elements"]:
            played = [x["fixture"] for x in e["explain"]]
            if not e["stats"]["minutes"] or not played:
                continue
            if len(played) > 1:
                double.update(played)
                continue
            team = team_of.get(e["id"])
            if team in sides[played[0]]:  # skips players who have since changed club
                key = (played[0], team)
                total[key] = total.get(key, 0.0) + float(e["stats"]["expected_goals"])
    for f in fixtures:
        ok = f["finished"] and f["id"] not in double
        f["xg_h"] = total.get((f["id"], f["team_h"])) if ok else None
        f["xg_a"] = total.get((f["id"], f["team_a"])) if ok else None


# ----------------------------------------------------------------- rating --

def _fit(wy: np.ndarray, wm: np.ndarray, prior: np.ndarray, start: np.ndarray) -> np.ndarray:
    """Penalised quasi-Poisson fit of log creates (first 20) and log concedes (last 20)."""
    g0 = np.r_[wy.sum(1), wy.sum(0)]

    def value(b):
        x = BASIS @ b
        e = wm * np.exp(x[:N, None] + x[N:])
        return x, e, e.sum() - g0 @ x + PENALTY / 2 * ((x - prior) ** 2).sum()

    b = BASIS.T @ start
    x, e, f = value(b)
    for _ in range(60):
        grad = BASIS.T @ (np.r_[e.sum(1), e.sum(0)] - g0 + PENALTY * (x - prior))
        if np.abs(grad).max() < 1e-8:
            return x
        h = np.block([[np.diag(e.sum(1)), e], [e.T, np.diag(e.sum(0))]])
        step, size = np.linalg.solve(BASIS.T @ h @ BASIS + PENALTY * np.eye(2 * N - 2), grad), 1.0
        while True:
            nx, ne, nf = value(b - size * step)
            if nf <= f + 1e-9 * (1 + abs(f)) or size < 1e-9:
                break
            size /= 2
        b, x, e, f = b - size * step, nx, ne, nf
    raise RuntimeError("the rating fit did not converge")


def rate(fixtures: list[dict], clubs: list[str], start: dict) -> dict:
    """Walk the season day by day; every prediction uses earlier days only."""
    ix = {c: i for i, c in enumerate(clubs)}
    new = start["new_club"]
    pr = np.array([start["clubs"].get(c, new) for c in clubs]).T
    prior = (pr - pr.mean(1, keepdims=True)).ravel()
    m0 = np.array(start["home_away_average"])
    done = sorted((f for f in fixtures if f["finished"] and f["xg_h"] is not None and f["xg_a"] is not None), key=lambda f: (f["kickoff_time"], f["id"]))
    h, a = np.array([ix[f["h"]] for f in done], int), np.array([ix[f["a"]] for f in done], int)
    day = np.array([when(f["kickoff_time"]).date().toordinal() for f in done], int)
    goals = np.array([(f["team_h_score"], f["team_a_score"]) for f in done], float).reshape(-1, 2)
    y = GOALS_SHARE * goals + (1 - GOALS_SHARE) * np.array([(f["xg_h"], f["xg_a"]) for f in done], float).reshape(-1, 2)
    log: list[list[tuple]] = [[] for _ in range(N)]
    x = prior
    for d in [*np.unique(day), day.max() + 1 if len(day) else 1]:
        past = day < d
        n = past.sum()
        m, level = (y[past].sum(0) + 10 * m0) / (n + 10), 1.0
        if n:
            wy, wm = np.zeros((N, N)), np.zeros((N, N))
            np.add.at(wy, (h[past], a[past]), y[past, 0]); np.add.at(wy, (a[past], h[past]), y[past, 1])
            np.add.at(wm, (h[past], a[past]), m[0]); np.add.at(wm, (a[past], h[past]), m[1])
            for _ in range(2):
                x = _fit(wy, wm * level, prior, x)
                level *= wy.sum() / (wm * level * np.exp(x[:N, None] + x[N:])).sum()
        for q in np.flatnonzero(day == d):
            eh = level * m[0] * np.exp(x[h[q]] + x[N + a[q]])
            ea = level * m[1] * np.exp(x[a[q]] + x[N + h[q]])
            log[h[q]].append((y[q, 0], eh, y[q, 1], ea))
            log[a[q]].append((y[q, 1], ea, y[q, 0], eh))
    last = np.ones((N, 2))
    for i, rows in enumerate(log):
        if len(rows) >= 3:
            s = np.sum(rows[-3:], 0)
            last[i] = s[0] / s[1], s[2] / s[3]
    return dict(ix=ix, x=x, m=m, level=level, last=last, matches=len(done))


def expected(r: dict, club: str, opponent: str, home: bool) -> float:
    """Expected goals for `club`, relative to the league average (1.00)."""
    i, j = r["ix"][club], r["ix"][opponent]
    push = (1 + PUSH * (r["last"][i, 0] - 1)) * (1 + PUSH * (r["last"][j, 1] - 1))
    return float(r["level"] * r["m"][0 if home else 1] * np.exp(r["x"][i] + r["x"][N + j]) * push / r["m"].mean())


def attack_colour(v: float) -> int:
    return 1 + int(np.digitize(-v, [-1.30, -1.10, -0.90, -0.75]))


def defence_colour(v: float) -> int:
    return 1 + int(np.digitize(v, [0.75, 0.90, 1.10, 1.30]))


def colours(fixtures: list[dict], r: dict, gameweek: int) -> list[dict]:
    rows = []
    for f in sorted((f for f in fixtures if f["event"] == gameweek and not f["finished"]), key=lambda f: (f["kickoff_time"], f["id"])):
        for club, opp, home, fdr in ((f["h"], f["a"], True, f["team_h_difficulty"]), (f["a"], f["h"], False, f["team_a_difficulty"])):
            rows.append(dict(gw=gameweek, club=club, opp=opp, home=home, attack=attack_colour(expected(r, club, opp, home)),
                             defence=defence_colour(expected(r, opp, club, not home)), fdr=fdr, kickoff=f["kickoff_time"]))
    return rows


# -------------------------------------------------------------- scoreboard --

def save(out: Path, fixtures: list[dict], deadlines: dict[int, datetime], r: dict, clock=lambda: datetime.now(timezone.utc)) -> list[int]:
    saved = []
    open_weeks = [g for g in sorted(deadlines) if deadlines[g] > clock()][:WEEKS_AHEAD]
    for g in open_weeks:
        rows, path = colours(fixtures, r, g), out / f"gw{g:02}.json"
        if not rows or clock() >= deadlines[g]:
            continue
        if path.exists() and json.loads(path.read_text(encoding="utf8"))["rows"] == rows:
            continue
        doc = dict(gameweek=g, made=clock().isoformat(timespec="seconds"), deadline=deadlines[g].isoformat(), matches_used=r["matches"], rows=rows)
        path.write_text(json.dumps(doc, indent=1) + "\n", encoding="utf8", newline="\n")
        saved.append(g)
    return saved


def results(out: Path, fixtures: list[dict]) -> list[dict]:
    by = {(f["event"], f["h"], f["a"]): f for f in fixtures if f["finished"]}
    rows = []
    for path in sorted(out.glob("gw*.json")):
        doc = json.loads(path.read_text(encoding="utf8"))
        if when(doc["made"]) >= when(doc["deadline"]):
            raise ValueError(f"{path.name} was saved after its deadline")
        for x in doc["rows"]:
            f = by.get((x["gw"], *((x["club"], x["opp"]) if x["home"] else (x["opp"], x["club"]))))
            if f:
                o, p = ("h", "a") if x["home"] else ("a", "h")
                rows.append(dict(x, goals=f[f"team_{o}_score"], clean=float(f[f"team_{p}_score"] == 0), xg=f[f"xg_{o}"], xg_against=f[f"xg_{p}"]))
    return rows


def _ranks(v: np.ndarray) -> np.ndarray:
    _, inv, n = np.unique(v, return_inverse=True, return_counts=True)
    return (np.cumsum(n) - (n - 1) / 2)[inv]


def tracking(rows: list[dict], colour: str, outcome: str, sign: int) -> float | None:
    """Rank correlation, signed so that higher means the colour matched what happened."""
    z = [(x[colour], x[outcome]) for x in rows if x[outcome] is not None]
    if len(z) < 2:
        return None
    a, b = (_ranks(np.array(v, float)) for v in zip(*z))
    return None if a.std() == 0 or b.std() == 0 else sign * float(np.corrcoef(a, b)[0, 1])


def report(rows: list[dict]) -> str:
    text = ["# Difficulty scoreboard", "", "Our attack/defence colours against FPL's FDR, both saved before each deadline.", ""]
    if not rows:
        return "\n".join(text + ["No saved gameweek has been played yet.", ""])
    weeks = sorted({x["gw"] for x in rows})
    text += [f"Gameweeks {weeks[0]}-{weeks[-1]}, {len(rows) // 2} matches. Higher means the colour matched what happened.", "", "| | ours | FDR |", "|---|---:|---:|"]
    for name, colour, outcome, sign in (("attack: xG created", "attack", "xg", -1), ("attack: goals", "attack", "goals", -1),
                                        ("defence: xG conceded", "defence", "xg_against", 1), ("defence: clean sheets", "defence", "clean", -1)):
        cells = [tracking(rows, c, outcome, sign) for c in (colour, "fdr")]
        text.append(f"| {name} | " + " | ".join("-" if v is None else f"{v:+.2f}" for v in cells) + " |")
    if len(rows) < 200:
        text += ["", "Fewer than 100 matches: too early to conclude anything."]
    return "\n".join(text + [""])


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--out", type=Path, required=True)
    out = parser.parse_args().out
    out.mkdir(parents=True, exist_ok=True)
    base, fixtures = fetch("bootstrap-static/"), fetch("fixtures/")
    deadlines = {e["id"]: when(e["deadline_time"]) for e in base["events"]}
    if f"{min(deadlines.values()).year}/{max(deadlines.values()).year % 100}" != SEASON:
        raise SystemExit(f"The starting ratings are for {SEASON}. Add new ones before the next season.")
    names = {t["id"]: t["short_name"] for t in base["teams"]}
    played = sorted({f["event"] for f in fixtures if f["finished"]})
    live = {}
    for g in played:
        live[g] = fetch(f"event/{g}/live/")
        time.sleep(0.5)
    add_xg(fixtures, live, {e["id"]: e["team"] for e in base["elements"]})
    for f in fixtures:
        f["h"], f["a"] = names[f["team_h"]], names[f["team_a"]]
    r = rate(fixtures, sorted(names.values()), json.loads(START.read_text(encoding="utf8")))
    if r["matches"] < 0.8 * sum(f["finished"] for f in fixtures):
        raise SystemExit("xG is missing for more than a fifth of the matches played: not saving anything.")
    saved = save(out, fixtures, deadlines, r)
    (out / "README.md").write_text(text := report(results(out, fixtures)), encoding="utf8", newline="\n")
    print(text)
    print(f"Saved or refreshed: {', '.join(f'GW{g}' for g in saved) or 'nothing new'} ({r['matches']} matches used).")


if __name__ == "__main__":
    main()
