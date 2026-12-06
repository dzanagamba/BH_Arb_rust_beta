"""UX2-7: mark the surebets you already logged.

A prematch surebet lives for about a day, so yesterday's logged bet is back on
the list looking untouched. The bet log already stores `surebet_id`,
`event_key` and `market_type`; an open bet on the same match and market now
puts a "logged" tag on the row and a line on the slip. It is a mark, never a
filter, and a failed bet-log fetch keeps the marks the page already had.
"""

from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

import pytest

from tests.js_helpers import js_function as _js_function

ROOT = Path(__file__).resolve().parents[1]
JS = (ROOT / "frontend/js/app.js").read_text(encoding="utf-8")
NODE = shutil.which("node")
pytestmark = pytest.mark.skipif(NODE is None, reason="node is not on this machine")


def _node(script: str) -> object:
    result = subprocess.run(
        [str(NODE), "-e", script],
        capture_output=True, text=True, encoding="utf-8", check=True, timeout=30
    )
    return json.loads(result.stdout)["value"]


def _run(expression: str) -> object:
    return _node("\n".join([
        _js_function(JS, "betMarketKey"),
        _js_function(JS, "openBetIndex"),
        f"process.stdout.write(JSON.stringify({{ value: {expression} }}));",
    ]))


def _bet(key: str, status: str, created_at: str, surebet_id: str = "s1") -> dict:
    return {
        "id": f"bet-{created_at}",
        "surebet_id": surebet_id,
        "event_key": key,
        "market_type": "btts",
        "status": status,
        "created_at": created_at,
    }


def test_the_key_prefers_the_event_key() -> None:
    item = {"event_key": "betradar:1", "market_type": "btts", "surebet_id": "x"}
    assert _run(f"betMarketKey({json.dumps(item)})") == "betradar:1|btts"
    assert _run("betMarketKey({market_type: 'btts', surebet_id: 'x'})") == "id:x"
    assert _run("betMarketKey({})") == ""


def test_a_surebet_and_its_bet_share_a_key() -> None:
    surebet = {"id": "abc", "event_key": "betradar:1", "market_type": "btts"}
    # The fields logBet posts for this surebet, plus what the store adds.
    bet = {
        "id": "f00dfeed1234",
        "surebet_id": "abc",
        "event_key": "betradar:1",
        "market_type": "btts",
        "status": "open",
        "created_at": "2026-11-17T10:00:00",
    }
    assert _run(f"betMarketKey({json.dumps(surebet)})") == _run(f"betMarketKey({json.dumps(bet)})")
    no_event = {"id": "abc", "event_key": "", "market_type": "btts"}
    stored = {**bet, "event_key": ""}
    assert _run(f"betMarketKey({json.dumps(no_event)})") == _run(f"betMarketKey({json.dumps(stored)})") == "id:abc"


def test_only_open_bets_are_indexed() -> None:
    bets = [
        _bet("betradar:1", "open", "2026-11-17T10:00:00"),
        _bet("betradar:1", "settled", "2026-11-17T11:00:00"),
        _bet("betradar:2", "settled", "2026-11-17T12:00:00"),
    ]
    assert _run(f"openBetIndex({json.dumps(bets)})") == {"betradar:1|btts": "2026-11-17T10:00:00"}


def test_the_newest_open_bet_wins() -> None:
    bets = [
        _bet("betradar:1", "open", "2026-11-17T10:00:00"),
        _bet("betradar:1", "open", "2026-11-18T09:30:00"),
        _bet("betradar:1", "open", "2026-11-16T08:00:00"),
    ]
    assert _run(f"openBetIndex({json.dumps(bets)})") == {"betradar:1|btts": "2026-11-18T09:30:00"}


def test_the_row_tag_is_escaped_and_translated() -> None:
    assert "escapeHtml(tr('logged'))" in _js_function(JS, "buildSurebetRow")
    assert "loggedBets[betMarketKey(sb)]" in _js_function(JS, "renderSlip")


def test_a_failed_fetch_keeps_the_index() -> None:
    def run(fetch: str) -> object:
        return _node("\n".join([
            "let loggedBets = { 'old|btts': '2026-11-17T10:00:00' };",
            "let openStakeByBook = {};",
            "let filtered = 0;",
            "function applyFilters() { filtered += 1; }",
            f"function apiFetch() {{ {fetch} }}",
            _js_function(JS, "betMarketKey"),
            _js_function(JS, "openBetIndex"),
            # M12-5: refreshLoggedBets also feeds the slip's free-balance
            # warning from the same fetch.
            _js_function(JS, "openExposure"),
            _js_function(JS, "openStakeMap"),
            # js_function starts at "function", so the async keyword is put back.
            "async " + _js_function(JS, "refreshLoggedBets"),
            "refreshLoggedBets().then(() => process.stdout.write(JSON.stringify({ value: { loggedBets, filtered } })));",
        ]))

    assert run("return Promise.reject(new Error('offline'));") == {
        "loggedBets": {"old|btts": "2026-11-17T10:00:00"},
        "filtered": 0,
    }
    assert run("return Promise.resolve({ ok: false, status: 503, json: async () => ({}) });") == {
        "loggedBets": {"old|btts": "2026-11-17T10:00:00"},
        "filtered": 0,
    }
    good = json.dumps({"bets": [_bet("betradar:9", "open", "2026-11-18T08:00:00")]})
    assert run(f"return Promise.resolve({{ ok: true, json: async () => ({good}) }});") == {
        "loggedBets": {"betradar:9|btts": "2026-11-18T08:00:00"},
        "filtered": 1,
    }
