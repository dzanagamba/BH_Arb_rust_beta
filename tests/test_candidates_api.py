"""Candidates review endpoints and health diagnostics."""

import asyncio
from datetime import datetime

import pytest
from fastapi.testclient import TestClient

from config.settings import BOOKMAKERS
from engine import deeplinks
from engine.deeplinks import declares_no_event_id, effective_deeplink_declarations
from engine.matcher import MatchMatcher
from models.schemas import CandidateReview, Match
from server import api
from server.app import app

client = TestClient(app)

# Read through the loader the gate itself uses, so the expectation cannot drift
# from the declarations it is about and needs no second copy of the config.
def _route_books() -> set[str]:
    return {
        book
        for book, entry in effective_deeplink_declarations(BOOKMAKERS).items()
        if entry["supports_event_id"] is True
    }


@pytest.fixture(autouse=True)
def reset_candidate_state(monkeypatch, tmp_path):
    original_pending = api.pending_candidates.copy()
    original_live_pending = api.pending_live_candidates.copy()
    original_report = api.cached_match_groups_report.copy()
    original_matches = api.cached_matches.copy()
    original_unmapped = api.unmapped_markets.copy()
    original_suppressed = dict(api._suppressed_candidates)
    api.pending_candidates.clear()
    api.pending_live_candidates.clear()
    api._suppressed_candidates.clear()
    # Clear at setup too: an opt-in replay earlier in the session (the
    # Mozzartbet HAR, under BH_ARB_TEST_BROWSER=1) records real unmapped
    # ids into the shared registry dict, and the exact-dict assertions in
    # this file must not answer with another test's observations.
    api.unmapped_markets.clear()
    monkeypatch.setattr(
        api, "SUPPRESSED_CANDIDATES_FILE", str(tmp_path / "suppressed_candidates.json")
    )
    yield
    api.pending_candidates.clear()
    api.pending_candidates.update(original_pending)
    api.pending_live_candidates.clear()
    api.pending_live_candidates.update(original_live_pending)
    api.cached_match_groups_report[:] = original_report
    api.cached_matches[:] = original_matches
    api.unmapped_markets.clear()
    api.unmapped_markets.update(original_unmapped)
    api._suppressed_candidates.clear()
    api._suppressed_candidates.update(original_suppressed)


def _candidate(
    candidate_id: str = "candidate-1",
    left_home: str = "Lech Poznan",
    left_away: str = "Thun",
    right_home: str = "Lech Pznan",
    right_away: str = "FC Thun",
) -> CandidateReview:
    """A candidate exactly as `run_scan` produces it: both sides, both spellings."""
    return _produced_candidate(candidate_id, left_home, left_away, right_home, right_away)


def _produced_candidate(
    candidate_id: str,
    left_home: str,
    left_away: str,
    right_home: str,
    right_away: str,
) -> CandidateReview:
    """Run the real producer so the endpoint tests never invent a shape."""
    matches = [
        _mapping_match("mdshop", left_home, left_away, "mdshop-1"),
        _mapping_match("mbet", right_home, right_away, "mbet-1"),
    ]
    produced = asyncio.run(api._collect_candidates(matches, MatchMatcher()))
    assert len(produced) == 1, produced
    candidate = next(iter(produced.values()))
    candidate.id = candidate_id
    return candidate


def _mapping_match(
    bookmaker: str,
    home_team: str,
    away_team: str,
    event_id: str,
) -> Match:
    kickoff = datetime(2026, 9, 25, 18, 0)
    return Match(
        bookmaker=bookmaker,
        home_team=home_team,
        away_team=away_team,
        league="Liga Evrope",
        kickoff=kickoff,
        event_id=event_id,
        url=f"https://example.test/{bookmaker}/{event_id}",
        deep_link_verified=True,
    )


def test_candidates_list_empty_initially():
    r = client.get("/api/candidates")
    assert r.status_code == 200
    assert r.json()["count"] == 0
    assert r.json()["candidates"] == []


def test_candidates_list_serializes_pending_candidates():
    candidate = _candidate()
    api.pending_live_candidates[candidate.id] = candidate

    r = client.get("/api/candidates?mode=live")

    assert r.status_code == 200
    body = r.json()
    assert body["count"] == 1
    assert body["candidates"][0]["id"] == candidate.id
    assert body["candidates"][0]["status"] == "pending"


