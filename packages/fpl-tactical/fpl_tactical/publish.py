"""
fpl_tactical.publish
====================
R2 publish/sync for the tactical store, mirroring
``fpl_grounded_assistant.owned_store_sync`` conventions.

Reuses the same R2 env vars as the FPL owned store
(``OWNED_STORE_R2_ENDPOINT/BUCKET/ACCESS_KEY_ID/SECRET_ACCESS_KEY/PREFIX``)
but under a distinct ``tactical/`` key segment so tactical objects can never
collide with the FPL owned store:

    r2://<bucket>/<OWNED_STORE_R2_PREFIX><tactical/><season>/understat_shots.parquet
    r2://<bucket>/<OWNED_STORE_R2_PREFIX><tactical/><season>/_tactical_latest.json

CLI usage
---------
    python -m fpl_tactical.publish publish [--season SEASON]
        Upload the local tactical store to R2 (operator/workflow; loud on failure).

    python -m fpl_tactical.publish sync [--season SEASON]
        Download the tactical store from R2 (fail-soft; exit 0 if ok else 1).
        This is the serving-side delivery path: the server reads the parquet,
        it never installs soccerdata.
"""

from __future__ import annotations

import argparse
import json
import logging
import os
import sys
import time
import uuid
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path

from fpl_tactical.paths import (
    CURRENT_SEASON,
    SOURCE_STRIKERAPI,
    SOURCE_UNDERSTAT,
    SOURCES,
    latest_pointer_path,
    season_dir,
    shots_parquet_path,
    source_pointer_path,
    source_shots_path,
)

_LOGGER = logging.getLogger(__name__)

#: Startup-sync gate — tactical analogue of owned_store_sync's
#: OWNED_STORE_SYNC_ENABLED so the two syncs toggle independently.
#: Truthy = "1"/"true"/"yes" (case-insensitive, stripped). Default OFF.
ENV_TACTICAL_SYNC_ENABLED = "TACTICAL_STORE_SYNC_ENABLED"

#: Which source's objects the server copies into the serving paths. This one
#: variable is the switch (and the rollback): ``understat`` (default, the
#: pre-existing behaviour) or ``strikerapi``. Change it, restart, done; no
#: code change. See ``sync_tactical_store_from_r2``.
ENV_TACTICAL_SOURCE = "TACTICAL_SHOTS_SOURCE"

# Same env var names as owned_store_sync — one set of R2 credentials.
ENV_R2_ENDPOINT          = "OWNED_STORE_R2_ENDPOINT"
ENV_R2_BUCKET            = "OWNED_STORE_R2_BUCKET"
ENV_R2_ACCESS_KEY_ID     = "OWNED_STORE_R2_ACCESS_KEY_ID"
ENV_R2_SECRET_ACCESS_KEY = "OWNED_STORE_R2_SECRET_ACCESS_KEY"
ENV_R2_PREFIX            = "OWNED_STORE_R2_PREFIX"

#: Distinct key segment — keeps tactical objects out of the FPL owned store's
#: ``seasons/...`` namespace even when OWNED_STORE_R2_PREFIX is shared.
_TACTICAL_SEGMENT = "tactical/"


@dataclass(frozen=True)
class TacticalSyncResult:
    ok: bool
    season: str
    files_synced: int
    error: str | None
    source: str | None = None
    #: Per-key outcome of a conditional publish: {key: {"written": bool, "observed_equal": bool | None}}.
    detail: dict | None = None


#: Records the most recent sync/publish result, read by /healthz.
#: None until a sync runs (default-off).
_LAST_TACTICAL_SYNC_RESULT: "TacticalSyncResult | None" = None


def tactical_sync_enabled() -> bool:
    """Return True iff ``TACTICAL_STORE_SYNC_ENABLED`` is truthy.

    Truthy = "1"/"true"/"yes" (case-insensitive, stripped). Default OFF —
    mirrors ``owned_store_sync.sync_enabled()``.
    """
    raw = os.environ.get(ENV_TACTICAL_SYNC_ENABLED, "")
    return raw.strip().lower() in ("1", "true", "yes")


def get_last_tactical_sync_result() -> "TacticalSyncResult | None":
    """Return the most recent TacticalSyncResult, or None if no sync has run."""
    return _LAST_TACTICAL_SYNC_RESULT


