"""The check that production serves the shot file just published (synthetic values only)."""

from __future__ import annotations

import importlib.util
import json
from pathlib import Path

import pytest

_SCRIPT = Path(__file__).resolve().parent.parent / "scripts" / "verify_served_shots.py"
_spec = importlib.util.spec_from_file_location("verify_served_shots_under_test", _SCRIPT)
served = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(served)

SEASON = "2026-2027"
NEW = "2026-01-02T00:00:00Z"
OLD = "2026-01-01T00:00:00Z"


def body(**over):
    block = {"ok": True, "source_serving": "strikerapi", "season": SEASON, "ingested_at": NEW}
    block.update(over)
    return {"tactical_store_sync": block}


class Clock:
    def __init__(self):
        self.now = 0.0

    def __call__(self):
        return self.now

    def sleep(self, seconds):
        self.now += seconds


def wait(answers, timeout=900, interval=30):
    clock, seen = Clock(), []

    def fetch(url):
        answer = answers[min(len(seen), len(answers) - 1)]
        seen.append(url)
        if isinstance(answer, Exception):
            raise answer
        return answer

    ok = served.wait_until_served("u", SEASON, NEW, timeout=timeout, interval=interval,
                                  fetch=fetch, clock=clock, sleep=clock.sleep)
    return ok, len(seen), clock.now


def test_the_published_file_being_served_passes_at_once():
    assert wait([body()]) == (True, 1, 0.0)


def test_a_restarting_service_is_waited_out():
    assert wait([body(ingested_at=OLD), OSError("502"), {"status": "ok"}, body()]) == (True, 4, 90.0)


@pytest.mark.parametrize("wrong", [
    {"ok": False}, {"source_serving": "understat"}, {"season": "2025-2026"},
    {"ingested_at": OLD}, {"ingested_at": "2026-01-03T00:00:00Z"},  # "it changed" is not enough
])
def test_anything_else_times_out(wrong):
    ok, _, elapsed = wait([body(**wrong)])
    assert ok is False and elapsed == 900


def test_a_missing_block_times_out():
    assert wait([{}], timeout=60)[0] is False


def test_the_expected_value_comes_from_the_published_pointer(tmp_path, monkeypatch):
    pointer = tmp_path / "p.json"
    pointer.write_text(json.dumps({"source": "strikerapi", "ingested_at": NEW}), encoding="utf-8")
    asked = []
    monkeypatch.setattr(served, "wait_until_served", lambda url, season, at, **kw: asked.append((season, at)) or True)
    assert served.main(["--url", "u", "--season", SEASON, "--pointer", str(pointer)]) == 0
    assert asked == [(SEASON, NEW)]


@pytest.mark.parametrize("content", [None, "not json", "[]", '{"source": "strikerapi"}',
                                     '{"source": "understat", "ingested_at": "x"}'])
def test_without_a_usable_pointer_nothing_is_polled(tmp_path, monkeypatch, content):
    pointer = tmp_path / "p.json"
    if content is not None:
        pointer.write_text(content, encoding="utf-8")
    monkeypatch.setattr(served, "wait_until_served", lambda *a, **k: pytest.fail("polled"))
    assert served.main(["--url", "u", "--season", SEASON, "--pointer", str(pointer)]) == 2
