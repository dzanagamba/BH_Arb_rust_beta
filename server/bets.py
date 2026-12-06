"""Manual bet log, bankroll and closing-line value (P3-2).

The scanner never places a bet. This store records what the operator says was
actually accepted, and only then computes P/L and CLV. A partial acceptance or a
missing leg is representable because every leg stores its own accepted stake and
odds, separate from the scan's plan.

Storage is the P3-1 SQLite database; one `bets` row keeps the JSON payload and
the settled profit, so the API can query a date window without reading a large
file.
"""

from __future__ import annotations

import csv
import io
import json
import sqlite3
import uuid
from collections import Counter
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Literal

from engine.closing_line import capture_closing as capture_closing_lines
from engine.pricing_invariant import leg_payout
from server.csv_export import csv_cell as _csv_cell
from server.sqlite_store import connect as _sqlite_connect
from server.sqlite_store import connect_readonly as _sqlite_connect_readonly
from server.timeutil import iso_now, iso_seconds, utcnow

BANKROLL_START = 1000.0


class BetStore:
    def __init__(self, path: str, *, bankroll_start: float = BANKROLL_START) -> None:
        self.path = path
        self.bankroll_start = bankroll_start

    def _connect(self) -> sqlite3.Connection:
        return _sqlite_connect(self.path)

    def _connect_readonly(self) -> sqlite3.Connection:
        return _sqlite_connect_readonly(self.path)

    def initialize(self) -> None:
        with self._connect() as connection:
            connection.executescript(
                """
                CREATE TABLE IF NOT EXISTS bets (
                    id TEXT PRIMARY KEY,
                    created_at TEXT NOT NULL,
                    settled_at TEXT,
                    status TEXT NOT NULL,
                    profit REAL,
                    payload TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS bets_created ON bets(created_at DESC);
                """
            )

    def create(self, payload: dict[str, Any]) -> dict[str, Any]:
        bet_id = str(uuid.uuid4())[:12]
        now = iso_now()
        stored = {
            **payload,
            "id": bet_id,
            "created_at": now,
            "settled_at": None,
            "status": "open",
            "profit": None,
        }
        with self._connect() as connection:
            with connection:
                connection.execute(
                    "INSERT INTO bets(id, created_at, status, profit, payload) VALUES (?, ?, 'open', NULL, ?)",
                    (bet_id, now, json.dumps(stored, sort_keys=True)),
                )
        return stored

    def _row(self, connection: sqlite3.Connection, bet_id: str) -> sqlite3.Row | None:
        return connection.execute("SELECT * FROM bets WHERE id = ?", (bet_id,)).fetchone()

    def get(self, bet_id: str) -> dict[str, Any] | None:
        with self._connect() as connection:
            row = self._row(connection, bet_id)
        return json.loads(row["payload"]) if row else None

    def list_bets(self, *, days: int = 30, limit: int = 200) -> list[dict[str, Any]]:
        # Stored stamps are second precision; a microsecond cutoff would sort a
        # row from the boundary second below it and drop it (M9-3).
        cutoff = iso_seconds(utcnow() - timedelta(days=days))
        with self._connect() as connection:
            rows = connection.execute(
                "SELECT payload FROM bets WHERE created_at >= ? ORDER BY created_at DESC LIMIT ?",
                (cutoff, max(1, min(limit, 1000))),
            ).fetchall()
        return [json.loads(row["payload"]) for row in rows]

    def list_open_bets(self, *, limit: int = 1000) -> list[dict[str, Any]]:
        """Every open bet, regardless of age: closing capture is not a report window."""
        with self._connect() as connection:
            rows = connection.execute(
                "SELECT payload FROM bets WHERE status = 'open' ORDER BY created_at ASC LIMIT ?",
                (max(1, min(limit, 5000)),),
            ).fetchall()
        return [json.loads(row["payload"]) for row in rows]

    def settled_before(self, cutoff: str) -> list[dict[str, Any]]:
        """Settled bets older than ``cutoff``; used for archive, never delete."""
        if not Path(self.path).exists():
            return []
        try:
            with self._connect_readonly() as connection:
                rows = connection.execute(
                    """
                    SELECT payload FROM bets
                    WHERE status = 'settled'
                      AND COALESCE(settled_at, created_at) < ?
                    ORDER BY COALESCE(settled_at, created_at) ASC
                    """,
                    (cutoff,),
                ).fetchall()
        except sqlite3.Error:
            return []
        return [json.loads(row["payload"]) for row in rows]

    def settle(
        self, bet_id: str, results: list[dict[str, Any]]
    ) -> dict[str, Any] | None | Literal[False]:
        """Settle every leg and compute the realized profit.

        A leg's `result` is ``won``, ``half_won``, ``half_lost``, ``lost`` or
        ``void`` (M10-10: a quarter line settles in halves). A void leg returns
        its accepted stake; a missing result leaves the bet open. Accepted
        odds/stake are used when present, otherwise the planned values.

        Only an ``open`` bet settles (``False`` otherwise): a cancelled bet
        settled directly re-entered every total, and a settled one is
        corrected through ``reopen``. The read and the write are one
        ``BEGIN IMMEDIATE`` transaction, so a cancel or a closing capture that
        lands in between can neither be overwritten nor raced.
        """
        with self._connect() as connection:
            with connection:
                connection.execute("BEGIN IMMEDIATE")
                return self._settle_locked(connection, bet_id, results)

    def _settle_locked(
        self, connection: sqlite3.Connection, bet_id: str, results: list[dict[str, Any]]
    ) -> dict[str, Any] | None | Literal[False]:
        """The body of ``settle`` inside its write transaction."""
        row = self._row(connection, bet_id)
        if row is None:
            return None
        if row["status"] != "open":
            return False
        payload = json.loads(row["payload"])
        by_label = {item.get("outcome_label"): item for item in results}
        legs = payload.get("legs") or []
        if not legs or any(leg.get("outcome_label") not in by_label for leg in legs):
            return payload
        payout = 0.0
        staked = 0.0
        for leg in legs:
            result = by_label[leg["outcome_label"]]
            accepted_stake = leg.get("accepted_stake")
            accepted_odds = leg.get("accepted_odds")
            # Zero accepted stake or odds is the explicit "not placed"
            # sentinel; it must not fall back to the planned values and
            # book a full loss at odds 0.
            if accepted_stake == 0 or accepted_odds == 0:
                stake = 0.0
                odds = 0.0
            else:
                stake = float(
                    accepted_stake if accepted_stake is not None else (leg.get("stake") or 0)
                )
                odds = float(
                    accepted_odds if accepted_odds is not None else (leg.get("odds") or 0)
                )
            staked += stake
            payout += leg_payout(str(result.get("result") or ""), stake, odds)
            leg["result"] = result.get("result")
        profit = round(payout - staked, 2)
        now = iso_now()
        payload.update(
            {
                "status": "settled",
                "settled_at": now,
                "profit": profit,
                "staked": round(staked, 2),
                "payout": round(payout, 2),
                "legs": legs,
            }
        )
        connection.execute(
            "UPDATE bets SET status='settled', settled_at=?, profit=?, payload=? "
            "WHERE id=? AND status='open'",
            (now, profit, json.dumps(payload, sort_keys=True), bet_id),
        )
        return payload

    def cancel(self, bet_id: str) -> dict[str, Any] | None | Literal[False]:
        """Mark a bet logged by mistake as ``cancelled``; nothing is deleted.

        A cancelled bet stays in the log and the CSV but is in no total: the
        summary skips it and the closing capture no longer sees it.
        """
        with self._connect() as connection:
            row = self._row(connection, bet_id)
            if row is None:
                return None
            if row["status"] != "open":
                return False
            payload = json.loads(row["payload"])
            payload["status"] = "cancelled"
            payload["cancelled_at"] = iso_now()
            with connection:
                connection.execute(
                    "UPDATE bets SET status='cancelled', payload=? WHERE id=? AND status='open'",
                    (json.dumps(payload, sort_keys=True), bet_id),
                )
        return payload

    def reopen(self, bet_id: str) -> dict[str, Any] | None | Literal[False]:
        """Reopen a settled or cancelled bet so a wrong result can be fixed.

        Results, profit and the settle stamp are cleared; the accepted legs
        and every closing price are kept, so settling again does not lose the
        CLV record.
        """
        with self._connect() as connection:
            row = self._row(connection, bet_id)
            if row is None:
                return None
            if row["status"] not in ("settled", "cancelled"):
                return False
            payload = json.loads(row["payload"])
            for leg in payload.get("legs") or []:
                leg.pop("result", None)
            for key in ("staked", "payout", "cancelled_at"):
                payload.pop(key, None)
            reopened_at = payload.get("reopened_at") or []
            reopened_at.append(iso_now())
            payload["reopened_at"] = reopened_at
            payload["status"] = "open"
            payload["settled_at"] = None
            payload["profit"] = None
            with connection:
                connection.execute(
                    "UPDATE bets SET status='open', settled_at=NULL, profit=NULL, payload=? WHERE id=?",
                    (json.dumps(payload, sort_keys=True), bet_id),
                )
        return payload

    def set_closing(self, bet_id: str, closing: list[dict[str, Any]]) -> dict[str, Any] | None:
        """Record a manual closing price per leg without settling the bet.

        A manual entry is authoritative and labelled ``manual``; a later scan
        never overwrites it. It also clears any earlier capture reason.
        """
        now = iso_now()
        with self._connect() as connection:
            row = self._row(connection, bet_id)
            if row is None:
                return None
            payload = json.loads(row["payload"])
            by_label = {item.get("outcome_label"): item for item in closing}
            for leg in payload.get("legs") or []:
                item = by_label.get(leg.get("outcome_label"))
                if item and item.get("closing_odds") is not None:
                    leg["closing_odds"] = float(item["closing_odds"])
                    leg["closing_source"] = "manual"
                    leg["closing_captured_at"] = now
                    leg["closing_reason"] = ""
            with connection:
                connection.execute(
                    "UPDATE bets SET payload=? WHERE id=?",
                    (json.dumps(payload, sort_keys=True), bet_id),
                )
        return payload

    def capture_closing(
        self,
        groups: list[Any],
        *,
        now: datetime,
        mode: str = "prematch",
        cutoff_minutes: int = 0,
        excluded_books: set[str] | None = None,
    ) -> dict[str, Any]:
        """Capture closing lines for open bets from one scan's verified groups.

        The pure matching lives in ``engine.closing_line``. Only changed payloads
        are written, and only rows still ``open`` and still exactly as read are
        updated (the compare-and-swap the Rust apply uses), so neither a settle
        nor a manual closing price that raced the scan can be overwritten.
        """
        open_bets = self.list_open_bets()
        originals = {str(bet.get("id") or ""): bet for bet in open_bets}
        updates, stats = capture_closing_lines(
            open_bets,
            groups,
            now=now,
            mode=mode,
            cutoff_minutes=cutoff_minutes,
            excluded_books=excluded_books,
        )
        if updates:
            with self._connect() as connection:
                with connection:
                    connection.execute("BEGIN IMMEDIATE")
                    for bet_id, payload in updates.items():
                        row = connection.execute(
                            "SELECT payload FROM bets WHERE id=? AND status='open'", (bet_id,)
                        ).fetchone()
                        if row is None:
                            continue
                        try:
                            current = json.loads(row["payload"])
                        except (TypeError, ValueError):
                            continue
                        if current != originals.get(bet_id):
                            continue
                        connection.execute(
                            "UPDATE bets SET payload=? WHERE id=? AND status='open'",
                            (json.dumps(payload, sort_keys=True), bet_id),
                        )
        stats["scan_time"] = now.isoformat(timespec="seconds")
        return stats

    def _window_bets(self, *, days: int) -> list[dict[str, Any]]:
        """The window's bets without the listing cap (M10-19 item 2).

        ``summary()`` and ``export_csv()`` are reports and must cover the whole
        window; the 1,000-bet cap belongs to the API listing only. Stored
        stamps are second precision, so the cutoff is too (M9-3).
        """
        cutoff = iso_seconds(utcnow() - timedelta(days=days))
        with self._connect() as connection:
            rows = connection.execute(
                "SELECT payload FROM bets WHERE created_at >= ? ORDER BY created_at DESC",
                (cutoff,),
            ).fetchall()
        return [json.loads(row["payload"]) for row in rows]

    def _settled_profit_total(self) -> float:
        """Realized profit over *every* settled bet, regardless of window (M10-19 item 1).

        The bankroll is the operator's whole balance; a reporting window must
        not be able to change it.
        """
        with self._connect() as connection:
            row = connection.execute(
                "SELECT COALESCE(SUM(profit), 0) FROM bets WHERE status = 'settled'"
            ).fetchone()
        return float(row[0]) if row is not None else 0.0

    def summary(self, *, days: int = 30) -> dict[str, Any]:
        window = self._window_bets(days=days)
        cancelled_bets = sum(1 for bet in window if bet.get("status") == "cancelled")
        # A cancelled bet is in no total, CLV included (M12-2).
        bets = [bet for bet in window if bet.get("status") != "cancelled"]
        settled = [bet for bet in bets if bet.get("status") == "settled"]
        staked = sum(float(bet.get("staked") or 0) for bet in settled)
        profit = sum(float(bet.get("profit") or 0) for bet in settled)
        clv_values: list[tuple[float, float]] = []
        all_legs: list[dict[str, Any]] = []
        for bet in bets:
            for leg in bet.get("legs") or []:
                all_legs.append(leg)
                accepted = leg.get("accepted_odds")
                closing = leg.get("closing_odds")
                if accepted and closing and float(closing) > 1.0:
                    clv_values.append(
                        (
                            float(
                                leg["accepted_stake"]
                                if leg.get("accepted_stake") is not None
                                else (leg.get("stake") or 1)
                            ),
                            float(accepted) / float(closing) - 1.0,
                        )
                    )
        clv_weight = sum(weight for weight, _ in clv_values)
        clv = (
            sum(weight * value for weight, value in clv_values) / clv_weight
            if clv_weight
            else None
        )
        closing_legs = [leg for leg in all_legs if leg.get("closing_odds") is not None]
        closing_sources = Counter(
            str(leg.get("closing_source") or "unknown") for leg in closing_legs
        )
        missing_legs = [leg for leg in all_legs if leg.get("closing_odds") is None]
        capture_reasons = Counter(
            str(leg.get("closing_reason"))
            for leg in missing_legs
            if leg.get("closing_reason")
        )
        return {
            "days": days,
            "bets": len(bets),
            "settled_bets": len(settled),
            "cancelled_bets": cancelled_bets,
            "staked": round(staked, 2),
            "profit": round(profit, 2),
            "roi": round(profit / staked, 4) if staked else None,
            "bankroll_start": self.bankroll_start,
            "bankroll": round(self.bankroll_start + self._settled_profit_total(), 2),
            "clv": round(clv, 4) if clv is not None else None,
            "clv_legs": len(clv_values),
            "closing_legs": len(closing_legs),
            "closing_sources": dict(sorted(closing_sources.items())),
            "closing_capture": {
                "legs_total": len(all_legs),
                "legs_with_closing": len(closing_legs),
                "legs_missing": len(missing_legs),
                "by_source": dict(sorted(closing_sources.items())),
                "reasons": dict(sorted(capture_reasons.items())),
            },
            "denominators": {
                "bankroll": "bankroll start + every settled bet's profit",
                "staked": "settled bets only",
                "roi": "profit / settled stake",
                "clv": "accepted-stake weighted, legs with a closing price",
                "closing_capture": "legs with a closing source / all logged legs",
            },
        }

    def export_csv(self, *, days: int = 30) -> str:
        buffer = io.StringIO()
        writer = csv.writer(buffer, lineterminator="\n")
        writer.writerow(
            [
                "bet_id",
                "created_at",
                "status",
                "home_team",
                "away_team",
                "market_type",
                "bookmaker",
                "outcome_label",
                "odds",
                "accepted_odds",
                "stake",
                "accepted_stake",
                "closing_odds",
                "closing_source",
                "closing_reason",
                "result",
            ]
        )
        for bet in self._window_bets(days=days):
            for leg in bet.get("legs") or []:
                accepted_odds = leg.get("accepted_odds")
                accepted_stake = leg.get("accepted_stake")
                closing_odds = leg.get("closing_odds")
                row = [
                    bet.get("id", ""),
                    bet.get("created_at", ""),
                    bet.get("status", ""),
                    bet.get("home_team", ""),
                    bet.get("away_team", ""),
                    bet.get("market_type", ""),
                    leg.get("bookmaker", ""),
                    leg.get("outcome_label", ""),
                    leg.get("odds", ""),
                    accepted_odds if accepted_odds is not None else "",
                    leg.get("stake", ""),
                    accepted_stake if accepted_stake is not None else "",
                    closing_odds if closing_odds is not None else "",
                    leg.get("closing_source") or "",
                    leg.get("closing_reason") or "",
                    leg.get("result") or "",
                ]
                writer.writerow([_csv_cell(cell) for cell in row])
        return buffer.getvalue()