def _r2_prefix() -> str:
    """Normalised base prefix: empty, or ending in exactly one trailing slash."""
    raw = (os.environ.get(ENV_R2_PREFIX, "") or "").strip().lstrip("/")
    if not raw:
        return ""
    return raw.rstrip("/") + "/"


def configured_source() -> str:
    """The source this server serves (``TACTICAL_SHOTS_SOURCE``, default understat)."""
    raw = (os.environ.get(ENV_TACTICAL_SOURCE, "") or "").strip().lower()
    return raw or SOURCE_UNDERSTAT


def _season_transfer_plan(season: str, source: str = SOURCE_UNDERSTAT, *, serving: bool = True) -> list[tuple[Path, str]]:
    """Return (local_path, r2_key) pairs — pointer first, then the parquet.

    R2 keeps one object pair per source. The Understat pair keeps its
    original keys (so it stays the untouched backup); StrikerAPI has its own
    ``strikerapi/`` folder. Locally, *serving* paths are what the zonal
    engine reads (any source lands there); the non-serving paths are an
    ingest's working store.
    """
    base = f"{_r2_prefix()}{_TACTICAL_SEGMENT}{season}"
    if source == SOURCE_UNDERSTAT:
        keys = (f"{base}/_tactical_latest.json", f"{base}/understat_shots.parquet")
        local = (latest_pointer_path(season), shots_parquet_path(season))
    elif source == SOURCE_STRIKERAPI:
        keys = (f"{base}/strikerapi/_tactical_latest.json", f"{base}/strikerapi/shots.parquet")
        local = (
            (latest_pointer_path(season), shots_parquet_path(season)) if serving
            else (source_pointer_path(season, source), source_shots_path(season, source))
        )
    else:
        raise ValueError(f"unknown shot source {source!r}; expected one of {SOURCES}")
    return [(local[0], keys[0]), (local[1], keys[1])]


def _make_r2_client():
    """Build a boto3 S3 client pointed at R2 (lazy boto3 import).

    Raises RuntimeError if any required env var is missing or boto3 is absent.
    """
    endpoint   = os.environ.get(ENV_R2_ENDPOINT, "").strip()
    bucket     = os.environ.get(ENV_R2_BUCKET, "").strip()
    access_key = os.environ.get(ENV_R2_ACCESS_KEY_ID, "").strip()
    secret_key = os.environ.get(ENV_R2_SECRET_ACCESS_KEY, "").strip()

    missing = [
        name for name, val in (
            (ENV_R2_ENDPOINT, endpoint),
            (ENV_R2_BUCKET, bucket),
            (ENV_R2_ACCESS_KEY_ID, access_key),
            (ENV_R2_SECRET_ACCESS_KEY, secret_key),
        )
        if not val
    ]
    if missing:
        raise RuntimeError(f"missing required R2 env vars: {', '.join(missing)}")

    try:
        import boto3  # noqa: PLC0415 — lazy so the module imports without it
    except ImportError as exc:
        raise RuntimeError(f"boto3 not available: {exc}") from exc

    return boto3.client(
        "s3",
        endpoint_url=endpoint,
        aws_access_key_id=access_key,
        aws_secret_access_key=secret_key,
        region_name="auto",  # R2 convention
    )


def calendar_location() -> tuple[object, str, str]:
    """(R2 client, bucket, base prefix) for the private European calendar object. Raises when R2 is not set."""
    client = _make_r2_client()
    return client, os.environ.get(ENV_R2_BUCKET, "").strip(), _r2_prefix()


def strikerapi_raw_location(season: str) -> tuple[object, str, str]:
    """(R2 client, bucket, key prefix) of the PRIVATE kept responses of *season*.

    Only the ingest reads or writes ``raw/``; publish and the server's sync
    move the pointer and parquet pair, nothing else. Raises when R2 is not
    configured.
    """
    client = _make_r2_client()
    bucket = os.environ.get(ENV_R2_BUCKET, "").strip()
    return client, bucket, f"{_r2_prefix()}{_TACTICAL_SEGMENT}{season}/strikerapi/raw/"


