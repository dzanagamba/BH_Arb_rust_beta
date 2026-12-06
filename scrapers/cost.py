"""Per-book scan cost instrumentation (N1-3).

The scanner answers "what does a full scan cost?" with measured wall time,
browser-open time, request count, response bytes and an outcome per book. The
collector is a context variable so the shared HTTP/browser helpers can add to
the book currently being scraped without threading a parameter through every
parser.

Only counts, durations, sizes and outcome labels are kept. URLs, headers,
cookies and payloads are deliberately not part of the record.
"""

from __future__ import annotations

import time
from contextvars import ContextVar, Token
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any

from engine.timeutil import utcnow
from scrapers.errors import kind_for_outcome

OUTCOMES = ("success", "empty", "parse_error", "blocked", "skipped")


@dataclass
class BookCost:
    """Mutable collector for one book's attempt in one scan."""

    bookmaker: str
    mode: str
    uses_browser: bool
    started_at: datetime
    started_monotonic: float
    browser_seconds: float | None = None
    requests: int = 0
    bytes_known: int = 0
    bytes_seen: bool = False
    bytes_unavailable: bool = False
    outcome: str = "unknown"
    kind: str = ""
    note: str = ""
    matches: int = 0
    markets: int = 0
    # M10-16: listings the adapter dropped because they raised while parsing.
    # Dropping them is right (fail closed); counting them makes a parser bug
    # visible instead of leaving the book "ok" with part of its offer.
    parse_skipped: int = 0
    # SR11-7: a paginated list walk's size, when the adapter reports one.
    list_pages: int | None = None
    list_pages_read: int | None = None
    list_items: int | None = None
    missing: list[str] = field(default_factory=list)
    # Where the book's wall time went (per-request timing). Seconds summed over
    # every attempt: waiting for the book's rate-limit slot, the HTTP exchange
    # itself (send to body read), waiting for the shared parse worker, and the
    # parse work on it. Requests and parses overlap, so these do not add up to
    # ``wall_seconds``; they say which of the four a slow book is waiting on.
    limiter_wait_seconds: float = 0.0
    request_seconds: float = 0.0
    max_request_seconds: float = 0.0
    timed_requests: int = 0
    parse_wait_seconds: float = 0.0
    parse_seconds: float = 0.0
    parses: int = 0


_current: ContextVar[BookCost | None] = ContextVar("bh_book_cost", default=None)


def begin_book(
    bookmaker: str, mode: str, *, uses_browser: bool = False
) -> Token[BookCost | None]:
    """Start collecting for the book the current task is scraping."""
    return _current.set(
        BookCost(
            bookmaker=bookmaker,
            mode=mode,
            uses_browser=uses_browser,
            started_at=utcnow(),
            started_monotonic=time.perf_counter(),
        )
    )


def record_browser_seconds(seconds: float) -> None:
    """Add one browser-open interval to the active book, if any."""
    cost = _current.get()
    if cost is None:
        return
    cost.browser_seconds = (cost.browser_seconds or 0.0) + max(0.0, seconds)


def note_parse_skip() -> None:
    """Count one listing the active book's parser dropped (M10-16)."""
    cost = _current.get()
    if cost is not None:
        cost.parse_skipped += 1


def record_list_walk(total_pages: int | None, pages_read: int, items: int) -> None:
    """Record a list walk's declared pages, pages read and unique items (SR11-7)."""
    cost = _current.get()
    if cost is None:
        return
    cost.list_pages = total_pages
    cost.list_pages_read = pages_read
    cost.list_items = items


def current_parse_skipped() -> int:
    """Dropped listings so far for the book the current task is scraping."""
    cost = _current.get()
    return cost.parse_skipped if cost is not None else 0


# A book whose dropped share passes this gets one scan note (not a failure).
PARSE_SKIP_NOTE_RATE = 0.05


def parse_skip_note(name: str, skipped: int, matches: int) -> str | None:
    """The scan note for a book that dropped more than 5 % of its listings."""
    seen = skipped + max(0, matches)
    if skipped <= 0 or not seen or skipped / seen <= PARSE_SKIP_NOTE_RATE:
        return None
    return f"{name}: {skipped} listings could not be read ({skipped / seen:.0%})"


