"""P0-6: opportunity-rate denominators and crossing lifetimes.

The numbers must come from the same pricing path that emits surebets. These
tests drive the real engine with synthetic odds, then feed its board observations
through the summarizer, so a second arb formula cannot drift from the first.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any, Literal

from engine.arbitrage import ArbitrageEngine
from engine.opportunity_metrics import (
    BoardObservation,
    ScanMetrics,
    board_key,
    lifetime_distribution,
    near_misses,
    summarize_scan,
    update_first_seen,
    update_lifetimes,
)
from models.schemas import Market, MarketType, Match, MatchGroup, OddsValue

FLOOR = 0.5


def _now() -> datetime:
    return datetime.now(UTC).replace(tzinfo=None)


def _group(
    gg_by_book: dict[str, float],
    ng_by_book: dict[str, float],
    *,
    fetched_at: datetime | None = None,
    status: Literal["verified", "suggested", "rejected"] = "verified",
) -> MatchGroup:
    kickoff = _now() + timedelta(hours=3)
    matches = [
        Match(
            bookmaker=book,
            home_team="Sarajevo",
            away_team="Zeljeznicar",
            league="Premijer Liga BiH",
            kickoff=kickoff,
            fetched_at=fetched_at or _now(),
            markets=[
                Market(
                    market_type=MarketType.BTTS,
                    odds=[
                        OddsValue(label="GG", value=gg_by_book[book]),
                        OddsValue(label="NG", value=ng_by_book[book]),
                    ],
                )
            ],
        )
        for book in gg_by_book
    ]
    return MatchGroup(
        status=status,
        canonical_home="sarajevo",
        canonical_away="zeljeznicar",
        league="premier_liga_bih",
        kickoff=kickoff,
        matches=matches,
    )


def _scan(groups: list[MatchGroup], min_profit: float = FLOOR):
    metrics = ScanMetrics()
    surebets = ArbitrageEngine().find_surebets(
        groups,
        min_profit=min_profit,
        enabled_markets={"btts"},
        metrics=metrics,
    )
    return metrics, surebets


def _summary(metrics: ScanMetrics, surebets: list) -> dict:
    return summarize_scan(
        metrics,
        surebets,
        [],
        mode="prematch",
        scan_time=_now(),
        floor_profit_percent=FLOOR,
    )


def test_no_crossing_is_not_the_same_as_no_boards():
    group = _group({"mdshop": 1.90, "mbet": 1.90}, {"mdshop": 1.90, "mbet": 1.90})
    metrics, surebets = _scan([group])

    summary = _summary(metrics, surebets)

    assert summary["boards"] == 1
    assert summary["crossed"] == 0
    assert summary["actionable"] == 0
    assert summary["zero_result_reason"] == "no_crossing"
    assert summary["crossing_rate_percent"] == 0.0


def test_a_crossing_below_the_floor_is_reported_as_such():
    # 1/2.002 + 1/2.002 = 0.9990, about +0.10%: a crossing, below the 0.5% floor.
    group = _group({"mdshop": 2.002, "mbet": 2.002}, {"mdshop": 2.002, "mbet": 2.002})
    metrics, surebets = _scan([group])

    summary = _summary(metrics, surebets)

    assert summary["boards"] == 1
    assert summary["crossed"] == 1
    assert summary["crossed_above_floor"] == 0
    assert summary["actionable"] == 0
    assert summary["zero_result_reason"] == "crossing_below_floor"


def test_a_crossing_above_the_floor_is_actionable_and_counted_from_the_odds():
    group = _group({"mdshop": 2.10, "mbet": 2.10}, {"mdshop": 2.10, "mbet": 2.10})
    metrics, surebets = _scan([group])

    summary = _summary(metrics, surebets)

    assert summary["boards"] == 1
    assert summary["crossed"] == 1
    assert summary["crossed_above_floor"] == 1
    assert summary["actionable"] == 1
    assert summary["zero_result_reason"] == "actionable"
    assert summary["crossing_rate_percent"] == 100.0
    assert summary["actionable_rate_percent"] == 100.0
    assert summary["best_margin"] < 1.0
    assert summary["best_profit_percent"] > FLOOR


def test_a_stale_group_produces_a_stale_data_reason_not_a_false_no_crossing():
    group = _group(
        {"mdshop": 2.10, "mbet": 2.10},
        {"mdshop": 2.10, "mbet": 2.10},
        fetched_at=_now() - timedelta(hours=2),
    )
    metrics, surebets = _scan([group])

    summary = _summary(metrics, surebets)

    assert metrics.groups_total == 1
    assert metrics.groups_stale == 1
    assert summary["boards"] == 0
    assert summary["actionable"] == 0
    assert summary["zero_result_reason"] == "stale_data"


def test_lifetime_records_first_last_and_disappearance():
    now = _now()
    board = BoardObservation(
        event_key="betradar:1",
        market_type="btts",
        line="",
        period="full_time",
        settlement="full_time",
        margin=0.99,
        profit_percent=1.01,
        bookmakers=("mbet", "wwin"),
    )
    tracked: dict[str, dict] = {}

    update_lifetimes(tracked, [board], now)
    record = tracked[board_key(board)]
    assert record["first_crossed_at"] == now.isoformat()
    assert record["last_crossed_at"] == now.isoformat()
    assert record["disappeared_at"] is None

    later = now + timedelta(minutes=5)
    update_lifetimes(tracked, [], later)
    record = tracked[board_key(board)]
    assert record["disappeared_at"] == later.isoformat()

    distribution = lifetime_distribution(tracked, later)
    assert distribution["samples"] == 1
    assert distribution["alive"] == 0
    assert distribution["p50_sec"] == 300.0
    assert distribution["p90_sec"] == 300.0


def test_lifetime_store_is_bounded_by_its_key_cap():
    now = _now()
    tracked: dict[str, dict] = {}
    boards = [
        BoardObservation(
            event_key=f"event:{index}",
            market_type="btts",
            line="",
            period="full_time",
            settlement="full_time",
            margin=0.99,
            profit_percent=1.0,
            bookmakers=("mbet",),
        )
        for index in range(5)
    ]

    update_lifetimes(tracked, boards, now, max_keys=2)

    assert len(tracked) == 2


def test_results_and_health_expose_the_same_metrics(monkeypatch):
    from fastapi.testclient import TestClient

    from server import api
    from server.app import app

    saved = dict(api._opportunity_by_mode)
    api._opportunity_by_mode["prematch"] = {
        "mode": "prematch",
        "boards": 10,
        "crossed": 2,
        "crossed_above_floor": 1,
        "actionable": 1,
        "crossing_rate_percent": 20.0,
        "zero_result_reason": "actionable",
    }
    try:
        client = TestClient(app)
        results = client.get("/api/results?mode=prematch").json()
        health = client.get("/api/health").json()

        assert results["opportunity_metrics"]["boards"] == 10
        assert results["opportunity_metrics"]["crossed"] == 2
        assert health["opportunity_metrics"]["prematch"]["actionable"] == 1
        assert health["opportunity_metrics"]["live"] == {}
    finally:
        api._opportunity_by_mode.clear()
        api._opportunity_by_mode.update(saved)


def test_metrics_store_persists_only_aggregates_and_crossing_keys(tmp_path, monkeypatch):
    from server import api

    path = tmp_path / "opportunity_metrics.json"
    monkeypatch.setattr(api, "_OPPORTUNITY_METRICS_FILE", str(path))
    saved_summary = dict(api._opportunity_by_mode)
    saved_lifetimes = {mode: dict(v) for mode, v in api._crossing_lifetimes.items()}
    api._opportunity_by_mode = {"prematch": {"boards": 3, "crossed": 1}}
    api._crossing_lifetimes = {
        "prematch": {"event|btts||full_time|full_time": {"first_crossed_at": "x"}},
        "live": {},
    }

    try:
        api._save_opportunity_metrics()
        payload = path.read_text(encoding="utf-8")
        assert '"boards":3' in payload
        assert "event|btts" in payload
        assert "matches" not in payload

        api._opportunity_by_mode = {}
        api._crossing_lifetimes = {"prematch": {}, "live": {}}
        api._load_opportunity_metrics()

        assert api._opportunity_by_mode["prematch"]["boards"] == 3
        assert "event|btts||full_time|full_time" in api._crossing_lifetimes["prematch"]
    finally:
        api._opportunity_by_mode = saved_summary
        api._crossing_lifetimes = saved_lifetimes


# --- M10-12: the boards that just missed ---

def _near(**over: Any) -> BoardObservation:
    board: dict[str, Any] = {
        "event_key": "event:1",
        "market_type": "btts",
        "line": "",
        "period": "full_time",
        "settlement": "full_time",
        "margin": 1.005,
        "profit_percent": -0.5,
        "bookmakers": ("mbet", "wwin"),
    }
    board.update(over)
    return BoardObservation(**board)


def test_near_misses_keep_only_the_band():
    boards = [
        _near(event_key="a", margin=0.98),
        _near(event_key="b", margin=1.0),
        _near(event_key="c", margin=1.005),
        _near(event_key="d", margin=1.01),
        _near(event_key="e", margin=1.0101),
    ]

    rows = near_misses(boards)

    assert [row["event_key"] for row in rows] == ["b", "c", "d"]
    assert [row["margin"] for row in rows] == [1.0, 1.005, 1.01]


def test_a_surebet_board_is_never_a_near_miss():
    assert near_misses([_near(margin=0.9999)]) == []


def test_near_misses_are_capped_and_deduplicated():
    many = [_near(event_key=f"event:{index}") for index in range(60)]
    assert len(near_misses(many)) == 50

    duplicate = [_near(margin=1.005), _near(margin=1.002)]
    rows = near_misses(duplicate)
    assert len(rows) == 1
    assert rows[0]["margin"] == 1.002


def test_a_near_miss_row_carries_no_price_and_no_link():
    expected = {
        "event_key", "home_team", "away_team", "league", "kickoff", "sport",
        "market_type", "line", "period", "settlement", "margin", "bookmakers",
    }

    rows = near_misses([_near()])

    assert set(rows[0]) == expected
    for forbidden in ("odds", "stake", "url", "destination"):
        assert forbidden not in rows[0]


# ─── M12-1: first seen ─────────────────────────────────────────────────────────


def test_first_seen_keeps_the_first_time():
    tracked: dict[str, dict[str, Any]] = {}
    first = _now()
    second = first + timedelta(minutes=15)

    update_first_seen(tracked, ["sb-1"], first)
    update_first_seen(tracked, ["sb-1"], second)

    assert tracked["sb-1"]["first"] == first.isoformat()
    assert tracked["sb-1"]["missed"] == 0


def test_a_new_id_starts_now():
    tracked: dict[str, dict[str, Any]] = {}
    now = _now()

    update_first_seen(tracked, ["sb-new"], now)

    assert tracked == {"sb-new": {"first": now.isoformat(), "missed": 0}}


def test_one_missed_scan_is_forgiven():
    tracked: dict[str, dict[str, Any]] = {}
    first = _now()
    scan_two = first + timedelta(minutes=10)
    scan_three = first + timedelta(minutes=20)

    update_first_seen(tracked, ["sb-1"], first)
    update_first_seen(tracked, [], scan_two)
    update_first_seen(tracked, ["sb-1"], scan_three)

    assert tracked["sb-1"]["first"] == first.isoformat()
    assert tracked["sb-1"]["missed"] == 0


def test_two_missed_scans_forget_the_id():
    tracked: dict[str, dict[str, Any]] = {}
    first = _now()
    later = first + timedelta(hours=1)

    update_first_seen(tracked, ["sb-1"], first)
    update_first_seen(tracked, [], first + timedelta(minutes=10))
    update_first_seen(tracked, [], first + timedelta(minutes=20))

    assert "sb-1" not in tracked

    # The id coming back starts a fresh record at the new time.
    update_first_seen(tracked, ["sb-1"], later)
    assert tracked["sb-1"]["first"] == later.isoformat()


def test_the_store_holds_only_recent_ids():
    tracked: dict[str, dict[str, Any]] = {}
    start = _now()

    update_first_seen(tracked, [f"sb-{index}" for index in range(100)], start)
    assert len(tracked) == 100

    update_first_seen(tracked, [], start + timedelta(minutes=10))
    update_first_seen(tracked, [], start + timedelta(minutes=20))

    assert tracked == {}