def _check_strikerapi_pair(pointer_path: Path, parquet_path: Path) -> None:
    """Raise RuntimeError unless the pair is a validated StrikerAPI store.

    The pointer must say source=strikerapi with validation ok, and the
    parquet must hold exactly the pointer's ``n_shots`` rows. Used before a
    publish (nothing unvalidated leaves) and before a sync replaces the
    serving files (a half-copied pair never replaces a good one).
    """
    import json

    import pandas as pd

    pointer = json.loads(pointer_path.read_text(encoding="utf-8"))
    if pointer.get("source") != SOURCE_STRIKERAPI:
        raise RuntimeError(f"pointer source is {pointer.get('source')!r}, expected {SOURCE_STRIKERAPI!r}")
    if (pointer.get("validation") or {}).get("status") != "ok":
        raise RuntimeError("pointer carries no passed validation")
    shots = pd.read_parquet(parquet_path)
    rows = len(shots)
    if rows != pointer.get("n_shots"):
        raise RuntimeError(f"parquet has {rows} rows, pointer says {pointer.get('n_shots')}")
    if "matches" in pointer:                          # the match manifest (strikerapi_manifest), when present
        from fpl_tactical.strikerapi_manifest import manifest_problems  # noqa: PLC0415

        problems = manifest_problems(pointer["matches"], rows)
        # Per match and side: a match stored twice or a shot lost shows here even when the totals still add up.
        home = shots[shots["is_home_shot"].astype(bool)].groupby("match_id").size()
        away = shots[~shots["is_home_shot"].astype(bool)].groupby("match_id").size()
        for e in pointer["matches"]:
            mid = int(e["match_id"])
            if (int(home.get(mid, 0)), int(away.get(mid, 0))) != (int(e["shots_home"]), int(e["shots_away"])):
                problems.append(f"match {mid} holds {int(home.get(mid, 0))}-{int(away.get(mid, 0))} shots, "
                                f"the manifest says {e['shots_home']}-{e['shots_away']}")
        if problems:
            raise RuntimeError("; ".join(problems))


#: How long a publish may hold the pair's lock. A publish moves ~70 KB, so this is generous; a holder that dies
#: blocks other writers for at most this long.
PUBLISH_LOCK_TTL_S = 600
_LOCK_NAME = "_publish.lock"
_PRECONDITION_CODES = frozenset({"PreconditionFailed", "412", "ConditionalRequestConflict", "409"})


class PublishRefused(RuntimeError):
    """The publish stopped before or while writing. ``report`` says, per key, what was written and observed.
    The message carries the exception class and key names only, never object content or credentials."""

    def __init__(self, message: str, report: dict | None = None) -> None:
        super().__init__(message)
        self.report = report or {}


def _now() -> float:
    return time.time()


def _error_code(exc: BaseException) -> str:
    response = getattr(exc, "response", None) or {}
    return str((response.get("Error") or {}).get("Code") or "")


def _is_precondition_failure(exc: BaseException) -> bool:
    response = getattr(exc, "response", None) or {}
    status = (response.get("ResponseMetadata") or {}).get("HTTPStatusCode")
    return _error_code(exc) in _PRECONDITION_CODES or status in (412, 409)


def _is_missing(exc: BaseException) -> bool:
    return _error_code(exc) in {"404", "NoSuchKey", "NotFound"}


def _etag(response: Mapping) -> str:
    return str(response.get("ETag", "")).strip('"')


def _head_etag(client, bucket: str, key: str) -> str | None:
    """The object's ETag, or None when it is absent. Any other failure becomes a ``PublishRefused`` carrying the
    exception class and the key only: botocore messages can hold the endpoint URL (and so the account id)."""
    try:
        return _etag(client.head_object(Bucket=bucket, Key=key))
    except Exception as exc:  # noqa: BLE001
        if _is_missing(exc):
            return None
        raise PublishRefused(f"{type(exc).__name__} reading metadata of key {key}") from None


def _read_object(client, bucket: str, key: str) -> bytes:
    """The object's bytes; a failure carries the exception class and the key only."""
    try:
        return client.get_object(Bucket=bucket, Key=key)["Body"].read()
    except Exception as exc:  # noqa: BLE001
        raise PublishRefused(f"{type(exc).__name__} reading key {key}") from None


