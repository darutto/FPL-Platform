"""The strikerapi publish under a lock and with a precondition per key. In-memory R2 (tests/r2_fake.py): no bucket,
no network, no boto3. Synthetic files only; a sentinel string stands for "content that must never be echoed".
"""

from __future__ import annotations

import json
import logging

import pandas as pd
import pytest

from fpl_tactical import publish
from fpl_tactical.paths import source_pointer_path, source_shots_path

from .r2_fake import FakeClientError, FakeR2, etag_of

SEASON = "2026-2027"
STR = "tactical/2026-2027/strikerapi/shots.parquet"
STR_PTR = "tactical/2026-2027/strikerapi/_tactical_latest.json"
LOCK = "tactical/2026-2027/strikerapi/_publish.lock"
SENTINEL = "SENTINEL-CONTENT-NEVER-ECHOED"
OTHER = b"another writer's bytes"


@pytest.fixture(autouse=True)
def no_real_r2(monkeypatch):
    """A test that forgets to patch the client must fail, never reach a real bucket."""
    def refuse():
        raise AssertionError("a real R2 client was requested: patch publish._make_r2_client")
    monkeypatch.setattr(publish, "_make_r2_client", refuse)


@pytest.fixture
def r2(monkeypatch, tmp_tactical_root):
    fake = FakeR2()

    monkeypatch.setattr(publish, "_make_r2_client", lambda: fake)
    monkeypatch.setattr(publish, "_now", lambda: 1_000.0)
    monkeypatch.setenv("OWNED_STORE_R2_BUCKET", "bucket")
    monkeypatch.delenv("OWNED_STORE_R2_PREFIX", raising=False)
    return fake


@pytest.fixture
def store(tmp_tactical_root):
    pointer, shots = source_pointer_path(SEASON, "strikerapi"), source_shots_path(SEASON, "strikerapi")
    pointer.parent.mkdir(parents=True, exist_ok=True)
    pd.DataFrame({"x": [0.9] * 3}).to_parquet(shots, index=False)
    pointer.write_text(json.dumps({"season": SEASON, "source": "strikerapi", "n_shots": 3,
                                   "validation": {"status": "ok"}, "note": SENTINEL}))
    return pointer, shots


def _publish(**kw):
    return publish.publish_tactical_store_to_r2(SEASON, "strikerapi", **kw)


def _lock_state(r2):
    return json.loads(r2.objects[LOCK])


def _seed_pair(r2):
    r2.objects[STR_PTR], r2.objects[STR] = b"old pointer", b"old parquet"


def _etags(r2):
    return {STR_PTR: etag_of(r2.objects[STR_PTR]), STR: etag_of(r2.objects[STR])}


# ---------------------------------------------------------------------------------------------- happy paths

def test_publish_over_an_existing_pair_writes_both_with_if_match_and_reads_back(r2, store):
    _seed_pair(r2)
    expected = _etags(r2)
    result = _publish(expected_etags=expected)
    assert result.ok and result.files_synced == 2
    assert r2.objects[STR_PTR] == store[0].read_bytes() and r2.objects[STR] == store[1].read_bytes()
    writes = {p["Key"]: p for p in r2.puts if p["Key"] != LOCK}
    assert writes[STR_PTR]["IfMatch"] == expected[STR_PTR] and writes[STR]["IfMatch"] == expected[STR]
    assert result.detail == {STR_PTR: {"written": True, "observed_equal": True},
                             STR: {"written": True, "observed_equal": True}}
    assert [p["Key"] for p in r2.puts if p["Key"] != LOCK] == [STR_PTR, STR]      # pointer first


def test_first_publish_uses_if_none_match_and_a_second_concurrent_first_publish_is_refused(r2, store):
    first_wins = lambda: r2.objects.__setitem__(STR, OTHER)                            # noqa: E731
    r2.before_put[STR] = first_wins                      # another writer creates the parquet first
    with pytest.raises(publish.PublishRefused) as err:
        _publish(expected_etags={STR_PTR: None, STR: None})
    puts = {p["Key"]: p for p in r2.puts if p["Key"] != LOCK}
    assert puts[STR_PTR]["IfNoneMatch"] == "*" and puts[STR]["IfNoneMatch"] == "*"
    assert STR in str(err.value) and r2.objects[STR] == OTHER
    assert err.value.report[STR_PTR]["written"] is True and err.value.report[STR]["written"] is False


def test_etags_are_read_once_under_the_lock_when_not_given(r2, store):
    _seed_pair(r2)
    assert _publish().ok
    assert {p["Key"]: p["IfMatch"] for p in r2.puts if p["Key"] != LOCK}[STR] == etag_of(b"old parquet")


# ---------------------------------------------------------------------------------------------- preconditions

def test_a_pointer_changed_after_the_check_is_not_overwritten(r2, store):
    _seed_pair(r2)
    expected = _etags(r2)
    r2.objects[STR_PTR] = OTHER                           # another writer got in before our publish
    with pytest.raises(publish.PublishRefused) as err:
        _publish(expected_etags=expected)
    assert STR_PTR in str(err.value) and "nothing written" in str(err.value)
    assert r2.objects[STR_PTR] == OTHER and r2.objects[STR] == b"old parquet"
    assert not [p for p in r2.puts if p["Key"] != LOCK]


