"""M12-1: how long the scanner has known each served surebet.

The record is keyed by the surebet's stable id (M10-1) — never by the board
key, which a served stake cannot rebuild (9 of 14 measured on 2026-11-17).
Nothing that prices or pairs reads it; see the row's Do not.
"""

from __future__ import annotations

import json
from datetime import datetime, timedelta
from pathlib import Path

import pytest

from models.schemas import MarketType, Surebet
from server import api


def _surebet(surebet_id: str, *, found_at: datetime) -> Surebet:
    return Surebet(
        id=surebet_id,
        home_team="Sarajevo",
        away_team="Zeljeznicar",
        market_type=MarketType.BTTS,
        profit_percent=4.2,
        total_margin=0.958,
        stakes=[],
        found_at=found_at,
    )


@pytest.fixture()
def fresh_first_seen(monkeypatch):
    monkeypatch.setattr(api, "_first_seen", {"prematch": {}, "live": {}})


def test_stamp_sets_the_field_on_every_surebet(fresh_first_seen):
    now = datetime(2026, 11, 20, 12, 0, 0)
    bets = [_surebet("sb-1", found_at=now), _surebet("sb-2", found_at=now)]

    api._stamp_first_seen("prematch", bets, now)

    assert [bet.first_seen_at for bet in bets] == [now, now]
    assert api._first_seen["prematch"]["sb-1"] == {
        "first": now.isoformat(),
        "missed": 0,
    }


def test_a_second_scan_keeps_the_first_time(fresh_first_seen):
    first = datetime(2026, 11, 20, 12, 0, 0)
    later = first + timedelta(minutes=20)

    api._stamp_first_seen("prematch", [_surebet("sb-1", found_at=first)], first)
    api._stamp_first_seen("prematch", [_surebet("sb-1", found_at=later)], later)

    assert api._first_seen["prematch"]["sb-1"]["first"] == first.isoformat()
    assert api._first_seen["prematch"]["sb-1"]["missed"] == 0


def test_modes_do_not_share_a_record(fresh_first_seen):
    now = datetime(2026, 11, 20, 12, 0, 0)
    live_scan = now + timedelta(minutes=5)

    api._stamp_first_seen("prematch", [_surebet("sb-1", found_at=now)], now)
    api._stamp_first_seen("live", [_surebet("sb-1", found_at=live_scan)], live_scan)

    assert api._first_seen["prematch"]["sb-1"]["first"] == now.isoformat()
    assert api._first_seen["live"]["sb-1"]["first"] == live_scan.isoformat()


def test_the_record_survives_save_and_load(fresh_first_seen):
    now = datetime(2026, 11, 20, 12, 0, 0)
    api._stamp_first_seen("prematch", [_surebet("sb-1", found_at=now)], now)
    api._save_opportunity_metrics()

    api._first_seen = {"prematch": {}, "live": {}}
    api._load_opportunity_metrics()

    assert api._first_seen["prematch"]["sb-1"]["first"] == now.isoformat()
    assert api._first_seen["prematch"]["sb-1"]["missed"] == 0


def test_a_corrupt_record_loads_as_empty(fresh_first_seen):
    path = Path(api._OPPORTUNITY_METRICS_FILE)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"first_seen": [1, 2]}), encoding="utf-8")

    api._load_opportunity_metrics()

    assert api._first_seen == {"prematch": {}, "live": {}}


def test_an_old_cached_surebet_without_the_field_still_validates():
    payload = _surebet("sb-1", found_at=datetime(2026, 11, 20, 12, 0, 0)).model_dump(
        mode="json"
    )
    payload.pop("first_seen_at", None)
    assert "first_seen_at" not in payload

    revived = Surebet.model_validate(payload)

    assert revived.first_seen_at is None
