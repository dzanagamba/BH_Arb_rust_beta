"""SR11-8 step 1: MBet prematch pages ask only for the odds families we parse.

WHAT THESE TESTS PROVE
----------------------
* ``prematch_markets_param`` names one prefix per enabled sport and fails safe
  (no filter) when a wanted sport has no known prefix.
* The real prematch ``scrape()`` sends ``markets=obb,ofb,otn`` on every page;
  live sends no ``markets`` parameter (it was not probed).
* Parse identity: for every committed MBet fixture, and for basketball and
  tennis events built from the parser's own keys, dropping every odds key
  outside the sport's prefix (what the server does with ``markets=``) yields
  the same parsed listing.

WHAT THESE TESTS DO NOT PROVE
-----------------------------
That the server honours the filter the same way tomorrow. The row-for-row
proof against the live API is the dated probe in
``docs/evidence/2026-11-18-sr11-8.md``.
"""

from __future__ import annotations

import asyncio
import copy
import json
from pathlib import Path
from typing import Any

import httpx
import pytest
import respx

from config.settings import ENABLED_SPORTS
from engine import sports
from scrapers.mbet import (
    PREMATCH_MARKET_PREFIX,
    MBetScraper,
    _sport_market_keys,
    prematch_markets_param,
)

FIXTURES = Path(__file__).resolve().parent / "fixtures"
API_PREFIX = "https://api.mbet.ba/events_cached"
FOREIGN = {
    "ott:fs:1": 1.5,
    "oih:fs:1": 2.1,
    "obbs:x:1": 1.9,
    "ofbs:y:1": 3.0,
}


def _entry(key: str, value: float) -> dict[str, Any]:
    return {
        "value": value,
        "market_key": ":".join(key.split(":")[:2]),
        "oddtype_key": key,
        "market_status": "ACTIVE",
        "oddtype_status": 1,
    }


def _event(sport_id: str, odds: dict[str, Any]) -> dict[str, Any]:
    return {
        "id": f"e:{sport_id}:test:0001",
        "id_sport": sport_id,
        "competitors": [{"name": "Home"}, {"name": "Away"}],
        "utc_scheduled": "2030-01-01T18:00:00Z",
        "tournament": {"name": "Test League"},
        "odds": odds,
    }


def _signature(match) -> Any:
    assert match is not None
    data = match.model_dump(exclude={"fetched_at"})
    return json.dumps(data, sort_keys=True, default=str)


def _filtered(odds: dict[str, Any], prefix: str) -> dict[str, Any]:
    return {k: v for k, v in odds.items() if k.split(":")[0] == prefix}


def test_param_names_the_enabled_sports():
    assert prematch_markets_param(set(ENABLED_SPORTS)) == "obb,ofb,otn"
    assert prematch_markets_param({sports.FOOTBALL}) == "ofb"


@pytest.mark.parametrize("wanted", [set(), {sports.FOOTBALL, "volleyball"}])
def test_param_fails_safe_to_no_filter(wanted):
    assert prematch_markets_param(wanted) is None


def _requested_urls(live: bool) -> list[httpx.URL]:
    seen: list[httpx.URL] = []

    def side_effect(request: httpx.Request) -> httpx.Response:
        seen.append(request.url)
        return httpx.Response(200, json={"events": []})

    async def scenario():
        with respx.mock(assert_all_mocked=True, assert_all_called=False) as mock:
            mock.get(url__startswith=API_PREFIX).mock(side_effect=side_effect)
            await MBetScraper().scrape(live=live, sports_wanted=ENABLED_SPORTS)

    asyncio.run(scenario())
    return seen


def test_prematch_pages_send_the_markets_filter():
    urls = _requested_urls(live=False)
    assert urls
    assert all(url.params.get("markets") == "obb,ofb,otn" for url in urls)
    assert all(url.params.get("fields") == "all" for url in urls)


def test_live_pages_send_no_markets_filter():
    urls = _requested_urls(live=True)
    assert urls
    assert all("markets" not in url.params for url in urls)


@pytest.mark.parametrize(
    "path",
    sorted(p for p in FIXTURES.rglob("mbet_prematch.json")),
    ids=lambda p: p.parent.name,
)
def test_fixture_parse_identity_under_the_filter(path):
    bets = json.loads(path.read_text(encoding="utf-8"))["bets"]
    full = dict(bets) | {k: _entry(k, v) for k, v in FOREIGN.items()}
    scraper = MBetScraper()
    wanted = set(ENABLED_SPORTS)

    before = scraper._parse_event(_event("fb", full), set(), live=False, wanted=wanted)
    after = scraper._parse_event(
        _event("fb", _filtered(copy.deepcopy(full), "ofb")), set(), live=False, wanted=wanted
    )

    assert _signature(before) == _signature(after)


@pytest.mark.parametrize(("sport_id", "sport"), [("bb", sports.BASKETBALL), ("tn", sports.TENNIS)])
def test_sport_parse_identity_under_the_filter(sport_id, sport):
    keys = _sport_market_keys(sport_id, live=False)
    odds: dict[str, Any] = {}
    odds[f"{keys['moneyline']}:1"] = _entry(f"{keys['moneyline']}:1", 1.8)
    odds[f"{keys['moneyline']}:2"] = _entry(f"{keys['moneyline']}:2", 2.0)
    full = odds | {k: _entry(k, v) for k, v in FOREIGN.items()}
    prefix = PREMATCH_MARKET_PREFIX[sport]
    scraper = MBetScraper()
    wanted = set(ENABLED_SPORTS)

    before = scraper._parse_event(_event(sport_id, full), set(), live=False, wanted=wanted)
    after = scraper._parse_event(
        _event(sport_id, _filtered(full, prefix)), set(), live=False, wanted=wanted
    )

    assert before is not None and before.markets
    assert _signature(before) == _signature(after)
