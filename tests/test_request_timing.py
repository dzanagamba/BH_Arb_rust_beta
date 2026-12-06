"""Per-request timing in the scan cost record: where a book's wall time went."""

from __future__ import annotations

import asyncio
import json
from datetime import UTC, datetime, timedelta

import httpx

from scrapers.base import offload
from scrapers.cost import (
    begin_book,
    finish_book,
    record_parse_timing,
    record_request,
    record_request_timing,
)
from scrapers.retry import fetch_with_retry
from scrapers.transport import TransportPolicy
from scripts.scan_cost import main as scan_cost_main
from server.scan_cost import aggregate


def _now() -> datetime:
    return datetime.now(UTC).replace(tzinfo=None)


def test_a_book_without_timed_work_has_no_timing():
    begin_book("mbet", "prematch")
    record_request(10)
    record = finish_book("success", matches=1)
    assert record is not None
    assert record["timing"] is None


def test_request_and_parse_timing_sum_per_book():
    begin_book("mbet", "prematch")
    record_request_timing(0.25, 1.5)
    record_request_timing(0.5, 0.75)
    record_parse_timing(0.1, 0.4)
    record = finish_book("success", matches=1)
    assert record is not None
    assert record["timing"] == {
        "limiter_wait_seconds": 0.75,
        "request_seconds": 2.25,
        "max_request_seconds": 1.5,
        "timed_requests": 2,
        "parse_wait_seconds": 0.1,
        "parse_seconds": 0.4,
        "parses": 1,
    }


def test_offload_records_its_parse_time_on_the_calling_book():
    async def run() -> dict | None:
        begin_book("mbet", "prematch")
        assert await offload(sum, [1, 2, 3]) == 6
        return finish_book("success", matches=1)

    record = asyncio.run(run())
    assert record is not None
    assert record["timing"]["parses"] == 1
    assert record["timing"]["parse_seconds"] >= 0
    assert record["timing"]["timed_requests"] == 0


def test_every_attempt_is_timed_and_the_request_count_is_unchanged():
    calls = {"n": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        calls["n"] += 1
        if calls["n"] == 1:
            return httpx.Response(503)
        return httpx.Response(200, json={"ok": True})

    policy = TransportPolicy(5, 5, 5, requests_per_second=None, retry_backoff_base=0.0)

    async def run() -> dict | None:
        begin_book("mbet", "prematch")
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            await fetch_with_retry(
                client, "https://example.invalid/", policy=policy, rand=lambda: 0.0
            )
        return finish_book("success", matches=1)

    record = asyncio.run(run())
    assert record is not None
    assert calls["n"] == 2
    assert record["requests"] == 2
    assert record["timing"]["timed_requests"] == 2
    assert record["timing"]["limiter_wait_seconds"] >= 0


def test_history_and_cli_report_the_timing_split(tmp_path, capsys):
    now = _now()
    book = {
        "outcome": "success",
        "wall_seconds": 10.0,
        "requests": 4,
        "bytes": 100,
        "matches": 5,
        "markets": 10,
        "missing": [],
        "timing": {
            "limiter_wait_seconds": 1.0,
            "request_seconds": 6.0,
            "max_request_seconds": 2.5,
            "timed_requests": 4,
            "parse_wait_seconds": 0.5,
            "parse_seconds": 2.0,
            "parses": 4,
        },
    }
    old = dict(book)
    old.pop("timing")
    history = [
        {"mode": "prematch", "scan_time": (now - timedelta(hours=1)).isoformat(),
         "books": {"mbet": book}},
        {"mode": "prematch", "scan_time": (now - timedelta(hours=2)).isoformat(),
         "books": {"mbet": old}},
    ]
    report = aggregate(history, days=1, mode="prematch", now=now)
    timing = report["per_book"]["mbet"]["timing"]
    assert timing["scans"] == 1
    assert timing["request_seconds"] == 6.0
    assert timing["max_request_seconds"] == 2.5

    path = tmp_path / "scan_cost.json"
    path.write_text(json.dumps({"history": history}), encoding="utf-8")
    assert scan_cost_main(["--days", "1", "--file", str(path)]) == 0
    out = capsys.readouterr().out
    assert "Where the time went" in out
    assert "http_s" in out
