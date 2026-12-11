"""P0-7: feed-integrity scorecard and stale-book quarantine.

Quarantine is a price-source restriction, not a certainty verdict. These tests
build synthetic books with real complete sets, score them, and prove the priced
legs can no longer come from a quarantined book.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Literal

from engine.arbitrage import ArbitrageEngine
from engine.feed_integrity import (
    compute_feed_integrity,
    priceable_groups,
    quarantined_books,
)
from models.schemas import Market, MarketType, Match, MatchGroup, OddsValue

BOOKMAKERS = {"mbet": "MBet", "wwin": "WWIN"}


def _now() -> datetime:
    return datetime.now(UTC).replace(tzinfo=None)


def _match(
    bookmaker: str,
    gg: float,
    ng: float,
    *,
    fetched_at: datetime | None = None,
) -> Match:
    return Match(
        bookmaker=bookmaker,
        home_team="Sarajevo",
        away_team="Zeljeznicar",
        league="Premijer Liga BiH",
        kickoff=_now() + timedelta(hours=3),
        fetched_at=fetched_at or _now(),
        markets=[
            Market(
                market_type=MarketType.BTTS,
                odds=[OddsValue(label="GG", value=gg), OddsValue(label="NG", value=ng)],
            )
        ],
    )


def _group(
    matches: list[Match],
    status: Literal["verified", "suggested", "rejected"] = "verified",
) -> MatchGroup:
    return MatchGroup(
        status=status,
        canonical_home="sarajevo",
        canonical_away="zeljeznicar",
        league="premier_liga_bih",
        kickoff=_now() + timedelta(hours=3),
        matches=matches,
    )


def _score(
    matches: list[Match],
    groups: list[MatchGroup],
    *,
    previous: dict[str, dict] | None = None,
    now: datetime | None = None,
) -> dict[str, dict]:
    return compute_feed_integrity(
        mode="prematch",
        bookmakers=BOOKMAKERS,
        matches=matches,
        groups=groups,
        progress={book: "done" for book in BOOKMAKERS},
        counts={book: sum(1 for m in matches if m.bookmaker == book) for book in BOOKMAKERS},
        errors=[],
        previous=previous or {},
        now=now or _now(),
        ttl_sec=600,
    )


def test_stale_book_is_quarantined_and_cannot_supply_a_priced_leg():
    stale = _match("mbet", 2.10, 1.90, fetched_at=_now() - timedelta(minutes=30))
    fresh = _match("wwin", 1.90, 2.10)
    group = _group([stale, fresh])

    # The same prices with a fresh fetch do cross; removing the stale book
    # leaves no arb. The control keeps the negative from being vacuous.
    control = _group([stale.model_copy(update={"fetched_at": _now()}), fresh])
    assert ArbitrageEngine().find_surebets([control], min_profit=0.5), (
        "the fixture must produce a surebet before quarantine, or the negative is vacuous"
    )
    scorecard = _score([stale, fresh], [group])

    assert scorecard["mbet"]["state"] == "quarantined"
    assert "stale_prices" in scorecard["mbet"]["reasons"]
    assert scorecard["wwin"]["state"] == "healthy"
    assert quarantined_books(scorecard) == {"mbet"}

    priced_groups = priceable_groups([group], quarantined_books(scorecard))
    assert all(m.bookmaker != "mbet" for g in priced_groups for m in g.matches)
    assert ArbitrageEngine().find_surebets(priced_groups, min_profit=0.5) == []


def test_a_complete_set_below_one_is_quarantined():
    broken = _match("mbet", 2.10, 2.10)  # 1/2.10 + 1/2.10 = 0.952
    peer = _match("wwin", 1.90, 1.90)
    group = _group([broken, peer])

    scorecard = _score([broken, peer], [group])

    assert scorecard["mbet"]["metrics"]["own_margin_violations"] == 1
    assert scorecard["mbet"]["state"] == "quarantined"
    assert "own_margin_below_one" in scorecard["mbet"]["reasons"]
    assert scorecard["wwin"]["state"] == "healthy"


def test_recovery_needs_consecutive_clean_scans_not_one_lucky_scan():
    healthy = _match("mbet", 1.90, 1.90)
    group = _group([healthy])
    previous = {
        "mbet": {
            "state": "quarantined",
            "consecutive_healthy_scans": 0,
            "consecutive_unhealthy_scans": 2,
        }
    }
    now = _now()

    first = _score([healthy], [group], previous=previous, now=now)
    assert first["mbet"]["state"] == "quarantined"
    assert first["mbet"]["consecutive_healthy_scans"] == 1
    assert "recovering" in first["mbet"]["reasons"]

    second = _score([healthy], [group], previous=first, now=now + timedelta(minutes=1))
    assert second["mbet"]["state"] == "quarantined"
    assert second["mbet"]["consecutive_healthy_scans"] == 2

    third = _score([healthy], [group], previous=second, now=now + timedelta(minutes=2))
    assert third["mbet"]["state"] == "healthy"
    assert third["mbet"]["consecutive_healthy_scans"] == 3
    assert third["mbet"]["reasons"] == []


def test_quarantine_does_not_change_the_certainty_group():
    stale = _match("mbet", 2.10, 1.90, fetched_at=_now() - timedelta(minutes=30))
    fresh = _match("wwin", 1.90, 2.10)
    group = _group([stale, fresh], status="verified")
    before = group.model_copy(deep=True)

    scorecard = _score([stale, fresh], [group])
    priced = priceable_groups([group], quarantined_books(scorecard))

    assert group == before, "scoring and leg filtering must not mutate the gate's group"
    assert group.status == "verified"
    assert len(priced[0].matches) == 1
    assert priced[0].status == "verified"


def test_every_enabled_book_has_a_state_and_a_reason():
    matches = [_match("mbet", 1.90, 1.90)]
    group = _group(matches)

    scorecard = _score(matches, [group])

    assert set(scorecard) == set(BOOKMAKERS)
    for entry in scorecard.values():
        assert entry["state"] in {"healthy", "degraded", "quarantined"}
        assert "reason" in entry
        assert "metrics" in entry
        assert "history" in entry


def test_results_and_health_expose_the_scorecard(monkeypatch):
    from fastapi.testclient import TestClient

    from server import api
    from server.app import app

    entry = {
        "bookmaker": "mbet",
        "name": "MBet",
        "state": "quarantined",
        "reasons": ["stale_prices"],
        "reason": "stale_prices",
        "scan_time": "2026-11-04T12:00:00",
    }
    saved = {mode: dict(books) for mode, books in api._feed_integrity.items()}
    api._feed_integrity["prematch"] = {"mbet": entry}
    try:
        client = TestClient(app)
        results = client.get("/api/results?mode=prematch").json()
        health = client.get("/api/health").json()

        assert results["feed_integrity"]["quarantined"] == ["mbet"]
        assert results["feed_integrity"]["books"]["mbet"]["reasons"] == ["stale_prices"]
        assert health["feed_integrity"]["prematch"]["quarantined"] == ["mbet"]
    finally:
        api._feed_integrity["prematch"] = saved["prematch"]


# --- SR11-6: a local setup failure carries the book's state forward -----------


def _scan(
    matches: list[Match],
    *,
    previous: dict[str, dict],
    now: datetime,
    failed: dict[str, str] | None = None,
    not_observed: set[str] | None = None,
) -> dict[str, dict]:
    """One scan in which the books in ``failed`` raised (no listings)."""
    failed = failed or {}
    return compute_feed_integrity(
        mode="prematch",
        bookmakers=BOOKMAKERS,
        matches=matches,
        groups=[_group(matches)] if matches else [],
        progress={book: ("error" if book in failed else "done") for book in BOOKMAKERS},
        counts={book: sum(1 for m in matches if m.bookmaker == book) for book in BOOKMAKERS},
        errors=[f"{BOOKMAKERS[book]}: {text}" for book, text in failed.items()],
        previous=previous,
        now=now,
        ttl_sec=600,
        not_observed=not_observed,
    )


def _healthy_pair() -> list[Match]:
    return [_match("mbet", 1.90, 1.90), _match("wwin", 1.90, 1.90)]


def test_setup_failure_between_healthy_scans_keeps_the_book_healthy():
    now = _now()
    first = _scan(_healthy_pair(), previous={}, now=now)
    assert first["wwin"]["state"] == "healthy"
    streak = first["wwin"]["consecutive_healthy_scans"]

    second = _scan(
        [_match("mbet", 1.90, 1.90)],
        previous=first,
        now=now + timedelta(minutes=1),
        failed={"wwin": "browser launch failed: Executable doesn't exist"},
        not_observed={"wwin"},
    )
    assert second["wwin"]["state"] == "healthy"
    assert second["wwin"]["consecutive_healthy_scans"] == streak
    assert second["wwin"]["consecutive_unhealthy_scans"] == 0
    assert second["wwin"]["reasons"] == ["not_observed"]
    assert second["wwin"]["history"][-1]["reasons"] == ["not_observed"]
    assert second["wwin"]["metrics"]["matches"] == 0
    assert second["wwin"]["last_successful_scan"] == first["wwin"]["last_successful_scan"]

    third = _scan(_healthy_pair(), previous=second, now=now + timedelta(minutes=2))
    assert third["wwin"]["state"] == "healthy"
    assert "recovering" not in third["wwin"]["reasons"]
    assert quarantined_books(third) == set()


def test_http_failure_between_healthy_scans_still_recovers_over_three_scans():
    now = _now()
    first = _scan(_healthy_pair(), previous={}, now=now)
    failed = _scan(
        [_match("mbet", 1.90, 1.90)],
        previous=first,
        now=now + timedelta(minutes=1),
        failed={"wwin": "HTTP 503"},
    )
    assert failed["wwin"]["state"] == "quarantined"

    scorecard = failed
    for step in range(1, 4):
        scorecard = _scan(
            _healthy_pair(), previous=scorecard, now=now + timedelta(minutes=1 + step)
        )
        if step < 3:
            assert scorecard["wwin"]["state"] == "quarantined"
            assert "recovering" in scorecard["wwin"]["reasons"]
    assert scorecard["wwin"]["state"] == "healthy"


def test_setup_failure_during_recovery_keeps_the_streak_where_it_was():
    now = _now()
    previous = {
        "wwin": {
            "state": "quarantined",
            "reasons": ["recovering"],
            "consecutive_healthy_scans": 1,
            "consecutive_unhealthy_scans": 0,
        }
    }
    carried = _scan(
        [_match("mbet", 1.90, 1.90)],
        previous=previous,
        now=now,
        failed={"wwin": "browser launch failed"},
        not_observed={"wwin"},
    )
    assert carried["wwin"]["state"] == "quarantined"
    assert carried["wwin"]["consecutive_healthy_scans"] == 1
    assert carried["wwin"]["reasons"] == ["not_observed", "recovering"]
    assert quarantined_books(carried) == {"wwin"}


# --- C1: a book that always misses peer markets can still recover --------------

THREE_BOOKS = {"mbet": "MBet", "wwin": "WWIN", "sportplus": "SportPlus"}


def _btts(gg: float, ng: float) -> Market:
    return Market(
        market_type=MarketType.BTTS,
        odds=[OddsValue(label="GG", value=gg), OddsValue(label="NG", value=ng)],
    )


def _one_x_two() -> Market:
    return Market(
        market_type=MarketType.MATCH_RESULT,
        odds=[
            OddsValue(label="1", value=2.0),
            OddsValue(label="X", value=3.4),
            OddsValue(label="2", value=3.6),
        ],
    )


def _listing(bookmaker: str, markets: list[Market]) -> Match:
    listing = _match(bookmaker, 1.90, 1.90)
    listing.markets = markets
    return listing


def _three_book_scan(
    mbet_gg_ng: tuple[float, float], *, previous: dict[str, dict], now: datetime
) -> dict[str, dict]:
    """wwin and sportplus publish BTTS and 1X2; mbet publishes BTTS only.

    1X2 is expected from mbet (two peer sources publish it), so mbet misses
    1 of 2 expected families every scan: missing rate 0.5 > 0.35, the
    ``missing_markets`` warning MaxBet, Formula and EVLBet carry.
    """
    matches = [
        _listing("mbet", [_btts(*mbet_gg_ng)]),
        _listing("wwin", [_btts(1.90, 1.90), _one_x_two()]),
        _listing("sportplus", [_btts(1.90, 1.90), _one_x_two()]),
    ]
    return compute_feed_integrity(
        mode="prematch",
        bookmakers=THREE_BOOKS,
        matches=matches,
        groups=[_group(matches)],
        progress={book: "done" for book in THREE_BOOKS},
        counts={book: 1 for book in THREE_BOOKS},
        errors=[],
        previous=previous,
        now=now,
        ttl_sec=600,
    )


def _quarantined_mbet() -> dict[str, dict]:
    return {
        "mbet": {
            "state": "quarantined",
            "reasons": ["stale_prices"],
            "consecutive_healthy_scans": 0,
            "consecutive_unhealthy_scans": 1,
        }
    }


def test_missing_markets_alone_does_not_trap_a_book_in_quarantine():
    now = _now()
    scorecard = _quarantined_mbet()
    for step in range(1, 4):
        scorecard = _three_book_scan(
            (1.90, 1.90), previous=scorecard, now=now + timedelta(minutes=step)
        )
        assert scorecard["mbet"]["metrics"]["missing_rate"] == 0.5
        assert scorecard["mbet"]["consecutive_healthy_scans"] == step
        if step < 3:
            assert scorecard["mbet"]["state"] == "quarantined"
            assert scorecard["mbet"]["reasons"] == ["recovering", "missing_markets"]
    # Recovered, and judged like any unquarantined book: degraded (priced)
    # with the warning still shown, never "healthy".
    assert scorecard["mbet"]["state"] == "degraded"
    assert scorecard["mbet"]["reasons"] == ["missing_markets"]
    assert quarantined_books(scorecard) == set()

    # The next scan with the same warning stays degraded, as before C1.
    after = _three_book_scan((1.90, 1.90), previous=scorecard, now=now + timedelta(minutes=4))
    assert after["mbet"]["state"] == "degraded"


def test_an_outlier_warning_still_resets_the_recovery_streak():
    now = _now()
    recovering = _three_book_scan(
        (1.90, 1.90), previous=_quarantined_mbet(), now=now + timedelta(minutes=1)
    )
    assert recovering["mbet"]["consecutive_healthy_scans"] == 1

    # GG 1.30 / NG 3.50 is far from the peers' 1.90 / 1.90: an outlier on one
    # comparable market, below the 10 needed to quarantine, so a warning.
    outlier = _three_book_scan((1.30, 3.50), previous=recovering, now=now + timedelta(minutes=2))
    assert "outlier_rate" in outlier["mbet"]["reasons"]
    assert outlier["mbet"]["state"] == "quarantined"
    assert outlier["mbet"]["consecutive_healthy_scans"] == 0


def test_setup_failure_without_a_previous_entry_keeps_todays_rule():
    scorecard = _scan(
        [_match("mbet", 1.90, 1.90)],
        previous={},
        now=_now(),
        failed={"wwin": "browser launch failed"},
        not_observed={"wwin"},
    )
    assert scorecard["wwin"]["state"] == "quarantined"
    assert "not_observed" not in scorecard["wwin"]["reasons"]