def _conditional_put(client, bucket: str, key: str, body: bytes, etag: str | None) -> None:
    """put_object that replaces exactly *etag* (``If-Match``), or creates the key when it is absent
    (``If-None-Match: *``). R2 evaluates the condition in the same step as the write."""
    kwargs = {"Bucket": bucket, "Key": key, "Body": body}
    kwargs["IfMatch" if etag else "IfNoneMatch"] = etag or "*"
    client.put_object(**kwargs)


class _PairLock:
    """A lock over the strikerapi pointer/parquet pair, kept as one R2 object.

    Taken with ``If-None-Match: *`` (absent) or ``If-Match`` on the ETag of a released/expired lock, so exactly
    one writer wins. It is never deleted: release is a conditional write of a "released" body on OUR ETag, so a
    lock that was taken over after our TTL is never touched (R2 has no conditional DeleteObject).
    """

    def __init__(self, client, bucket: str, key: str) -> None:
        self.client, self.bucket, self.key = client, bucket, key
        self.owner = uuid.uuid4().hex
        self.expires_at = 0.0
        self.etag: str | None = None

    def _body(self, state: str) -> bytes:
        return json.dumps({"owner": self.owner, "state": state, "expires_at": self.expires_at}).encode("utf-8")

    def acquire(self) -> None:
        current = _head_etag(self.client, self.bucket, self.key)
        if current is not None:
            raw = _read_object(self.client, self.bucket, self.key)
            try:
                held = json.loads(raw)
                free = held.get("state") == "released" or float(held["expires_at"]) <= _now()
            except Exception:  # noqa: BLE001 -- an unreadable lock counts as held: fail closed
                free = False
            if not free:
                raise PublishRefused(f"lock held by another writer: {self.key}")
        self.expires_at = _now() + PUBLISH_LOCK_TTL_S
        try:
            _conditional_put(self.client, self.bucket, self.key, self._body("held"), current)
        except Exception as exc:  # noqa: BLE001
            if _is_precondition_failure(exc):
                raise PublishRefused(f"lock taken by another writer: {self.key}") from None
            raise PublishRefused(f"{type(exc).__name__} taking the lock: {self.key}") from None
        self.etag = _head_etag(self.client, self.bucket, self.key)

    def alive(self) -> bool:
        return self.etag is not None and _now() < self.expires_at

    def release(self) -> None:
        if self.etag is None:
            return
        try:
            self.expires_at = 0.0
            _conditional_put(self.client, self.bucket, self.key, self._body("released"), self.etag)
        except Exception as exc:  # noqa: BLE001 -- never raise from release; an unreleased lock just expires
            kind = "taken_over" if _is_precondition_failure(exc) else type(exc).__name__
            _LOGGER.warning("tactical_publish event=lock_not_released key=%s reason=%s", self.key, kind)
        self.etag = None


def _read_back(client, bucket: str, key: str, local_path: Path) -> bool:
    """True when the object in R2 holds exactly the bytes of the local file."""
    got = _read_object(client, bucket, key)
    return got == local_path.read_bytes()


