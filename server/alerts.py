"""Operator alerts with dedupe, retry and a null transport (P1-5).

An unattended scanner needs to say when something changed: a new surebet above
the operator's threshold, a feed that went stale, a book that keeps failing, or
the process crossing a resource budget. Sending that from the scan path would
make bookmaker latency and a webhook outage part of the scan result, so this
module only decides ``what`` to say. A single background worker does the
network I/O, retries transient failures, and cannot raise into a scan.

The default is a null transport: a fresh checkout sends nothing. Webhook and
Telegram transports are built from environment values in
:func:`configured_alert_manager`; secrets are never logged or exposed by the
health endpoint.

D4: a scan's new surebets go out as one message (:meth:`AlertManager.notify_surebets`)
carrying kickoff, the rounded stake split, the oldest leg's price age and each
leg's link. The "already alerted" record is kept per surebet signature and,
when the manager has a state path, survives a restart.
"""

from __future__ import annotations

import hashlib
import json
import logging
import queue
import threading
import time
import urllib.parse
import urllib.request
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any, Protocol
from zoneinfo import ZoneInfo

from config.settings import (
    ALERT_DEDUPE_MINUTES,
    ALERT_MIN_PROFIT_PERCENT,
    ALERT_RETRY_ATTEMPTS,
    ALERT_RETRY_BASE_SECONDS,
    ALERT_TELEGRAM_BOT_TOKEN,
    ALERT_TELEGRAM_CHAT_ID,
    ALERT_WEBHOOK_URL,
    DEFAULT_INVESTMENT,
)
from engine.pricing_invariant import rounded_stakes
from engine.timeutil import naive_utc, utcnow
from server.json_store import atomic_write_json, read_json
from server.observability import current_rss_bytes, metrics

logger = logging.getLogger(__name__)

# Kickoffs are stored as naive UTC; the operator reads Sarajevo wall-clock time.
_LOCAL_TZ = ZoneInfo("Europe/Sarajevo")
_WEEKDAYS = ("Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun")
# The dashboard's default stake rounding (whole KM, `stakeRounding` in app.js).
ALERT_STAKE_ROUNDING = "1"
# Telegram rejects a message over 4096 characters. A batch lists at most this
# many surebets; the rest stay un-recorded and go out with the next scan.
MAX_SUREBETS_PER_MESSAGE = 8
_TELEGRAM_TEXT_LIMIT = 4000


@dataclass(frozen=True)
class Alert:
    """One operator-facing message.

    ``signature`` is the stable dedupe key. ``body`` never contains an API key,
    a webhook token or a full scan payload; it is built from the same labels the
    dashboard shows. ``members`` are the per-surebet signatures a batched
    message stands for: a delivery that fails forgets them all, so the next
    scan retries them. ``data`` is the structured form the webhook also sends.
    """

    kind: str
    signature: str
    title: str
    body: str
    mode: str = ""
    members: tuple[str, ...] = ()
    data: Mapping[str, Any] | None = field(default=None, compare=False, hash=False)


class AlertTransport(Protocol):
    name: str

    def send(self, alert: Alert) -> None: ...


class NullTransport:
    """The default transport: accepts an alert and does nothing."""

    name = "null"

    def send(self, alert: Alert) -> None:
        return None


class WebhookTransport:
    """POST one JSON object to an operator-provided webhook URL."""

    name = "webhook"

    def __init__(self, url: str, timeout: float = 10.0) -> None:
        self._url = url
        self._timeout = timeout

    def __repr__(self) -> str:
        return "WebhookTransport(<configured>)"

    def send(self, alert: Alert) -> None:
        document: dict[str, Any] = {
            "kind": alert.kind,
            "signature": alert.signature,
            "mode": alert.mode,
            "title": alert.title,
            "message": alert.body,
        }
        if alert.data is not None:
            document["data"] = dict(alert.data)
        payload = json.dumps(document, ensure_ascii=False, default=str).encode("utf-8")
        request = urllib.request.Request(
            self._url,
            data=payload,
            method="POST",
            headers={
                "Content-Type": "application/json",
                "User-Agent": "BH_Arb-alerts/1",
            },
        )
        # The URL is operator-supplied and may be an internal HTTP endpoint.
        # Bandit B310 is accepted and documented in docs/CI.md.
        with urllib.request.urlopen(request, timeout=self._timeout) as response:  # nosec B310
            response.read(1024)


