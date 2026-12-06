"""M12-5: book balances the operator types in.

WHAT THESE TESTS PROVE
----------------------
``freeBalance`` and ``overBalanceLegs`` are pure: the free amount is the
typed-in balance minus the open stake, and a leg is flagged only when its
book is tracked (a balance was typed) and the leg is not placed yet. The slip
warning is escaped like every other server-derived string, the Bets tab has
the Balance and Free columns with an input saved on change through the PUT
route, and — the point of the row — neither ``logBet`` nor ``settleBet``
touches ``/api/balances``: no program path changes a balance.

WHAT THESE TESTS DO NOT PROVE
-----------------------------
They do not prove the typed number matches a real account; the scanner never
reads one, so the number is only as true as the operator keeps it.
"""

from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

import pytest

from tests.js_helpers import js_function as _js_function

ROOT = Path(__file__).resolve().parents[1]
JS = (ROOT / "frontend/js/app.js").read_text(encoding="utf-8")
HTML = (ROOT / "frontend/index.html").read_text(encoding="utf-8")
NODE = shutil.which("node")
pytestmark = pytest.mark.skipif(NODE is None, reason="node is not on this machine")


def _run(script: str) -> object:
    result = subprocess.run(
        [str(NODE), "-e", script],
        capture_output=True, text=True, encoding="utf-8", check=True, timeout=30
    )
    return json.loads(result.stdout)


# --- the two pure functions ---

def test_free_balance_is_the_balance_minus_the_open_stake():
    out = _run("\n".join([
        _js_function(JS, "freeBalance"),
        "process.stdout.write(JSON.stringify({"
        " a: freeBalance(400, 150),"
        " b: freeBalance(null, 150),"
        " c: freeBalance(400, 0),"
        " d: freeBalance(400, undefined)"
        "}));",
    ]))

    assert out == {"a": 250, "b": None, "c": 400, "d": 400}


def test_over_balance_legs_flags_only_unplaced_legs_of_tracked_books():
    legs = [
        {"bookmaker": "mbet", "plannedStake": 310, "placed": False},
        {"bookmaker": "mbet", "plannedStake": 310, "placed": True},
        {"bookmaker": "wwin", "plannedStake": 5000, "placed": False},
    ]
    out = _run("\n".join([
        f"const legs = {json.dumps(legs)};",
        'const balances = {"mbet": 400};',
        'const openByBook = {"mbet": 150};',
        _js_function(JS, "freeBalance"),
        _js_function(JS, "overBalanceLegs"),
        "process.stdout.write(JSON.stringify({ flagged: overBalanceLegs(legs, balances, openByBook) }));",
    ]))

    # 400 typed minus 150 open leaves 250 free: the 310 KM leg is over it.
    # The placed leg and the untracked book are none of the alert's business.
    assert [leg["bookmaker"] for leg in out["flagged"]] == ["mbet"]
    assert out["flagged"][0]["placed"] is False


def test_a_leg_exactly_at_the_free_balance_is_not_flagged():
    out = _run("\n".join([
        'const legs = [{"bookmaker": "mbet", "plannedStake": 250, "placed": false}];',
        'const balances = {"mbet": 400};',
        'const openByBook = {"mbet": 150};',
        _js_function(JS, "freeBalance"),
        _js_function(JS, "overBalanceLegs"),
        "process.stdout.write(JSON.stringify({ flagged: overBalanceLegs(legs, balances, openByBook) }));",
    ]))

    assert out["flagged"] == []


# --- the slip warning ---

def test_the_slip_alert_is_escaped():
    slip = _js_function(JS, "renderSlip")

    assert (
        "escapeHtml(tr('More than your free balance: {details} KM. "
        "Top up, lower the total, or update the balance in the Bets tab.', { details }))" in slip
    )


# --- a balance is never changed by the program ---

def test_log_bet_and_settle_never_touch_the_balances_route():
    assert "/api/balances" not in _js_function(JS, "logBet")
    assert "/api/balances" not in _js_function(JS, "settleBet")


# --- the Bets tab table ---

def test_the_exposure_table_has_balance_and_free_columns():
    assert 'data-i18n="Balance"' in HTML
    assert 'data-i18n="Free"' in HTML
    assert HTML.index('data-i18n="Balance"') < HTML.index('data-i18n="Free"')


def test_the_hint_says_the_scanner_never_reads_or_changes_a_balance():
    key = ("Balances are numbers you type. The scanner never reads a "
           "bookmaker account and never changes them.")
    assert f'data-i18n="{key}"' in HTML


def test_the_table_is_shown_for_a_balance_even_without_open_stakes():
    """Once any balance exists, every configured book gets a row."""

    exposure = _js_function(JS, "renderOpenExposure")

    assert "Object.values(bookBalances).some(amount => amount != null)" in exposure
    assert "if (!rows.length && !hasBalance)" in exposure
    assert "for (const id of Object.keys(bookmakersConfig))" in exposure


def test_the_balance_input_is_saved_on_change_through_the_route():
    assert "element.matches('[data-balance-input]')" in JS
    assert "saveBookBalance(element.dataset.balanceBook, element.value);" in JS


def test_the_save_uses_the_put_balances_route():
    save = _js_function(JS, "saveBookBalance")

    assert "`/api/balances/${encodeURIComponent(book)}`" in save
    assert "method: 'PUT'" in save
    assert "JSON.stringify({ amount: parsed })" in save


def test_the_slip_and_the_fit_see_the_same_balances():
    """The fit hands ``fitInvestmentToLimits`` the smaller of limit and free."""

    fit = _js_function(JS, "fitSlipToLimits")

    assert "effectiveLegLimit(leg.bookmaker, bookmakersConfig, bookBalances, openStakeByBook)" in fit
    # and the split algorithm itself is untouched (hash pin: fit-limits file)
    assert "fitInvestmentToLimits(" in fit