def _publish_strikerapi_pair(
    client, bucket: str, season: str, plan: list[tuple[Path, str]], expected_etags: Mapping[str, str | None] | None,
) -> TacticalSyncResult:
    """Pointer then parquet, each with a precondition, under the pair lock, then a read-back of both.

    Stops at the first refused or failed write and reports per key; never retries, never overwrites a key that
    changed after its ETag was checked. Not a certificate that the pair is atomic: a writer that bypasses this
    function is not stopped.
    """
    lock = _PairLock(client, bucket, plan[0][1].rsplit("/", 1)[0] + "/" + _LOCK_NAME)
    report = {key: {"written": False, "observed_equal": None} for _, key in plan}
    lock.acquire()                                     # fails closed: PublishRefused, nothing written
    try:
        seen = {key: _head_etag(client, bucket, key) for _, key in plan}
        expected = dict(seen) if expected_etags is None else {
            key: (None if expected_etags.get(key) is None else str(expected_etags[key]).strip('"')) for _, key in plan}
        for _, key in plan:
            if seen[key] != expected[key]:
                raise PublishRefused(f"PreconditionFailed on key {key}: it changed since the check; "
                                     "nothing written", report)
        for local_path, key in plan:
            if not lock.alive():
                raise PublishRefused(f"lock expired before writing key {key}; {_written(report)}", report)
            try:
                _conditional_put(client, bucket, key, local_path.read_bytes(), expected[key])
            except Exception as exc:  # noqa: BLE001
                what = "PreconditionFailed" if _is_precondition_failure(exc) else type(exc).__name__
                raise PublishRefused(f"{what} on key {key}; {_written(report)}", report) from None
            report[key]["written"] = True
            _LOGGER.warning("tactical_publish event=upload_ok season=%s key=%s", season, key)
        for local_path, key in plan:
            try:
                report[key]["observed_equal"] = _read_back(client, bucket, key, local_path)
            except PublishRefused as exc:                  # already sanitised: class and key only
                raise PublishRefused(str(exc), report) from None
            except Exception as exc:  # noqa: BLE001
                raise PublishRefused(f"{type(exc).__name__} reading back key {key}", report) from None
        bad = [key for _, key in plan if not report[key]["observed_equal"]]
        if bad:
            raise PublishRefused(f"read-back differs on key {', '.join(bad)}", report)
    finally:
        lock.release()
    return TacticalSyncResult(ok=True, season=season, files_synced=len(plan), error=None,
                              source=SOURCE_STRIKERAPI, detail=report)


def _written(report: dict) -> str:
    done = [key for key, state in report.items() if state["written"]]
    return ("written: " + ", ".join(done)) if done else "nothing written"


def publish_tactical_store_to_r2(
    season: str = CURRENT_SEASON, source: str = SOURCE_UNDERSTAT,
    expected_etags: Mapping[str, str | None] | None = None,
) -> TacticalSyncResult:
    """Upload the local tactical store to R2. Loud on failure (operator path).

    Both files are mandatory — a parquet without its provenance pointer (or
    vice versa) is not a valid publish. StrikerAPI publishes only a validated
    working store, to its own ``strikerapi/`` keys; the Understat objects are
    never touched by it.

    StrikerAPI is written under a lock shared by every writer of the pair, each key with a precondition
    (``expected_etags``: R2 key -> the ETag the caller saw, None for an absent key; read once under the lock
    when not given), then read back. A refused write raises ``PublishRefused`` with a per-key ``report``.
    """
    global _LAST_TACTICAL_SYNC_RESULT
    client = _make_r2_client()
    bucket = os.environ.get(ENV_R2_BUCKET, "").strip()
    plan = _season_transfer_plan(season, source, serving=False)

    for local_path, _ in plan:
        if not local_path.exists():
            raise RuntimeError(f"tactical store file missing locally: {local_path}")
    if source == SOURCE_STRIKERAPI:
        _check_strikerapi_pair(plan[0][0], plan[1][0])
        result = _publish_strikerapi_pair(client, bucket, season, plan, expected_etags)
        _LAST_TACTICAL_SYNC_RESULT = result
        return result

    for local_path, r2_key in plan:
        client.upload_file(str(local_path), bucket, r2_key)
        _LOGGER.warning(
            "tactical_publish event=upload_ok season=%s key=%s", season, r2_key
        )
    result = TacticalSyncResult(ok=True, season=season, files_synced=len(plan), error=None)
    _LAST_TACTICAL_SYNC_RESULT = result
    return result


def fetch_working_store_from_r2(season: str, source: str = SOURCE_STRIKERAPI) -> int:
    """Restore a source's WORKING store from R2 (a CI runner starts empty).

    Not the serving paths. Returns the number of files fetched; fewer than 2
    means R2 holds no complete store for that source yet (the first load has
    not happened).
    """
    client = _make_r2_client()
    bucket = os.environ.get(ENV_R2_BUCKET, "").strip()
    n = 0
    for local, key in _season_transfer_plan(season, source, serving=False):
        local.parent.mkdir(parents=True, exist_ok=True)
        try:
            client.download_file(bucket, key, str(local))
            n += 1
        except Exception as exc:  # noqa: BLE001
            _LOGGER.warning("tactical_fetch event=file_missing key=%s err=%s", key, exc)
    return n