def record_request(response_bytes: int | None = None) -> None:
    """Count one HTTP request and its response size when it is measurable."""
    cost = _current.get()
    if cost is None:
        return
    cost.requests += 1
    if response_bytes is None:
        cost.bytes_unavailable = True
        return
    cost.bytes_known += max(0, int(response_bytes))
    cost.bytes_seen = True


def record_request_timing(limiter_wait: float, exchange: float) -> None:
    """Add one attempt's rate-limit wait and HTTP exchange time to the active book."""
    cost = _current.get()
    if cost is None:
        return
    exchange = max(0.0, exchange)
    cost.limiter_wait_seconds += max(0.0, limiter_wait)
    cost.request_seconds += exchange
    cost.max_request_seconds = max(cost.max_request_seconds, exchange)
    cost.timed_requests += 1


def record_parse_timing(wait: float, run: float) -> None:
    """Add one offloaded parse's queue wait and run time to the active book."""
    cost = _current.get()
    if cost is None:
        return
    cost.parse_wait_seconds += max(0.0, wait)
    cost.parse_seconds += max(0.0, run)
    cost.parses += 1


def _timing(cost: BookCost) -> dict[str, Any] | None:
    """The book's timing split, or ``None`` when nothing was timed."""
    if not cost.timed_requests and not cost.parses:
        return None
    return {
        "limiter_wait_seconds": round(cost.limiter_wait_seconds, 3),
        "request_seconds": round(cost.request_seconds, 3),
        "max_request_seconds": round(cost.max_request_seconds, 3),
        "timed_requests": cost.timed_requests,
        "parse_wait_seconds": round(cost.parse_wait_seconds, 3),
        "parse_seconds": round(cost.parse_seconds, 3),
        "parses": cost.parses,
    }


def response_bytes(response: Any) -> int | None:
    """Body size of an httpx response, or ``None`` when it is not readable."""
    try:
        return len(response.content)
    except Exception:  # noqa: BLE001 - size is best effort
        return None


def finish_book(
    outcome: str,
    *,
    kind: str | None = None,
    note: str = "",
    matches: int = 0,
    markets: int = 0,
) -> dict[str, Any] | None:
    """Close the active book and return its JSON-safe cost record.

    ``outcome`` is the historical label the dashboard already reads. ``kind`` is
    the shared taxonomy from :mod:`scrapers.errors`; when omitted it is derived
    from the outcome so direct callers and pre-taxonomy records stay readable.
    """
    cost = _current.get()
    if cost is None:
        return None
    _current.set(None)
    cost.outcome = outcome if outcome in OUTCOMES else "parse_error"
    cost.kind = kind or kind_for_outcome(cost.outcome).value
    cost.note = note
    cost.matches = max(0, int(matches))
    cost.markets = max(0, int(markets))
    cost.missing = _missing_reasons(cost)
    wall = round(max(0.0, time.perf_counter() - cost.started_monotonic), 3)
    browser = (
        round(cost.browser_seconds, 3)
        if cost.browser_seconds is not None
        else None
    )
    requests = cost.requests if cost.requests > 0 else None
    measured_bytes = cost.bytes_known if cost.bytes_seen else None
    return {
        "bookmaker": cost.bookmaker,
        "mode": cost.mode,
        "outcome": cost.outcome,
        "kind": cost.kind,
        "wall_seconds": wall,
        "browser_seconds": browser,
        "requests": requests,
        "bytes": measured_bytes,
        "matches": cost.matches,
        "markets": cost.markets,
        "parse_skipped": cost.parse_skipped,
        "list_pages": cost.list_pages,
        "list_pages_read": cost.list_pages_read,
        "list_items": cost.list_items,
        "missing": cost.missing,
        "note": cost.note,
        "timing": _timing(cost),
        "started_at": cost.started_at.isoformat(timespec="seconds"),
    }


def _elapsed_seconds(books: dict[str, dict[str, Any]]) -> float:
    """The scan's real duration: latest book finish − earliest book start.

    Every book record carries its start and its own duration (M10-8). Summing
    the durations reads as a duration but is not one — the books run
    concurrently — so this is the number an operator should read first.
    """
    starts: list[datetime] = []
    finishes: list[datetime] = []
    for record in books.values():
        raw = record.get("started_at")
        if not raw:
            continue
        try:
            started = datetime.fromisoformat(str(raw))
        except ValueError:
            continue
        wall = float(record.get("wall_seconds") or 0.0)
        starts.append(started)
        finishes.append(started + timedelta(seconds=wall))
    if not starts:
        return 0.0
    return max(0.0, (max(finishes) - min(starts)).total_seconds())