class TelegramTransport:
    """Send one Telegram message through the Bot API."""

    name = "telegram"

    def __init__(self, bot_token: str, chat_id: str, timeout: float = 10.0) -> None:
        self._bot_token = bot_token
        self._chat_id = chat_id
        self._timeout = timeout

    def __repr__(self) -> str:
        return "TelegramTransport(<configured>)"

    def send(self, alert: Alert) -> None:
        # The token is part of the Bot API URL, so the URL (and the raw
        # exception text that may repeat it) is never logged.
        url = f"https://api.telegram.org/bot{self._bot_token}/sendMessage"
        payload = urllib.parse.urlencode(
            {
                "chat_id": self._chat_id,
                "text": telegram_text(alert),
                "disable_web_page_preview": "true",
            }
        ).encode("utf-8")
        request = urllib.request.Request(
            url,
            data=payload,
            method="POST",
            headers={"User-Agent": "BH_Arb-alerts/1"},
        )
        # Fixed Telegram HTTPS endpoint; B310 is accepted in docs/CI.md.
        with urllib.request.urlopen(request, timeout=self._timeout) as response:  # nosec B310
            response.read(1024)


def _sha(parts: Iterable[object]) -> str:
    raw = json.dumps(list(parts), ensure_ascii=False, separators=(",", ":"), default=str)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:16]