def test_health_includes_new_diagnostics():
    matcher = MatchMatcher()
    groups = matcher.group_matches(
        [
            _mapping_match("mdshop", "Lech Poznan", "Opponent", "mdshop-1"),
            _mapping_match("mbet", "Lech P.", "Opponent", "mbet-1"),
        ]
    )
    report = matcher.get_match_report(groups)
    assert groups and groups[0].status == "verified"
    assert report and report[0]["status"] == "verified"
    api.cached_match_groups_report[:] = report
    api.cached_matches.extend(
        [
            {
                "bookmaker": "mdshop",
                "event_id": "verified",
                "deep_link_verified": True,
            },
            {
                "bookmaker": "mdshop",
                "event_id": "unverified",
                "deep_link_verified": False,
            },
            # A book that declares `supports_event_id: false` has no per-event
            # link to prove, so its unproven link is not what is holding a group
            # back. Counting it would report thousands of blockers that block
            # nothing.
            {
                "bookmaker": "wwin",
                "event_id": "no-route",
                "deep_link_verified": False,
            },
        ]
    )
    api.unmapped_markets["mdshop:424242"] = 2

    r = client.get("/api/health")

    assert r.status_code == 200
    body = r.json()
    assert body["verified_groups"] == 1
    assert body["unverified_links"] == 1
    assert body["unmapped_markets"] == {"mdshop:424242": 2}
    assert body["pending_candidates"] == 0
    for key in (
        "status",
        "scanning",
        "surebets_cached",
        "matches_cached",
        "live_surebets_cached",
        "live_matches_cached",
        "prematch",
        "live",
        "odds_ttl_sec",
        "deep_link_declarations",
    ):
        assert key in body


def test_health_counts_an_undeclared_books_link_as_a_blocker(monkeypatch):
    """`unverified_links` must use the gate's predicate, not `supports_event_id`.

    The two agree for every book that has a declaration, which is every book
    today, so the wrong one looked right. They part company on a book with **no**
    declaration, and that is the case the diagnostic exists for: the gate fails
    safe and refuses every group holding it, so an operator needs to see the
    count. Under `supports_event_id` a removed declaration reports
    `unverified_links: 0` while the gate blocks everything — the diagnostic goes
    dark exactly when it is needed.

    Driven by emptying the config cache the process already holds, which is the
    shape of the accident: a declaration is removed from the JSON, the process is
    not restarted, and both the gate and this counter are answering from the same
    old map. `_deeplink_cache` is the one piece of state both read, so emptying it
    takes the real code path rather than replacing the predicate under test.
    """
    api.cached_matches[:] = [
        {"bookmaker": "mdshop", "event_id": "declared-route", "deep_link_verified": False},
        {"bookmaker": "wwin", "event_id": "declared-no-route", "deep_link_verified": False},
        {"bookmaker": "mdshop", "event_id": "already-proven", "deep_link_verified": True},
        {"bookmaker": "mdshop", "event_id": "", "deep_link_verified": False},
    ]
    body = client.get("/api/health").json()
    assert body["unverified_links"] == 1, (
        "with the config as shipped, mdshop's unproven link is the only real blocker: "
        "wwin declares no route and the gate settles it from that declaration"
    )

    monkeypatch.setattr(deeplinks, "_deeplink_cache", {})
    assert not declares_no_event_id("mdshop"), "the premise: no book declares anything now"
    # M2-3: /api/health caches its summary for HEALTH_CACHE_SECONDS because the
    # walk over every cached match is not free (~16 ms at 6,600 matches). The
    # next poll after the TTL sees the new count; the test drops the cache
    # instead of waiting for it.
    api._reset_health_cache()
    dark = client.get("/api/health").json()
    assert dark["unverified_links"] == 2, (
        "with no declaration anywhere the gate blocks both unproven matches, so the count "
        f"must rise from 1 to 2 and not stay at {dark['unverified_links']}: reporting 1 "
        "here is the gate blocking everything while health says almost nothing is wrong"
    )