def test_a_pointer_changed_between_the_lock_check_and_the_write_is_refused_by_the_put_itself(r2, store):
    _seed_pair(r2)
    expected = _etags(r2)
    r2.before_put[STR_PTR] = lambda: r2.objects.__setitem__(STR_PTR, OTHER)
    with pytest.raises(publish.PublishRefused) as err:
        _publish(expected_etags=expected)
    assert "PreconditionFailed on key " + STR_PTR in str(err.value)
    assert r2.objects[STR_PTR] == OTHER and r2.objects[STR] == b"old parquet"
    assert err.value.report[STR_PTR]["written"] is False


def test_a_parquet_changed_after_the_pointer_write_is_refused_and_reported_partial(r2, store):
    _seed_pair(r2)
    expected = _etags(r2)
    r2.before_put[STR] = lambda: r2.objects.__setitem__(STR, OTHER)
    with pytest.raises(publish.PublishRefused) as err:
        _publish(expected_etags=expected)
    assert "PreconditionFailed on key " + STR in str(err.value) and f"written: {STR_PTR}" in str(err.value)
    assert r2.objects[STR] == OTHER                        # the other writer's parquet survives
    assert r2.objects[STR_PTR] == store[0].read_bytes()    # the pointer was written (pointer first)
    assert err.value.report[STR_PTR]["written"] is True and err.value.report[STR]["written"] is False


def test_a_second_write_that_raises_is_reported_partial_without_retry(r2, store):
    _seed_pair(r2)
    r2.fail_put[STR] = FakeClientError("InternalError", 500)
    with pytest.raises(publish.PublishRefused) as err:
        _publish()
    assert "FakeClientError on key " + STR in str(err.value) and f"written: {STR_PTR}" in str(err.value)
    assert sum(p["Key"] == STR for p in r2.puts) == 1      # no retry


# ---------------------------------------------------------------------------------------------- the lock

def test_a_lock_held_by_another_writer_blocks_everything(r2, store):
    _seed_pair(r2)
    r2.objects[LOCK] = json.dumps({"owner": "someone", "state": "held", "expires_at": 1_500.0}).encode()
    before = dict(r2.objects)
    with pytest.raises(publish.PublishRefused, match="lock held by another writer"):
        _publish()
    assert r2.objects == before and not r2.puts


def test_an_unreadable_lock_counts_as_held(r2, store):
    r2.objects[LOCK] = b"not json"
    with pytest.raises(publish.PublishRefused, match="lock held"):
        _publish()
    assert not r2.puts


def test_an_expired_lock_is_taken_over_with_if_match_on_its_etag(r2, store):
    _seed_pair(r2)
    stale = json.dumps({"owner": "dead", "state": "held", "expires_at": 900.0}).encode()
    r2.objects[LOCK] = stale
    assert _publish().ok
    take = next(p for p in r2.puts if p["Key"] == LOCK)
    assert take["IfMatch"] == etag_of(stale) and take["IfNoneMatch"] is None


def test_two_takers_of_an_expired_lock_only_one_wins(r2, store):
    r2.objects[LOCK] = json.dumps({"owner": "dead", "state": "held", "expires_at": 900.0}).encode()
    r2.before_put[LOCK] = lambda: r2.objects.__setitem__(
        LOCK, json.dumps({"owner": "rival", "state": "held", "expires_at": 1_600.0}).encode())
    with pytest.raises(publish.PublishRefused, match="lock taken by another writer"):
        _publish()
    assert _lock_state(r2)["owner"] == "rival" and not [p for p in r2.puts if p["Key"] != LOCK]


def test_the_lock_is_released_after_success(r2, store):
    _seed_pair(r2)
    _publish()
    assert _lock_state(r2)["state"] == "released"


def test_the_lock_is_released_after_a_refused_precondition(r2, store):
    _seed_pair(r2)
    r2.objects[STR] = OTHER
    with pytest.raises(publish.PublishRefused):
        _publish(expected_etags={STR_PTR: etag_of(b"old pointer"), STR: etag_of(b"old parquet")})
    assert _lock_state(r2)["state"] == "released"


def test_the_lock_is_released_when_something_unexpected_raises(r2, store):
    _seed_pair(r2)
    r2.fail_head.add(STR)
    with pytest.raises(Exception):
        _publish()
    assert _lock_state(r2)["state"] == "released"


def test_a_release_never_removes_a_lock_that_was_taken_over(r2, store, monkeypatch):
    """Our TTL ran out and someone took the lock over; our release must leave theirs untouched."""
    _seed_pair(r2)
    theirs = json.dumps({"owner": "rival", "state": "held", "expires_at": 9_999.0}).encode()
    real_read_back = publish._read_back

    def read_back_then_lose_the_lock(*a, **k):
        r2.objects[LOCK] = theirs                          # taken over right before our release
        return real_read_back(*a, **k)

    monkeypatch.setattr(publish, "_read_back", read_back_then_lose_the_lock)
    assert _publish().ok
    assert r2.objects[LOCK] == theirs                      # still theirs, still held
    assert not any(p["Key"] == LOCK and p["IfMatch"] is None and p["IfNoneMatch"] is None for p in r2.puts)


