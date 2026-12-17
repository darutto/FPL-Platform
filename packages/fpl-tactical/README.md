# fpl-tactical

Owned tactical (zonal shot-event) data store: Understat shot events →
normalized parquet → R2, feeding the zonal-weakness engine in
`fpl-grounded-assistant` (`zonal_weakness.py` + the `get_zonal_weakness` /
`get_zonal_opportunity` orchestrator tools).

## Quick start

```bash
pip install -r requirements.txt          # soccerdata + pandas + pyarrow
python -m fpl_tactical.cli ingest --season 2025-2026   # full-league pull (~380 matches)
python -m fpl_tactical.cli verify --season 2025-2026   # row counts + provenance
python scripts/smoke_zonal.py                          # end-to-end: store → engine verdicts
```

Store layout (override root with `FPL_TACTICAL_ROOT`):

```
data/tactical/seasons/<season>/understat_shots.parquet
data/tactical/seasons/<season>/_tactical_latest.json    # provenance pointer
```

## R2 publish + weekly refresh

`.github/workflows/tactical-store-refresh.yml` runs Mondays 06:30 UTC
(offset from the FPL owned-store refresh) and on `workflow_dispatch`:
ingest → verify → `python -m fpl_tactical.publish publish`. R2 credentials
reuse the `OWNED_STORE_R2_*` secrets; objects land under a distinct
`tactical/<season>/` key segment. The serving side downloads with
`python -m fpl_tactical.publish sync` (fail-soft) — **soccerdata is a
weekly-workflow dependency only and must never ship to the server**.

## The signal is relative, never absolute

Central in-box zones dominate raw xGA for every team (league avg in-box
xGA/game 2025/26: left 0.079 · central 1.159 · right 0.081), so the engine
only reports **deviation from the league baseline per zone**. Penalties are
excluded from zonal aggregation (re-labelled at ingest behind a signature
guard — see DECISIONS.md) and reported separately as context.

## Finish-zone vs buildup-flank caveat

Understat coordinates give the **zone of finish** — where conceded chances
are struck from — with lateral labels in the *attacker's* frame: "right"
means the flank you attack down (flank-mirror fix 2026-07-09: Understat `y`
grows toward the attacker's LEFT, so the low band y < 0.36 is the RIGHT
flank — pinned by known-flank players Saka/Salah/Bowen vs Mitoma). All
copy speaks this one frame ("ataca por la derecha"). This is
not buildup-flank attribution ("plays the right channel"); that needs
event/heatmap data — Tier-2 FotMob/Sofascore, tracked as Phase T3 in
`TACTICAL_ASSISTANT_ROADMAP.md`.

## Language discipline

All engine verdicts are Spanish and weakness/opportunity-framed only —
never buy/sell/captain advice. Advice framing stays owned by the
deterministic engines.

See `CONTRACT.md` for the schema and invariants, `DECISIONS.md` for the
T1a data-source decision and its caveats.

## StrikerAPI source (2026-27)

Understat stopped answering on 2026-11-02, so 2026-27 shots come from StrikerAPI.
One season is one source; the Understat objects on R2 stay untouched as a backup.

- `strikerapi-load` (once, explicit, 202 credits) and `strikerapi-sync` (daily, only what is due: finished,
  at least 36 h past full time, not stored; nothing due = no call, no credits; default ceiling 130).
- Sync routes: the matches still to pay are bought all one way, the cheaper: by match (10 each) or by club
  (10 each, both clubs of every match: a team response holds only that team's own shots). A tie goes by
  match; 40 matches over 20 clubs is 202 by team against 402 by match, so a 202 run needs `--max-credits`
  above the default 130. Team responses are kept as `teamsync_<CODE>_<n>` (never the first load's
  `team_<CODE>`); a later run probes n upwards and reuses the newest, which serves a match only if it was
  fetched at or after the match was due and shows it. A match a fresh file does not show is paid by game id,
  inside the same ceiling and credit check. Both routes store the same rows; stored matches are untouched.
- `strikerapi-sync --dry-run` prints the due matches per gameweek, the route, the estimated credits and what
  is already kept. It makes no request to the shot source and writes nothing (the public FPL API is read);
  the workflow offers it as the `dry_run` input of a manual sync.
- Never pay twice: each paid response is kept verbatim before it is read (`seasons/<season>/strikerapi/raw/`
  and, in CI, R2 `tactical/<season>/strikerapi/raw/`, private; publish and serving never touch it). A kept
  match is never fetched again, so a failed check costs nothing on later runs. To force one refetch on
  purpose, delete that `<game_id>.json` in both places.
- Go-live order: secret `STRIKERAPI_KEY`; manual workflow run, mode `first-load`; compare on the local
  stack; set the repository variable `TACTICAL_SHOTS_SOURCE=strikerapi` (until then the schedule only
  leaves a notice); Railway `TACTICAL_SHOTS_SOURCE=strikerapi`. If more matches are due by then than the
  sync ceiling covers, run one manual sync with a higher `max_credits`.
- The card's 15 % / 1 % levels are defaults carried over, not calibrated for this source (four clubs of
  data cannot); revisit after the first load of all 20 clubs.
- Working store: `seasons/<season>/strikerapi/` (never the serving files). R2: `tactical/<season>/strikerapi/`.
- Serving: `TACTICAL_SHOTS_SOURCE=strikerapi|understat` (default `understat`) decides which R2 pair
  `publish sync` copies to the serving files at startup. Switch or roll back = change the variable and restart.
- StrikerAPI has no situation field: penalties are labelled from its flag, every other shot has an unknown
  situation, and the zonal side then shows no set-piece/open-play origin.
- Frame: `x_store = 1 - x_api/2`, `y_store = 1 - y_api` (mirrored).
- `strikerapi-load` refuses, before spending, a backup of another season or of this source, and a run with
  no FPL match finished and due. "Finished" is FPL's `finished`; `finished_provisional` stays true after a
  result is final.
- `strikerapi-load --dry-run` runs the first load's checks on kept responses only: no source or FPL request,
  nothing uploaded or stored (with R2 configured it downloads the kept files from there, never a local copy).
  `--fpl-dir` is a folder with FPL's `bootstrap-static.json` and `fixtures.json`. It refuses (exit 3),
  naming them, if a response is not kept; exit 1 if a check fails. `--derive-schedule` stands in for a
  missing `list_games` using the team files and FPL fixtures (home/away then come from FPL, unchecked).

      python -m fpl_tactical.cli strikerapi-load --season 2026-2027 --dry-run --require-r2 \
          --fpl-dir <dir> --backup-parquet <understat_shots.parquet> [--derive-schedule]
- The per-sync flank canary pools only matches no verdict has covered (`flank_pending_matches` in the
  pointer): under 40 known-flank shots it says `not_checked`, and those matches publish unverified.
- A failed check (goals vs FPL, coverage, duplicates, ranges, flank canaries) publishes nothing; the daily
  workflow then opens or refreshes one issue, "shot source down or changed".
- After a publish the daily workflow restarts the backend and runs `scripts/verify_served_shots.py`, which
  waits until `/healthz` reports the published `ingested_at`. If that fails, the same issue says the data is
  published but not served.