def sync_tactical_store_from_r2(season: str = CURRENT_SEASON) -> TacticalSyncResult:
    """Download the tactical store from R2 into the serving paths. FAIL-SOFT.

    Which source is copied is decided by ``TACTICAL_SHOTS_SOURCE`` (default
    ``understat``), so the switch to StrikerAPI and the rollback are an env
    change plus a restart. The read path is: R2 object pair of the chosen
    source -> serving ``understat_shots.parquet`` + ``_tactical_latest.json``
    -> the zonal engine. For StrikerAPI the pair is downloaded to a temp
    folder and checked (pointer says strikerapi + validation ok, row count =
    ``n_shots``) before it replaces the serving files; on any failure the
    files already on the volume are left exactly as they were, and the stamp
    keeps describing them honestly (it reads the pointer on disk).

    Never raises — the zonal engine degrades to ``missing_context`` when the
    store is absent, so a failed sync must not take the server down.
    """
    source = SOURCE_UNDERSTAT
    try:
        source = configured_source()
        if source not in SOURCES:
            raise ValueError(f"{ENV_TACTICAL_SOURCE}={source!r} is not one of {SOURCES}")
        client = _make_r2_client()
        bucket = os.environ.get(ENV_R2_BUCKET, "").strip()
        plan = _season_transfer_plan(season, source)
        season_dir(season).mkdir(parents=True, exist_ok=True)

        if source == SOURCE_STRIKERAPI:
            import tempfile

            with tempfile.TemporaryDirectory(dir=season_dir(season)) as tmp:
                staged = [(Path(tmp) / local.name, key, local) for local, key in plan]
                for tmp_path, r2_key, _ in staged:
                    client.download_file(bucket, r2_key, str(tmp_path))
                _check_strikerapi_pair(staged[0][0], staged[1][0])
                for tmp_path, _, local in staged:
                    os.replace(str(tmp_path), str(local))
            result = TacticalSyncResult(ok=True, season=season, files_synced=len(plan), error=None, source=source)
        else:
            missing: list[str] = []
            files_synced = 0
            for local_path, r2_key in plan:
                try:
                    client.download_file(bucket, r2_key, str(local_path))
                    files_synced += 1
                except Exception as exc:  # noqa: BLE001 — record miss, keep going
                    missing.append(r2_key)
                    _LOGGER.warning(
                        "tactical_sync event=file_missing season=%s key=%s err=%s",
                        season, r2_key, exc,
                    )
            ok = not missing
            result = TacticalSyncResult(
                ok=ok, season=season, files_synced=files_synced,
                error=None if ok else f"missing files: {', '.join(missing)}", source=source,
            )
    except Exception as exc:  # noqa: BLE001 — FAIL-SOFT: never raise
        result = TacticalSyncResult(ok=False, season=season, files_synced=0, error=str(exc), source=source)
    global _LAST_TACTICAL_SYNC_RESULT
    _LAST_TACTICAL_SYNC_RESULT = result
    if result.ok:
        _LOGGER.warning(
            "tactical_sync event=sync_ok season=%s files=%d",
            season, result.files_synced,
        )
    else:
        _LOGGER.error(
            "tactical_sync event=sync_failed season=%s err=%s", season, result.error
        )
    return result


def _main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m fpl_tactical.publish",
        description="Publish/sync the tactical store to/from Cloudflare R2.",
    )
    sub = parser.add_subparsers(dest="command", required=True)
    for name, help_text in (
        ("publish", "Upload tactical store to R2 (operator/workflow)."),
        ("sync", "Download tactical store from R2 (fail-soft)."),
        ("fetch", "Restore a source's working store from R2 (CI)."),
    ):
        cmd = sub.add_parser(name, help=help_text)
        cmd.add_argument("--season", default=CURRENT_SEASON)
        if name in ("publish", "fetch"):
            cmd.add_argument("--source", choices=SOURCES, default=SOURCE_UNDERSTAT)

    args = parser.parse_args(argv)
    if args.command == "fetch":
        n = fetch_working_store_from_r2(args.season, args.source)
        print(f"fetched {n} files")
        return 0 if n == 2 else 1
    if args.command == "publish":
        result = publish_tactical_store_to_r2(args.season, args.source)
    else:
        result = sync_tactical_store_from_r2(args.season)
    print(result)
    return 0 if result.ok else 1


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO)
    sys.exit(_main())