def _missing_reasons(cost: BookCost) -> list[str]:
    missing: list[str] = []
    if cost.outcome == "skipped":
        missing.append("browser_seconds: not attempted")
    elif cost.uses_browser:
        if cost.browser_seconds is None:
            missing.append("browser_seconds: browser open not measured")
    else:
        missing.append("browser_seconds: book does not use a browser")
    if cost.requests <= 0:
        missing.append("requests: not attempted or no request observed")
    if cost.bytes_seen is False:
        if cost.requests > 0:
            missing.append("bytes: response size unavailable")
        else:
            missing.append("bytes: not attempted")
    elif cost.bytes_unavailable:
        missing.append("bytes: some responses had no measurable size")
    return missing


def build_scan_report(
    mode: str,
    scan_time: datetime,
    books: dict[str, dict[str, Any]],
    *,
    loop_lag_seconds: float | None = None,
) -> dict[str, Any]:
    """Summarize one scan's per-book records with explicit denominators."""
    totals: dict[str, Any] = {
        "books": len(books),
        "success": 0,
        "empty": 0,
        "parse_error": 0,
        "blocked": 0,
        "skipped": 0,
        "kinds": {},
        # `wall_seconds` is the SUM of per-book seconds, not a duration: the
        # books run concurrently. M10-8 keeps the name for history and the CLI
        # and adds `book_seconds_sum` (the same number) and `elapsed_seconds`
        # (latest finish − earliest start), which is the scan's real duration.
        "wall_seconds": 0.0,
        "book_seconds_sum": 0.0,
        "elapsed_seconds": 0.0,
        # M10-8: how long the event loop was blocked during the scrape. None
        # when the scan did not run a probe (older records, offline builds).
        "loop_lag_max_seconds": loop_lag_seconds,
        "browser_seconds": 0.0,
        "browser_seconds_measured": False,
        "requests": 0,
        "requests_measured": False,
        "bytes": 0,
        "bytes_measured": False,
        "matches": 0,
        "markets": 0,
        "parse_skipped": 0,
    }
    for record in books.values():
        outcome = str(record.get("outcome") or "")
        if outcome in totals:
            totals[outcome] += 1
        kind = str(record.get("kind") or kind_for_outcome(outcome).value)
        totals["kinds"][kind] = totals["kinds"].get(kind, 0) + 1
        totals["wall_seconds"] += float(record.get("wall_seconds") or 0.0)
        browser = record.get("browser_seconds")
        if browser is not None:
            totals["browser_seconds"] += float(browser)
            totals["browser_seconds_measured"] = True
        requests = record.get("requests")
        if requests is not None:
            totals["requests"] += int(requests)
            totals["requests_measured"] = True
        measured = record.get("bytes")
        if measured is not None:
            totals["bytes"] += int(measured)
            totals["bytes_measured"] = True
        totals["matches"] += int(record.get("matches") or 0)
        totals["markets"] += int(record.get("markets") or 0)
        totals["parse_skipped"] += int(record.get("parse_skipped") or 0)

    totals["wall_seconds"] = round(totals["wall_seconds"], 3)
    totals["book_seconds_sum"] = totals["wall_seconds"]
    totals["elapsed_seconds"] = round(_elapsed_seconds(books), 3)
    totals["kinds"] = dict(sorted(totals["kinds"].items()))
    totals["browser_seconds"] = (
        round(totals["browser_seconds"], 3)
        if totals["browser_seconds_measured"]
        else None
    )
    totals["requests"] = totals["requests"] if totals["requests_measured"] else None
    totals["bytes"] = totals["bytes"] if totals["bytes_measured"] else None
    totals["seconds_per_match"] = (
        round(totals["wall_seconds"] / totals["matches"], 4)
        if totals["matches"]
        else None
    )
    totals["requests_per_match"] = (
        round(totals["requests"] / totals["matches"], 4)
        if totals["requests"] is not None and totals["matches"]
        else None
    )
    totals["bytes_per_match"] = (
        round(totals["bytes"] / totals["matches"], 2)
        if totals["bytes"] is not None and totals["matches"]
        else None
    )
    return {
        "mode": mode,
        "scan_time": scan_time.isoformat(timespec="seconds"),
        "books": books,
        "totals": totals,
    }
