"""Request bodies for the `/api` routes (split out of `server/api.py`, M9-13).

Validation only: every bound here is the one the routes enforced before the
split. FastAPI reads these classes from the route signatures in `server.api`.
"""

from __future__ import annotations

import math
from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, field_validator, model_validator


def finite_number(value: float) -> float:
    if not math.isfinite(value):
        raise ValueError("must be a finite number")
    return value


def positive_investment(value: float) -> float:
    value = finite_number(value)
    if value <= 0:
        raise ValueError("investment must be positive")
    if value > 1_000_000:
        raise ValueError("investment must be at most 1000000")
    return value


class RecalculateRequest(BaseModel):
    surebet_id: str
    investment: float
    mode: str = "prematch"
    rounding: Literal["exact", "1", "5"] = "exact"

    @field_validator("investment")
    @classmethod
    def _validate_investment(cls, value: float) -> float:
        return positive_investment(value)


class VerifyRequest(BaseModel):
    surebet_id: str
    mode: str = "prematch"


class BetLegPayload(BaseModel):
    bookmaker: str
    outcome_label: str
    odds: float
    stake: float
    accepted_odds: float | None = None
    accepted_stake: float | None = None
    closing_odds: float | None = None
    result: str = ""
    # The exact source market of this leg, used by closing-line capture (N0-4).
    market_type: str = ""
    line: str = ""
    settlement: str = ""
    period: str = ""

    @field_validator("odds", "closing_odds")
    @classmethod
    def _validate_odds(cls, value: float | None) -> float | None:
        if value is None:
            return value
        value = finite_number(value)
        if value <= 1:
            raise ValueError("odds must be greater than 1")
        if value > 1_000:
            raise ValueError("odds must be at most 1000")
        return value

    @field_validator("accepted_odds")
    @classmethod
    def _validate_accepted_odds(cls, value: float | None) -> float | None:
        if value is None:
            return value
        value = finite_number(value)
        # Zero is the explicit "this leg was not placed" sentinel, matching a
        # zero accepted stake; every other value must be a real price.
        if value == 0:
            return value
        if value <= 1:
            raise ValueError("accepted odds must be 0 or greater than 1")
        if value > 1_000:
            raise ValueError("accepted odds must be at most 1000")
        return value

    @field_validator("stake", "accepted_stake")
    @classmethod
    def _validate_stake(cls, value: float | None) -> float | None:
        if value is None:
            return value
        value = finite_number(value)
        if value < 0:
            raise ValueError("stake must not be negative")
        if value > 1_000_000_000:
            raise ValueError("stake must be at most 1000000000")
        return value

    @model_validator(mode="after")
    def _a_stake_needs_a_price(self) -> BetLegPayload:
        """Refuse a positive accepted stake at accepted odds 0 (M1-2).

        Zero is the explicit "not placed" sentinel, but it is a sentinel on
        BOTH fields: a stake the book accepted at no price is an impossible
        claim, and the settle path would silently neutralise it, dropping the
        operator's money from P/L with no warning. ``accepted_odds=None`` still
        means "price not typed" and keeps the planned-odds fallback, so only the
        zero-with-stake pair is refused.
        """
        if self.accepted_stake and self.accepted_odds == 0:
            raise ValueError(
                "accepted_stake cannot be positive when accepted_odds is 0: "
                "0 means the leg was not placed, so record 0 for both"
            )
        return self


class BetCreateRequest(BaseModel):
    surebet_id: str = ""
    mode: str = "prematch"
    home_team: str = ""
    away_team: str = ""
    market_type: str = ""
    investment: float
    legs: list[BetLegPayload]
    notes: str = ""
    # Stable event identity and kickoff, so a later scan can capture a closing
    # line without guessing which fixture this bet was on (N0-4).
    event_key: str = ""
    kickoff: datetime | None = None
    league: str = ""
    sport: str = "football"

    @field_validator("investment")
    @classmethod
    def _validate_investment(cls, value: float) -> float:
        return positive_investment(value)


class BetSettlementLeg(BaseModel):
    outcome_label: str
    result: Literal["won", "half_won", "half_lost", "lost", "void"]


class BetSettlementRequest(BaseModel):
    legs: list[BetSettlementLeg]


class BetClosingLeg(BaseModel):
    outcome_label: str
    closing_odds: float

    @field_validator("closing_odds")
    @classmethod
    def _validate_closing_odds(cls, value: float) -> float:
        value = finite_number(value)
        if value <= 1:
            raise ValueError("closing odds must be greater than 1")
        if value > 1_000:
            raise ValueError("closing odds must be at most 1000")
        return value


class BetClosingRequest(BaseModel):
    legs: list[BetClosingLeg]


class BalanceUpdateRequest(BaseModel):
    """M12-5: a book balance the operator typed, or ``null`` to stop tracking.

    The scanner never reads an account, so this is the only way a balance
    exists; anything outside ``0 … 1_000_000`` is rejected here so the route
    never stores a number the operator did not type.
    """

    amount: float | None = None

    @field_validator("amount", mode="before")
    @classmethod
    def _reject_bool(cls, value: object) -> object:
        # Pydantic would happily read ``true`` as 1.0; a boolean is not a
        # number the operator typed, so it stays a 422.
        if isinstance(value, bool):
            raise ValueError("amount must be a number, not a boolean")
        return value

    @field_validator("amount")
    @classmethod
    def _validate_amount(cls, value: float | None) -> float | None:
        if value is None:
            return value
        value = finite_number(value)
        if value < 0:
            raise ValueError("amount must not be negative")
        if value > 1_000_000:
            raise ValueError("amount must be at most 1000000")
        return value


# M12-6: the dashboard may set the server's prematch interval to exactly one
# of these — nothing shorter (one prematch scan was ~940 requests on
# 2026-11-17). The live schedule stays `.env`-only, so it has no field here.
ScheduleMinutes = Literal[0, 10, 15, 30, 60]


class ScheduleUpdateRequest(BaseModel):
    prematch_minutes: ScheduleMinutes


class LinkSweepReport(BaseModel):
    """One completed sweep, as written by scripts/sweep_links.py."""
    bookmaker: str
    mode: str = "prematch"
    started_at: str = ""
    ended_at: str = ""
    status: str = "running"
    calls: int = 0
    available: int = 0
    checked: int = 0
    verified: int = 0
    failed: int = 0
    errored: int = 0
    unchecked: int = 0
    remaining: int = 0
    last_next_offset: int = 0
    rate_limit_waits: int = 0
    http_error: str = ""
    calls_detail: list[dict[str, Any]] = []


class ApiKeyCreateRequest(BaseModel):
    label: str = "operator"
    scopes: list[str] = ["read", "scan"]
