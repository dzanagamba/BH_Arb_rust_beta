"""SR11-6: which failures count as "this machine, before any request"."""

from __future__ import annotations

from datetime import UTC, datetime

from scrapers.errors import (
    LocalSetupError,
    ScrapeError,
    ScrapeKind,
    classify_exception,
    is_local_setup_failure,
)


def test_setup_error_keeps_the_transport_kind():
    error = LocalSetupError(ScrapeKind.TRANSPORT, "browser launch failed")
    assert classify_exception(error) is ScrapeKind.TRANSPORT
    assert is_local_setup_failure(error)


def test_a_wrapped_setup_error_is_still_recognised():
    try:
        try:
            raise LocalSetupError(ScrapeKind.TRANSPORT, "browser launch failed")
        except ScrapeError as inner:
            raise ScrapeError(ScrapeKind.TRANSPORT, "admiralbet failed") from inner
    except ScrapeError as outer:
        assert is_local_setup_failure(outer)


def test_other_failures_are_not_setup_failures():
    assert not is_local_setup_failure(ScrapeError(ScrapeKind.TRANSPORT, "HTTP 503"))
    assert not is_local_setup_failure(RuntimeError("boom"))
    assert not is_local_setup_failure(None)


def _state(setup_failed: set[str], costs: dict, per_bookie: dict):
    from server import api

    state = api._ScrapeState(
        mode="prematch",
        is_live=False,
        scheduled=False,
        scan_started_at=datetime.now(UTC).replace(tzinfo=None),
        scan_costs=costs,
        status=api.ScanStatus(),
        book_matches={},
        per_bookie=per_bookie,
    )
    state.setup_failed |= setup_failed
    return state


def test_a_setup_failure_with_a_request_on_record_is_not_carried():
    from server import api

    state = _state(
        {"admiralbet", "wwin", "mozzartbet"},
        {"admiralbet": {"requests": None}, "wwin": {"requests": 3}, "mozzartbet": {}},
        {"mozzartbet": 0},
    )
    assert api._setup_only_failures(state) == {"admiralbet", "mozzartbet"}