def surebet_signature(surebet: Mapping[str, Any]) -> str:
    """A stable key for match + market + legs + one-point profit bucket.

    The odds themselves are deliberately excluded: a price that moves a few
    ticks inside the same bucket is the same opportunity, and re-alerting on it
    would train the operator to ignore alerts.
    """
    profit = float(surebet.get("profit_percent") or 0.0)
    bucket = int(profit // 1.0)
    legs = []
    for leg in surebet.get("stakes") or []:
        if not isinstance(leg, Mapping):
            continue
        legs.append(
            [
                str(leg.get("bookmaker") or ""),
                str(leg.get("outcome_label") or ""),
                str(leg.get("line") or ""),
                str(leg.get("selection") or ""),
            ]
        )
    return _sha(
        [
            "surebet",
            str(surebet.get("home_team") or ""),
            str(surebet.get("away_team") or ""),
            str(surebet.get("league") or ""),
            str(surebet.get("kickoff") or ""),
            str(surebet.get("market_type") or ""),
            sorted(legs),
            bucket,
        ]
    )


def telegram_text(alert: Alert) -> str:
    """The Telegram message text, kept under the Bot API's length limit."""
    text = f"{alert.title}\n{alert.body}"
    if len(text) > _TELEGRAM_TEXT_LIMIT:
        text = text[: _TELEGRAM_TEXT_LIMIT - 1] + "…"
    return text


def _as_naive_utc(value: object) -> datetime | None:
    """A stored timestamp (datetime or ISO string) as naive UTC, else ``None``."""
    if isinstance(value, datetime):
        return naive_utc(value)
    if isinstance(value, str) and value:
        try:
            return naive_utc(datetime.fromisoformat(value.replace("Z", "+00:00")))
        except ValueError:
            return None
    return None


def format_kickoff(value: object) -> str:
    """Kickoff in Sarajevo wall-clock time, e.g. ``Sat 12.12. 18:00``."""
    kickoff = _as_naive_utc(value)
    if kickoff is None:
        return "kickoff unknown"
    local = kickoff.replace(tzinfo=UTC).astimezone(_LOCAL_TZ)
    return f"{_WEEKDAYS[local.weekday()]} {local:%d.%m. %H:%M}"


def format_age(seconds: float) -> str:
    seconds = max(0.0, seconds)
    if seconds < 90:
        return f"{seconds:.0f}s"
    if seconds < 90 * 60:
        return f"{seconds / 60:.0f} min"
    return f"{seconds / 3600:.1f} h"


def oldest_price_age_seconds(
    surebet: Mapping[str, Any], now: datetime
) -> float | None:
    """Age of the oldest leg's price, from each stake's ``fetched_at``.

    Falls back to the surebet's ``odds_fetched_at`` (the oldest leg's fetch
    time) when no leg carries its own; ``None`` when neither is known.
    """
    times = [
        stamp
        for leg in surebet.get("stakes") or []
        if isinstance(leg, Mapping)
        and (stamp := _as_naive_utc(leg.get("fetched_at"))) is not None
    ]
    if not times:
        fallback = _as_naive_utc(surebet.get("odds_fetched_at"))
        if fallback is None:
            return None
        times = [fallback]
    return max(0.0, (naive_utc(now) - min(times)).total_seconds())


def _leg_link(leg: Mapping[str, Any]) -> tuple[str, str]:
    """The leg's destination URL and its honest rung (``kind``), if any."""
    destination = leg.get("destination")
    if not isinstance(destination, Mapping):
        return "", ""
    url = str(destination.get("url") or "")
    if not url.startswith(("https://", "http://")):
        return "", ""
    return url, str(destination.get("kind") or "")


def surebet_summary(
    surebet: Mapping[str, Any],
    *,
    now: datetime | None = None,
    investment: float = DEFAULT_INVESTMENT,
    rounding: str = ALERT_STAKE_ROUNDING,
) -> tuple[str, dict[str, Any]]:
    """The message lines and structured data for one surebet (D4).

    The stake split is :func:`engine.pricing_invariant.rounded_stakes` over
    the served legs' odds, the same split the dashboard shows at its default
    rounding; ``min_return`` is that split's worst outcome.
    """
    clock = utcnow() if now is None else now
    profit = float(surebet.get("profit_percent") or 0.0)
    home = str(surebet.get("home_team") or "?")
    away = str(surebet.get("away_team") or "?")
    market = str(surebet.get("market_type") or "?")
    league = str(surebet.get("league") or "unknown league")
    legs = [leg for leg in surebet.get("stakes") or [] if isinstance(leg, Mapping)]
    odds = [float(leg.get("odds") or 0.0) for leg in legs]
    split = (
        rounded_stakes(odds, investment, rounding)
        if legs and all(price > 1.0 for price in odds)
        else []
    )
    if len(split) != len(legs):
        split = []
    age = oldest_price_age_seconds(surebet, clock)
    kickoff = format_kickoff(surebet.get("kickoff"))

    lines = [
        f"{profit:.2f}% | {home} - {away}",
        f"{league} | {market} | {kickoff}",
    ]
    leg_data: list[dict[str, Any]] = []
    for index, leg in enumerate(legs):
        stake = split[index] if split else None
        url, link_kind = _leg_link(leg)
        text = (
            f"{leg.get('bookmaker', '?')}: {leg.get('outcome_label', '?')} "
            f"@ {odds[index]:.2f}"
        )
        if stake is not None:
            text += f" → {stake:.0f} KM" if rounding != "exact" else f" → {stake:.2f} KM"
        if url:
            text += f"\n  {url}"
        lines.append(text)
        leg_data.append(
            {
                "bookmaker": str(leg.get("bookmaker") or ""),
                "outcome_label": str(leg.get("outcome_label") or ""),
                "odds": odds[index],
                "stake": stake,
                "url": url,
                "link_kind": link_kind,
            }
        )
    min_return = (
        min(stake * price for stake, price in zip(split, odds, strict=True))
        if split
        else None
    )
    footer = []
    if split and min_return is not None:
        footer.append(f"stake {sum(split):.0f} KM → min return {min_return:.2f} KM")
    footer.append(
        f"oldest price {format_age(age)}" if age is not None else "price age unknown"
    )
    lines.append(" | ".join(footer))
    data = {
        "id": str(surebet.get("id") or ""),
        "home_team": home,
        "away_team": away,
        "league": league,
        "market_type": market,
        "kickoff": str(surebet.get("kickoff") or ""),
        "profit_percent": profit,
        "oldest_price_age_seconds": None if age is None else round(age, 1),
        "stake_total": sum(split) if split else None,
        "min_return": None if min_return is None else round(min_return, 2),
        "legs": leg_data,
    }
    return "\n".join(lines), data


def surebet_alert(
    surebet: Mapping[str, Any],
    *,
    mode: str,
    min_profit_percent: float,
    now: datetime | None = None,
) -> Alert | None:
    """Build an alert for one surebet, or ``None`` below the threshold."""
    profit = float(surebet.get("profit_percent") or 0.0)
    if profit < min_profit_percent:
        return None
    home = str(surebet.get("home_team") or "?")
    away = str(surebet.get("away_team") or "?")
    body, data = surebet_summary(surebet, now=now)
    return Alert(
        kind="surebet",
        signature=surebet_signature(surebet),
        title=f"{profit:.2f}% surebet: {home} - {away}",
        body=body,
        mode=mode,
        data=data,
    )


def surebet_batch_alert(
    alerts: Sequence[Alert], *, mode: str, held_back: int = 0
) -> Alert | None:
    """Fold one scan's surebet alerts into a single message (D4).

    ``held_back`` counts new surebets left out to keep the message short; they
    are not recorded as alerted, so the next scan sends them.
    """
    if not alerts:
        return None
    best = max(
        float((alert.data or {}).get("profit_percent") or 0.0) for alert in alerts
    )
    count = len(alerts) + held_back
    title = (
        alerts[0].title
        if count == 1
        else f"{count} new surebets (best {best:.2f}%) — {mode}"
    )
    body = "\n\n".join(alert.body for alert in alerts)
    if held_back:
        body += f"\n\n+{held_back} more on the dashboard (sent next scan)."
    members = tuple(alert.signature for alert in alerts)
    return Alert(
        kind="surebet",
        signature=_sha(["surebet_batch", mode, sorted(members)]),
        title=title,
        body=body,
        mode=mode,
        members=members,
        data={"surebets": [dict(alert.data or {}) for alert in alerts], "held_back": held_back},
    )


def feed_alerts(mode: str, freshness: Mapping[str, Any]) -> list[Alert]:
    """One alert per book whose prices are stale in the served feed."""
    if not freshness.get("stale") or freshness.get("state") == "never_scanned":
        return []
    state = str(freshness.get("state") or "stale")
    alerts: list[Alert] = []
    books = freshness.get("stale_books") or []
    if not books:
        return [
            Alert(
                kind="feed_stale",
                signature=_sha(["feed", mode, state]),
                title=f"{mode} feed is stale",
                body=f"The saved scan is labelled {state}; do not treat it as current.",
                mode=mode,
            )
        ]
    per_book = freshness.get("per_book") or {}
    for book in books:
        entry = per_book.get(book) if isinstance(per_book, Mapping) else {}
        oldest = entry.get("oldest_age_sec") if isinstance(entry, Mapping) else None
        age = f" (oldest price {float(oldest):.0f}s)" if oldest is not None else ""
        alerts.append(
            Alert(
                kind="feed_stale",
                signature=_sha(["feed", mode, "book", book]),
                title=f"{mode} feed stale: {book}",
                body=f"{book} prices are older than the feed TTL{age}. It is not priced.",
                mode=mode,
            )
        )
    return alerts


def quarantine_alerts(mode: str, scorecard: Mapping[str, Any]) -> list[Alert]:
    """One alert per book the feed-integrity scorecard marked unhealthy.

    A quarantined book is excluded from pricing. A degraded book is still
    priced but has a named problem (missing markets, a high outlier rate), and
    the P1-6 acceptance rule says no book may be silently absent for a whole
    run. Both states produce a deduped alert; the kind says which.
    """
    alerts: list[Alert] = []
    for book, entry in scorecard.items():
        if not isinstance(entry, Mapping):
            continue
        state = str(entry.get("state") or "")
        if state not in {"quarantined", "degraded"}:
            continue
        reasons = sorted(str(reason) for reason in entry.get("reasons") or [])
        if not reasons:
            continue
        kind = "book_quarantined" if state == "quarantined" else "book_degraded"
        consequence = (
            "excluded from pricing" if state == "quarantined" else "priced with a warning"
        )
        alerts.append(
            Alert(
                kind=kind,
                signature=_sha(["feed_state", mode, book, state, reasons]),
                title=f"{mode}: {book} {state}",
                body=(
                    f"{entry.get('name') or book} is {consequence} "
                    f"({', '.join(reasons)})."
                ),
                mode=mode,
            )
        )
    return alerts


def book_failure_alert(
    mode: str, book: str, failures: int, threshold: int
) -> Alert | None:
    """Build an alert once a book reaches the backoff failure threshold."""
    if failures < threshold:
        return None
    return Alert(
        kind="book_failing",
        signature=_sha(["book_failure", mode, book]),
        title=f"{mode}: {book} failed {failures} scans",
        body=(
            f"{book} reached the {threshold}-failure backoff threshold. "
            "Scheduled scans will skip it until it recovers."
        ),
        mode=mode,
    )


def resource_alerts(
    mode: str,
    *,
    cache_bytes: int,
    cache_budget_bytes: int,
    rss_mb: float | None,
    rss_budget_mb: int,
) -> list[Alert]:
    """Soft alerts for the two budgets the soak run watches."""
    alerts: list[Alert] = []
    if cache_bytes > cache_budget_bytes:
        alerts.append(
            Alert(
                kind="cache_budget",
                signature=_sha(["cache_budget", mode]),
                title=f"{mode} cache over budget",
                body=(
                    f"{cache_bytes / (1024 * 1024):.1f} MB persisted, "
                    f"budget {cache_budget_bytes / (1024 * 1024):.1f} MB."
                ),
                mode=mode,
            )
        )
    if rss_mb is not None and rss_mb > rss_budget_mb:
        alerts.append(
            Alert(
                kind="rss_budget",
                signature=_sha(["rss_budget", mode]),
                title=f"{mode} scan over memory budget",
                body=f"RSS {rss_mb:.0f} MB, budget {rss_budget_mb} MB.",
                mode=mode,
            )
        )
    return alerts


def coverage_drop_alerts(mode: str, report: Mapping[str, Any]) -> list[Alert]:
    """One deduped alert per peer-populated coverage-budget flag.

    The signature deliberately excludes the observed count: the same silent
    feed must not re-alert on every scan inside the dedupe window. The body
    carries the peer evidence and baseline-scan count so an operator can tell a
    real drop from a seasonal empty.
    """
    alerts: list[Alert] = []
    baseline_scans = int(report.get("baseline_scans") or 0)
    for flag in report.get("flags") or []:
        if not isinstance(flag, Mapping):
            continue
        book = str(flag.get("bookmaker") or "?")
        sport = str(flag.get("sport") or "?")
        market = str(flag.get("market") or "?")
        kind = str(flag.get("kind") or "coverage_drop")
        baseline = float(flag.get("baseline") or 0.0)
        observed = int(flag.get("observed") or 0)
        peer_rows = int(flag.get("peer_rows") or 0)
        peer_books = int(flag.get("peer_books") or 0)
        peer_evidence = f"{peer_books} peer book(s), {peer_rows} row(s)"
        if kind == "silent_zero":
            title = f"{mode}: {book} silent zero in {sport}/{market}"
            body = (
                f"{book} returned 0 rows for {sport}/{market} while peers still "
                f"published it ({peer_evidence}). Baseline median {baseline:.1f} "
                f"rows from {baseline_scans} scan(s)."
            )
        else:
            drop = float(flag.get("drop_ratio") or 0.0)
            title = f"{mode}: {book} {market} dropped {drop:.0%}"
            body = (
                f"{book} returned {observed} rows vs a {baseline:.1f}-row baseline "
                f"({drop:.0%} drop) for {sport}/{market}; peer evidence: "
                f"{peer_evidence}. Baseline from {baseline_scans} scan(s)."
            )
        alerts.append(
            Alert(
                kind="coverage_drop",
                signature=_sha(
                    ["coverage_drop", mode, book, sport, market, kind]
                ),
                title=title,
                body=body,
                mode=mode,
            )
        )
    return alerts


def mapping_coverage_alert(
    mode: str, report: Mapping[str, Any]
) -> Alert | None:
    """Alert when mapped market rows in priced families fall below the floor.

    The body states the numerator and denominator the floor was applied to, so
    a low number cannot be mistaken for a percentage of an unstated base. SR8-3
    option A: rows seen while walking a book's full offer are reported
    separately and are not part of the ratio.
    """
    if not report.get("below_floor"):
        return None
    numerator = int(report.get("numerator") or 0)
    denominator = int(report.get("denominator") or 0)
    coverage = report.get("coverage")
    floor = float(report.get("floor") or 0.0)
    if coverage is None or denominator <= 0:
        return None
    below = [
        f"{book} {entry.get('mapped', 0)}/{entry.get('total', 0)}"
        for book, entry in (report.get("per_book") or {}).items()
        if isinstance(entry, Mapping) and entry.get("below_floor")
    ]
    unpriced = int(report.get("unpriced_unmapped") or 0)
    body = (
        f"{numerator}/{denominator} market rows in priced families mapped "
        f"({float(coverage):.1%}); floor {floor:.1%}. "
        f"Unmapped rows: {denominator - numerator}; "
        f"unpriced rows excluded: {unpriced}."
    )
    if below:
        body += " Below floor: " + ", ".join(sorted(below)) + "."
    return Alert(
        kind="mapping_coverage_low",
        signature=_sha(["mapping_coverage", mode, floor]),
        title=f"{mode} mapping coverage {float(coverage):.1%} below floor",
        body=body,
        mode=mode,
    )


def zero_result_alert(
    mode: str,
    reason: str,
    consecutive: int,
    threshold: int,
    summary: Mapping[str, Any] | None = None,
) -> Alert | None:
    """Alert after a watched zero-result reason repeats for N scans."""
    if reason not in {"stale_data", "no_priced_boards"}:
        return None
    if consecutive < max(1, threshold):
        return None
    groups = (summary or {}).get("groups") or {}
    boards = (summary or {}).get("boards")
    body = (
        f"{reason} for {consecutive} consecutive scan(s); alert threshold "
        f"{threshold}. Groups {groups.get('total', 0)} total / "
        f"{groups.get('verified', 0)} verified, boards "
        f"{boards if boards is not None else 'unknown'}."
    )
    return Alert(
        kind="zero_result_reason",
        signature=_sha(["zero_result", mode, reason]),
        title=f"{mode}: {reason.replace('_', ' ')} for {consecutive} scans",
        body=body,
        mode=mode,
    )


class AlertManager:
    """Dedupe alerts and deliver them from one background worker.

    ``state_path`` (a path, or a callable returning one so a test can redirect
    the module constant it reads) keeps the dedupe record on disk: it is read
    on first use and written by the worker after each delivery, so a restart
    does not re-send what the operator already got. The clock is wall-clock
    seconds for the same reason. Without a path the record is in memory only.
    """

    def __init__(
        self,
        transports: Sequence[AlertTransport] | None = None,
        *,
        min_profit_percent: float = ALERT_MIN_PROFIT_PERCENT,
        dedupe_minutes: int = ALERT_DEDUPE_MINUTES,
        retry_attempts: int = ALERT_RETRY_ATTEMPTS,
        retry_base_seconds: float = ALERT_RETRY_BASE_SECONDS,
        clock: Callable[[], float] = time.time,
        state_path: str | Callable[[], str] | None = None,
    ) -> None:
        self._state_path = state_path
        self._loaded_path: str | None = None
        self._save_lock = threading.Lock()
        given = list(transports) if transports else []
        self._transports: list[AlertTransport] = given or [NullTransport()]
        self.enabled = any(not isinstance(item, NullTransport) for item in self._transports)
        self.min_profit_percent = min_profit_percent
        self.dedupe_minutes = dedupe_minutes
        self.retry_attempts = max(1, retry_attempts)
        self.retry_base_seconds = max(0.0, retry_base_seconds)
        self._clock = clock
        self._lock = threading.Lock()
        self._dedupe: dict[str, float] = {}
        self._counts = {"sent": 0, "failed": 0, "suppressed": 0}
        self._pending = 0
        self._idle = threading.Condition()
        self._queue: queue.Queue[Alert | None] = queue.Queue()
        self._worker: threading.Thread | None = None

    def __repr__(self) -> str:
        names = ",".join(item.name for item in self._transports)
        return f"AlertManager(transports={names}, enabled={self.enabled})"

    def _ensure_worker(self) -> None:
        if self._worker is not None:
            return
        with self._lock:
            if self._worker is not None:
                return
            self._worker = threading.Thread(
                target=self._run,
                name="bh-alert-worker",
                daemon=True,
            )
            self._worker.start()

    def _run(self) -> None:
        while True:
            alert = self._queue.get()
            try:
                if alert is None:
                    return
                self._deliver(alert)
                self._persist()
            finally:
                self._queue.task_done()
                with self._idle:
                    self._pending -= 1
                    if self._pending <= 0:
                        self._pending = 0
                        self._idle.notify_all()

    def notify(self, alert: Alert) -> bool:
        """Queue an alert unless the same signature is inside the window.

        Returns whether it was queued. Never raises: a bad alert must not turn
        a completed scan into a failed one.
        """
        if not self.enabled:
            return False
        window = self._window()
        now = self._clock()
        with self._lock:
            self._ensure_loaded_locked(now)
            if self._is_recent_locked(alert.signature, now, window):
                self._suppressed_locked(alert)
                return False
            self._dedupe[alert.signature] = now
            self._prune_locked(now, window)
        self._enqueue(alert)
        return True

    def notify_many(self, alerts: Iterable[Alert]) -> int:
        return sum(1 for alert in alerts if self.notify(alert))

    def notify_surebets(
        self,
        surebets: Iterable[Mapping[str, Any]],
        *,
        mode: str,
        now: datetime | None = None,
    ) -> bool:
        """Queue one message for this scan's new surebets above the threshold (D4).

        Dedupe is per surebet signature: a surebet already alerted inside the
        window is left out, and only the surebets in the message are recorded.
        Returns whether a message was queued. Never raises into a scan.
        """
        if not self.enabled:
            return False
        candidates = [
            alert
            for surebet in surebets
            if (
                alert := surebet_alert(
                    surebet,
                    mode=mode,
                    min_profit_percent=self.min_profit_percent,
                    now=now,
                )
            )
            is not None
        ]
        candidates.sort(
            key=lambda item: -float((item.data or {}).get("profit_percent") or 0.0)
        )
        window = self._window()
        clock = self._clock()
        fresh: list[Alert] = []
        with self._lock:
            self._ensure_loaded_locked(clock)
            seen: set[str] = set()
            for alert in candidates:
                if alert.signature in seen:
                    continue
                seen.add(alert.signature)
                if self._is_recent_locked(alert.signature, clock, window):
                    self._suppressed_locked(alert)
                    continue
                fresh.append(alert)
            chosen = fresh[:MAX_SUREBETS_PER_MESSAGE]
            for alert in chosen:
                self._dedupe[alert.signature] = clock
            self._prune_locked(clock, window)
        batch = surebet_batch_alert(
            chosen, mode=mode, held_back=len(fresh) - len(chosen)
        )
        if batch is None:
            return False
        self._enqueue(batch)
        return True

    # ─── dedupe record ──────────────────────────────────────────────────────

    def _window(self) -> float:
        return float(max(0, self.dedupe_minutes) * 60)

    def _is_recent_locked(self, signature: str, now: float, window: float) -> bool:
        last = self._dedupe.get(signature)
        return last is not None and now - last < window

    def _suppressed_locked(self, alert: Alert) -> None:
        self._counts["suppressed"] += 1
        metrics.inc(
            "bh_alerts_suppressed_total",
            1,
            kind=alert.kind,
            reason="dedupe",
        )
        logger.info(
            "alert suppressed kind=%s signature=%s",
            alert.kind,
            alert.signature,
        )

    def _prune_locked(self, now: float, window: float) -> None:
        cutoff = now - window
        for signature, seen in list(self._dedupe.items()):
            if seen < cutoff:
                self._dedupe.pop(signature, None)

    def _resolve_state_path(self) -> str | None:
        source = self._state_path
        if source is None:
            return None
        try:
            path = source() if callable(source) else source
        except Exception:  # noqa: BLE001 - a broken path source disables persistence
            return None
        return str(path) if path else None

    def _ensure_loaded_locked(self, now: float) -> None:
        """Merge the persisted record once per path (first use after a start)."""
        path = self._resolve_state_path()
        if path is None or path == self._loaded_path:
            return
        self._loaded_path = path
        document = read_json(path)
        entries = document.get("signatures") if isinstance(document, Mapping) else None
        if not isinstance(entries, Mapping):
            return
        window = self._window()
        for signature, seen in entries.items():
            if not isinstance(signature, str) or not isinstance(seen, int | float):
                continue
            stamp = float(seen)
            # Outside the window, or from a clock that ran ahead: not a record.
            if now - stamp >= window or stamp > now + 60:
                continue
            if stamp > self._dedupe.get(signature, float("-inf")):
                self._dedupe[signature] = stamp

    def _persist(self) -> None:
        """Write the dedupe record; never raises (the worker must keep running)."""
        path = self._resolve_state_path()
        if path is None:
            return
        try:
            with self._save_lock:
                with self._lock:
                    signatures = dict(self._dedupe)
                atomic_write_json(
                    path,
                    {"version": 1, "signatures": signatures},
                    "alert_dedupe",
                )
        except Exception as exc:  # noqa: BLE001 - the record is best effort
            logger.warning(
                "alert dedupe record not saved error=%s", type(exc).__name__
            )

    def _enqueue(self, alert: Alert) -> None:
        self._ensure_worker()
        with self._idle:
            self._pending += 1
        self._queue.put(alert)

    def _deliver(self, alert: Alert) -> None:
        delivered = False
        for transport in self._transports:
            if isinstance(transport, NullTransport):
                continue
            for attempt in range(self.retry_attempts):
                try:
                    transport.send(alert)
                except Exception as exc:  # noqa: BLE001 - delivery is best effort
                    if attempt + 1 < self.retry_attempts:
                        time.sleep(self.retry_base_seconds * (2**attempt))
                        continue
                    with self._lock:
                        self._counts["failed"] += 1
                    metrics.inc(
                        "bh_alerts_failed_total",
                        1,
                        kind=alert.kind,
                        transport=transport.name,
                    )
                    # Exception text can contain a webhook token or a Telegram
                    # bot token in the URL. Log only the type.
                    logger.warning(
                        "alert delivery failed kind=%s transport=%s signature=%s error=%s",
                        alert.kind,
                        transport.name,
                        alert.signature,
                        type(exc).__name__,
                    )
                    break
                else:
                    with self._lock:
                        self._counts["sent"] += 1
                    metrics.inc(
                        "bh_alerts_sent_total",
                        1,
                        kind=alert.kind,
                        transport=transport.name,
                    )
                    delivered = True
                    break
        if not delivered:
            # `notify` records the signature when the alert is queued, before
            # anything is sent. A delivery that failed on every transport must
            # not suppress the next scan's alert for the dedupe window
            # (M10-19 item 4): forget it, so the alert is retried.
            # A batched message forgets every surebet it stood for.
            with self._lock:
                self._dedupe.pop(alert.signature, None)
                for member in alert.members:
                    self._dedupe.pop(member, None)

    def wait_idle(self, timeout: float = 5.0) -> bool:
        """Wait for queued alerts; used by tests and a clean shutdown."""
        deadline = time.monotonic() + timeout
        with self._idle:
            while self._pending:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    return False
                self._idle.wait(remaining)
        return True

    def snapshot(self) -> dict[str, Any]:
        with self._lock:
            counts = dict(self._counts)
            pending = self._pending
        return {
            "enabled": self.enabled,
            "transports": [item.name for item in self._transports],
            "min_profit_percent": self.min_profit_percent,
            "dedupe_minutes": self.dedupe_minutes,
            "sent": counts["sent"],
            "failed": counts["failed"],
            "suppressed": counts["suppressed"],
            "pending": pending,
        }


def configured_alert_manager(
    state_path: str | Callable[[], str] | None = None,
) -> AlertManager:
    """Build the manager from environment settings.

    An empty webhook/token pair means no transport, which is the default. The
    returned object never contains the URL or token in its repr or snapshot.
    ``state_path`` is where the dedupe record survives a restart (D4).
    """
    transports: list[AlertTransport] = []
    if ALERT_WEBHOOK_URL:
        transports.append(WebhookTransport(ALERT_WEBHOOK_URL))
    if ALERT_TELEGRAM_BOT_TOKEN and ALERT_TELEGRAM_CHAT_ID:
        transports.append(
            TelegramTransport(ALERT_TELEGRAM_BOT_TOKEN, ALERT_TELEGRAM_CHAT_ID)
        )
    return AlertManager(transports or None, state_path=state_path)


def current_rss_mb() -> float | None:
    """RSS in MB for the resource budget; ``None`` where /proc is unavailable."""
    value = current_rss_bytes()
    return None if value is None else round(value / (1024 * 1024), 1)


__all__ = [
    "Alert",
    "AlertManager",
    "AlertTransport",
    "NullTransport",
    "TelegramTransport",
    "WebhookTransport",
    "book_failure_alert",
    "configured_alert_manager",
    "coverage_drop_alerts",
    "current_rss_mb",
    "feed_alerts",
    "format_kickoff",
    "mapping_coverage_alert",
    "oldest_price_age_seconds",
    "quarantine_alerts",
    "resource_alerts",
    "surebet_alert",
    "surebet_batch_alert",
    "surebet_signature",
    "surebet_summary",
    "telegram_text",
    "zero_result_alert",
]