def test_the_publisher_never_deletes_anything(r2, store):
    _seed_pair(r2)
    _publish()                                            # the fake's delete_object raises if it is ever called


def test_an_expired_lock_stops_the_write_before_any_key_is_written(r2, store, monkeypatch):
    _seed_pair(r2)
    clock = iter([1_000.0] + [1_700.0] * 20)
    monkeypatch.setattr(publish, "_now", lambda: next(clock))
    with pytest.raises(publish.PublishRefused, match="lock expired"):
        _publish()
    assert r2.objects[STR_PTR] == b"old pointer" and r2.objects[STR] == b"old parquet"


# ---------------------------------------------------------------------------------------------- read-back

def test_a_read_back_that_differs_is_reported_per_key(r2, store, monkeypatch):
    _seed_pair(r2)
    real = publish._read_back
    monkeypatch.setattr(publish, "_read_back", lambda c, b, key, p: False if key == STR else real(c, b, key, p))
    with pytest.raises(publish.PublishRefused) as err:
        _publish()
    assert err.value.report[STR_PTR] == {"written": True, "observed_equal": True}
    assert err.value.report[STR] == {"written": True, "observed_equal": False}


# ---------------------------------------------------------------------------------------------- not touched

def test_read_only_sync_and_fetch_never_take_the_lock(r2, store):
    _seed_pair(r2)
    r2.objects[STR_PTR] = store[0].read_bytes()
    r2.objects[STR] = store[1].read_bytes()
    publish.fetch_working_store_from_r2(SEASON, "strikerapi")
    publish.sync_tactical_store_from_r2(SEASON)
    assert not r2.puts and LOCK not in r2.objects


def test_understat_keeps_its_plain_upload_and_takes_no_lock(r2, tmp_tactical_root):
    from fpl_tactical.paths import latest_pointer_path, shots_parquet_path
    latest_pointer_path(SEASON).parent.mkdir(parents=True, exist_ok=True)
    latest_pointer_path(SEASON).write_text("{}")
    pd.DataFrame({"x": [1]}).to_parquet(shots_parquet_path(SEASON), index=False)
    publish.publish_tactical_store_to_r2(SEASON, "understat")
    assert not r2.puts and len(r2.uploaded) == 2


# ---------------------------------------------------------------------------------------------- hygiene

def test_errors_and_logs_never_carry_object_content(r2, store, caplog):
    _seed_pair(r2)
    r2.before_put[STR] = lambda: r2.objects.__setitem__(STR, OTHER)
    with caplog.at_level(logging.DEBUG), pytest.raises(publish.PublishRefused) as err:
        _publish(expected_etags=_etags(r2))
    text = str(err.value) + json.dumps(err.value.report) + caplog.text
    assert SENTINEL not in text and OTHER.decode() not in text and "old parquet" not in text


SECRET_URL = "https://SENTINEL-ACCOUNT-ID.r2.example.invalid/bucket"


class _LeakyError(Exception):
    """Like botocore's EndpointConnectionError: the message holds the endpoint URL."""

    def __init__(self):
        super().__init__(f'Could not connect to the endpoint URL: "{SECRET_URL}"')


@pytest.mark.parametrize("where", ["head_lock", "get_lock", "head_pair", "head_after_take", "get_back"])
def test_no_r2_call_leaks_a_message_that_holds_the_endpoint_url(r2, store, caplog, where):
    _seed_pair(r2)
    if where == "get_lock":
        r2.objects[LOCK] = json.dumps({"owner": "x", "state": "released", "expires_at": 0}).encode()
    leaky = _LeakyError()
    original = {"head": r2.head_object, "get": r2.get_object}
    heads = {"n": 0}

    def head(Bucket, Key):                                    # noqa: N803
        heads["n"] += 1
        if (where == "head_lock" and Key == LOCK) or (where == "head_pair" and Key == STR) or (
                where == "head_after_take" and Key == LOCK and heads["n"] > 1):
            raise leaky
        return original["head"](Bucket=Bucket, Key=Key)

    def get(Bucket, Key):                                     # noqa: N803
        if (where == "get_lock" and Key == LOCK) or (where == "get_back" and Key == STR):
            raise leaky
        return original["get"](Bucket=Bucket, Key=Key)

    r2.head_object, r2.get_object = head, get
    with caplog.at_level(logging.DEBUG), pytest.raises(publish.PublishRefused) as err:
        _publish()
    text = str(err.value) + json.dumps(err.value.report) + caplog.text
    assert "SENTINEL-ACCOUNT-ID" not in text and "endpoint" not in text.lower()
    assert "_LeakyError" in str(err.value) and ("tactical/2026-2027/strikerapi/" in str(err.value))
    assert err.value.__cause__ is None and err.value.__suppress_context__