def test_health_echoes_the_declaration_map_the_gate_is_using():
    """The operative configuration has to be observable, not just the file on disk.

    `engine.deeplinks._deeplink_cache` is load-bearing for a safety gate, so the
    map the gate is using has to be observable. The declaration file now reloads
    when its mtime/size changes; the source fields say when the map was read and
    whether it still matches the file. The map below is built from the same cache
    the gate reads, so an operator can see the value in force.

    `supports_event_id` and `declared_no_event_id` are not complements, because a
    book that declares neither must fail safe — and `declared_no_event_id` alone
    cannot express "unconfigured", which is the state a removed declaration puts
    a book in.
    """
    body = client.get("/api/health").json()
    declarations = body["deep_link_declarations"]

    assert set(declarations) == set(BOOKMAKERS), (
        "health must report every configured book, including one the config does not "
        "cover, or a removed declaration is invisible"
    )
    for bookmaker, entry in declarations.items():
        assert set(entry) == {
            "loaded_at",
            "source_mtime",
            "stale",
            "configured",
            "supports_event_id",
            "declared_no_event_id",
        }, entry
        assert entry["loaded_at"] is not None
        assert entry["source_mtime"] is not None
        assert entry["stale"] is False
        assert entry["configured"] is True, f"{bookmaker} is configured and must say so"
        assert entry["supports_event_id"] in (True, False, None)
        if entry["supports_event_id"] is True:
            assert entry["declared_no_event_id"] is False
        else:
            assert entry["declared_no_event_id"] is (entry["supports_event_id"] is False)

    # The gate is reading the same thing, which is the only reason this is useful.
    for bookmaker, entry in declarations.items():
        assert entry["declared_no_event_id"] == declares_no_event_id(bookmaker), bookmaker
        assert entry["supports_event_id"] is (bookmaker in _route_books()), bookmaker

    # And the effective map, not the file: a book the gate cannot see is reported
    # as unconfigured rather than silently omitted, with the source provenance
    # attached to every entry.
    unseen = effective_deeplink_declarations(["never-declared-book"])["never-declared-book"]
    assert unseen["configured"] is False
    assert unseen["supports_event_id"] is None
    assert unseen["declared_no_event_id"] is False
    assert set(unseen) == {
        "loaded_at",
        "source_mtime",
        "stale",
        "configured",
        "supports_event_id",
        "declared_no_event_id",
    }


def test_approve_unknown_candidate_returns_404():
    r = client.post("/api/candidates/does-not-exist/approve")
    assert r.status_code == 404


def test_reject_unknown_candidate_returns_404():
    r = client.post("/api/candidates/does-not-exist/reject")
    assert r.status_code == 404






def test_candidates_carry_a_name_score_for_ranking():
    api.pending_candidates["c-1"] = _candidate("c-1")
    body = client.get("/api/candidates").json()
    assert 0 < body["candidates"][0]["name_score"] <= 100






def test_legacy_candidate_mutation_routes_are_gone():
    candidate = _candidate()
    api.pending_candidates[candidate.id] = candidate
    assert client.post(f"/api/candidates/{candidate.id}/approve").status_code == 404
    assert client.post(f"/api/candidates/{candidate.id}/reject").status_code == 404
    assert client.post("/api/candidates/approve-bulk", json={"ids": []}).status_code == 404


def test_candidate_queue_read_requires_api_key_when_configured(monkeypatch):
    candidate = _candidate()
    api.pending_candidates[candidate.id] = candidate
    monkeypatch.setattr(api, "API_KEY", "secret")

    assert client.get("/api/candidates").status_code == 401
    ok = client.get("/api/candidates", headers={"X-API-Key": "secret"})

    assert ok.status_code == 200
    assert ok.json()["total"] == 1


def test_candidate_queue_is_paginated_over_http():
    for index in range(3):
        candidate = _candidate(f"candidate-{index}")
        candidate.id = f"{index:016d}"
        api.pending_candidates[candidate.id] = candidate

    first = client.get("/api/candidates?limit=2&offset=0").json()
    rest = client.get("/api/candidates?limit=2&offset=2").json()

    assert first["total"] == 3 and first["count"] == 2 and first["limit"] == 2
    assert [c["id"] for c in first["candidates"]] == ["0000000000000000", "0000000000000001"]
    assert rest["offset"] == 2
    assert [c["id"] for c in rest["candidates"]] == ["0000000000000002"]


def test_candidate_queue_can_be_filtered_to_pairs_an_approval_clears():
    """The Review tab asks for this filter, and the counts must describe it.

    A full scan queues thousands of pairs and most are refused for a reason no
    human decision moves (a league gap, a kickoff no approval can shift, a name
    pair below the reviewed-alias floor). Showing those cards with an Approve
    button promises a fix that does not exist: approving writes an alias the gate
    will not honour and suppresses the pair forever. The filter is what makes the
    tab's sentence true, so the endpoint has to serve it and say how much of the
    queue it is not showing.
    """
    actionable = _candidate("actionable")
    unclosable = _candidate("unclosable").model_copy(
        update={
            "alias_actionable": False,
            "rule_rejections": ["league_mismatch", "kickoff_delta", "team_unresolved"],
        }
    )
    api.pending_candidates[actionable.id] = actionable
    api.pending_candidates[unclosable.id] = unclosable

    full = client.get("/api/candidates").json()
    filtered = client.get("/api/candidates?actionable_only=true").json()

    assert full["total"] == 2
    assert full["actionable_total"] == 1
    assert {c["id"] for c in full["candidates"]} == {"actionable", "unclosable"}

    assert filtered["total"] == 2, "the queue size is the same fact either way"
    assert filtered["actionable_total"] == 1
    assert [c["id"] for c in filtered["candidates"]] == ["actionable"]
    assert filtered["actionable_only"] is True




def test_candidate_payload_carries_both_sides_and_the_link_state():
    candidate = _candidate()
    api.pending_candidates[candidate.id] = candidate

    body = client.get("/api/candidates").json()["candidates"][0]

    assert body["side_a"]["home_team"] == "Lech Poznan"
    assert body["side_b"]["home_team"] == "Lech Pznan"
    assert body["team_positions"] == [
        {"position": "home", "team_a": "Lech Poznan", "team_b": "Lech Pznan"},
        {"position": "away", "team_a": "Thun", "team_b": "FC Thun"},
    ]
    assert body["link_blocked"] is False  # _mapping_match sets deep_link_verified
    assert body["alias_actionable"] is True


def test_live_and_prematch_queues_are_separate():
    prematch = _candidate()
    live = _candidate().model_copy(update={"id": "live-only-candidate"})
    api.pending_candidates[prematch.id] = prematch
    api.pending_live_candidates[live.id] = live
    try:
        prematch_ids = {c["id"] for c in client.get("/api/candidates").json()["candidates"]}
        live_body = client.get("/api/candidates?mode=live").json()
        assert prematch.id in prematch_ids and live.id not in prematch_ids
        assert live_body["mode"] == "live"
        assert [c["id"] for c in live_body["candidates"]] == [live.id]
        assert prematch.id in api.pending_candidates
    finally:
        api.pending_live_candidates.pop(live.id, None)
        api._suppressed_candidates.pop(live.id, None)
        api._suppressed_premises.pop(live.id, None)


def test_legacy_approval_routes_are_absent():
    assert client.post("/api/candidates/does-not-exist/approve").status_code == 404
    assert client.post("/api/candidates/does-not-exist/reject").status_code == 404
    assert client.post("/api/candidates/approve-bulk", json={"ids": []}).status_code == 404


# ─── The cap's denominator (M2-4) ─────────────────────────────────────────────


def _totals() -> dict[str, int]:
    """What a capped scan records: the found set and what survived the cap."""
    return {
        "found": 14249,
        "retained": 1,
        "dropped": 14248,
        "cap": 2000,
        "actionable_found": 473,
        "closeable_found": 300,
    }


def test_the_endpoint_reports_the_found_denominator_and_the_cap():
    """`total` is the retained queue; `found` says what the cap left out.

    Reporting only the retained size would read as "that is all there was",
    which is exactly the silent trim this row forbids.
    """
    candidate = _candidate()
    api.pending_candidates[candidate.id] = candidate
    api.candidate_totals["prematch"] = _totals()

    body = client.get("/api/candidates").json()

    assert body["total"] == 1
    assert body["retained"] == 1
    assert body["found"] == 14249
    assert body["dropped"] == 14248
    assert body["cap"] == 2000
    assert body["actionable_found"] == 473
    assert body["closeable_found"] == 300
    assert [row["id"] for row in body["candidates"]] == [candidate.id]


def test_health_serves_the_candidate_queue_denominator():
    api.candidate_totals["prematch"] = _totals()

    body = client.get("/api/health").json()

    queue = body["candidate_queue"]["prematch"]
    assert queue == _totals()
    assert body["pending_candidates"] == 0, "the retained queue is still the live one"


def test_a_history_row_keeps_the_found_count_and_names_the_retained_one(monkeypatch):
    """Old rows say `candidate_queue` = every pair the walk found; a capped row
    must stay comparable, so the retained size travels beside it."""
    candidate = _candidate()
    api.pending_candidates[candidate.id] = candidate
    api.candidate_totals["prematch"] = _totals()
    monkeypatch.setattr(api, "_save_history", lambda: None)
    monkeypatch.setattr(api, "_storage", None)
    api.scan_history.clear()

    api._append_history(0, "prematch")

    row = api.scan_history[0]
    assert row["candidate_queue"] == 14249
    assert row["candidate_actionable"] == 473
    assert row["candidate_retained"] == 1


def test_the_blocker_trend_point_carries_the_cap():
    candidate = _candidate()
    api.pending_candidates[candidate.id] = candidate
    api.candidate_totals["prematch"] = _totals()
    api._candidate_blocker_trend["prematch"].clear()

    api._record_candidate_trend("prematch", datetime(2026, 11, 8, 12, 0))

    point = api._candidate_blocker_trend["prematch"][-1]
    assert point["total"] == 14249
    assert point["retained"] == 1
    assert point["dropped"] == 14248
    assert point["cap"] == 2000
