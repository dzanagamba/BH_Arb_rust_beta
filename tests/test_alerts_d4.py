"""D4: richer surebet alerts, one message per scan, a dedupe that survives a
restart, and dispatch before the scan's large persist step."""

from __future__ import annotations

import asyncio
import json
import os
from datetime import datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

from engine.pricing_invariant import rounded_stakes
from server import alerts as alerts_module
from server import api
from server.alerts import (
    MAX_SUREBETS_PER_MESSAGE,
    Alert,
    AlertManager,
    TelegramTransport,
    WebhookTransport,
    format_kickoff,
    surebet_summary,
    telegram_text,
)

NOW = datetime(2030, 1, 1, 12, 0, 0)


class FakeTransport:
    name = "fake"

    def __init__(self, failures: int = 0) -> None:
        self.failures = failures
        self.attempts: list[Alert] = []

    def send(self, alert: Alert) -> None:
        self.attempts.append(alert)
        if len(self.attempts) <= self.failures:
            raise RuntimeError("token=SUPERSECRET")


def _surebet(
    home: str = "Sarajevo", profit: float = 4.2, *, link: bool = True
) -> dict:
    destination = (
        {"kind": "match_page", "label": "Match page", "url": "https://mbet.example/e/1"}
        if link
        else None
    )
    return {
        "id": f"sb-{home}",
        "home_team": home,
        "away_team": "Zeljeznicar",
        "league": "Premijer Liga BiH",
        "kickoff": "2030-01-01T18:00:00",
        "market_type": "btts",
        "profit_percent": profit,
        "stakes": [
            {
                "bookmaker": "mbet",
                "outcome_label": "GG",
                "odds": 2.20,
                "line": "",
                "fetched_at": "2030-01-01T11:58:00",
                "destination": destination,
            },
            {
                "bookmaker": "mdshop",
                "outcome_label": "NG",
                "odds": 1.90,
                "line": "",
                "fetched_at": "2030-01-01T11:55:00",
                "destination": {"kind": "search", "label": "Search", "url": ""},
            },
        ],
    }


def _manager(transport: FakeTransport, **kwargs) -> AlertManager:
    kwargs.setdefault("dedupe_minutes", 60)
    kwargs.setdefault("retry_base_seconds", 0)
    kwargs.setdefault("min_profit_percent", 3.0)
    return AlertManager([transport], **kwargs)


# ─── message content ─────────────────────────────────────────────────────────


def test_the_summary_carries_kickoff_stake_split_age_and_links():
    body, data = surebet_summary(_surebet(), now=NOW)

    # 18:00 UTC is 19:00 in Sarajevo in January (CET).
    assert "Tue 01.01. 19:00" in body
    split = rounded_stakes([2.20, 1.90], 100.0, "1")
    assert [leg["stake"] for leg in data["legs"]] == split
    assert f"mbet: GG @ 2.20 → {split[0]:.0f} KM" in body
    assert f"mdshop: NG @ 1.90 → {split[1]:.0f} KM" in body
    # The oldest leg was fetched at 11:55, five minutes before NOW.
    assert data["oldest_price_age_seconds"] == 300.0
    assert "oldest price 5 min" in body
    assert "https://mbet.example/e/1" in body
    assert data["legs"][0]["link_kind"] == "match_page"
    # A leg without a URL gets no link line, never a guessed one.
    assert data["legs"][1]["url"] == ""
    assert data["min_return"] == round(
        min(stake * odds for stake, odds in zip(split, [2.20, 1.90], strict=True)), 2
    )


def test_unknown_kickoff_and_age_are_said_not_guessed():
    surebet = _surebet()
    surebet["kickoff"] = None
    for leg in surebet["stakes"]:
        leg["fetched_at"] = None

    body, data = surebet_summary(surebet, now=NOW)

    assert "kickoff unknown" in body
    assert "price age unknown" in body
    assert data["oldest_price_age_seconds"] is None
    assert format_kickoff("not a date") == "kickoff unknown"


def test_a_non_http_destination_url_is_not_linked():
    surebet = _surebet()
    surebet["stakes"][0]["destination"]["url"] = "javascript:alert(1)"

    body, data = surebet_summary(surebet, now=NOW)

    assert "javascript:" not in body
    assert data["legs"][0]["url"] == ""


# ─── one message per scan ────────────────────────────────────────────────────


def test_one_scan_sends_one_message_for_all_its_new_surebets():
    transport = FakeTransport()
    manager = _manager(transport)

    queued = manager.notify_surebets(
        [_surebet("Sarajevo", 4.2), _surebet("Borac", 6.1), _surebet("Velez", 0.5)],
        mode="prematch",
        now=NOW,
    )

    assert queued is True
    assert manager.wait_idle()
    assert len(transport.attempts) == 1
    message = transport.attempts[0]
    assert message.kind == "surebet"
    assert message.title.startswith("2 new surebets (best 6.10%)")
    # Best first; the one under the threshold is not in it.
    assert message.body.index("Borac") < message.body.index("Sarajevo")
    assert "Velez" not in message.body
    assert len(message.members) == 2


def test_an_already_alerted_surebet_is_left_out_of_the_next_scans_message():
    transport = FakeTransport()
    manager = _manager(transport)
    manager.notify_surebets([_surebet("Sarajevo")], mode="prematch", now=NOW)
    assert manager.wait_idle()

    assert manager.notify_surebets([_surebet("Sarajevo")], mode="prematch", now=NOW) is False
    manager.notify_surebets(
        [_surebet("Sarajevo"), _surebet("Borac")], mode="prematch", now=NOW
    )
    assert manager.wait_idle()

    assert len(transport.attempts) == 2
    assert "Borac" in transport.attempts[1].body
    assert "Sarajevo" not in transport.attempts[1].body
    assert manager.snapshot()["suppressed"] == 2


def test_a_long_scan_holds_the_rest_back_for_the_next_message():
    transport = FakeTransport()
    manager = _manager(transport)
    surebets = [_surebet(f"Team{index}", 4.0 + index / 100) for index in range(12)]

    manager.notify_surebets(surebets, mode="prematch", now=NOW)
    assert manager.wait_idle()
    first = transport.attempts[0]
    assert len(first.members) == MAX_SUREBETS_PER_MESSAGE
    assert "+4 more on the dashboard" in first.body

    manager.notify_surebets(surebets, mode="prematch", now=NOW)
    assert manager.wait_idle()
    assert len(transport.attempts[1].members) == 4


def test_a_failed_batch_forgets_every_surebet_it_stood_for():
    transport = FakeTransport(failures=99)
    manager = _manager(transport, retry_attempts=1)
    manager.notify_surebets([_surebet("Sarajevo"), _surebet("Borac")], mode="prematch", now=NOW)
    assert manager.wait_idle()

    transport.failures = 0
    assert manager.notify_surebets(
        [_surebet("Sarajevo"), _surebet("Borac")], mode="prematch", now=NOW
    )
    assert manager.wait_idle()
    assert len(transport.attempts[-1].members) == 2


def test_the_null_default_sends_and_writes_nothing(tmp_path):
    path = tmp_path / "alert_dedupe.json"
    manager = AlertManager(state_path=str(path))

    assert manager.notify_surebets([_surebet()], mode="prematch", now=NOW) is False
    assert not path.exists()


# ─── dedupe survives a restart ───────────────────────────────────────────────


def test_the_dedupe_record_survives_a_restart(tmp_path):
    path = str(tmp_path / "alert_dedupe.json")
    first = FakeTransport()
    before = _manager(first, state_path=path)
    before.notify_surebets([_surebet("Sarajevo")], mode="prematch", now=NOW)
    assert before.wait_idle()
    record = json.loads(Path(path).read_text(encoding="utf-8"))
    assert len(record["signatures"]) == 1

    second = FakeTransport()
    after = _manager(second, state_path=path)
    assert after.notify_surebets([_surebet("Sarajevo")], mode="prematch", now=NOW) is False
    assert after.wait_idle()
    assert second.attempts == []


def test_an_expired_or_malformed_record_does_not_suppress(tmp_path):
    path = tmp_path / "alert_dedupe.json"
    clock = [10_000.0]
    transport = FakeTransport()
    manager = _manager(transport, state_path=str(path), clock=lambda: clock[0])
    manager.notify_surebets([_surebet("Sarajevo")], mode="prematch", now=NOW)
    assert manager.wait_idle()

    clock[0] += 61 * 60
    restarted = _manager(transport, state_path=str(path), clock=lambda: clock[0])
    assert restarted.notify_surebets([_surebet("Sarajevo")], mode="prematch", now=NOW)
    assert restarted.wait_idle()

    path.write_text("{not json", encoding="utf-8")
    broken = _manager(FakeTransport(), state_path=str(path), clock=lambda: clock[0])
    assert broken.notify_surebets([_surebet("Sarajevo")], mode="prematch", now=NOW)
    assert broken.wait_idle()


def test_the_server_record_is_redirected_away_from_the_real_cache():
    assert api._ALERT_DEDUPE_FILE.endswith("alert_dedupe.json")
    assert os.path.realpath(os.path.dirname(api._ALERT_DEDUPE_FILE)) == os.path.realpath(
        api.CACHE_DIR
    )
    assert api.alert_manager._resolve_state_path() == api._ALERT_DEDUPE_FILE


# ─── secrets ─────────────────────────────────────────────────────────────────


def test_transports_never_put_the_token_or_url_in_the_message(monkeypatch):
    sent: list[tuple[str, bytes]] = []

    class _Response:
        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def read(self, size: int) -> bytes:
            return b""

    def fake_urlopen(request, timeout):
        sent.append((request.full_url, request.data))
        return _Response()

    monkeypatch.setattr(alerts_module.urllib.request, "urlopen", fake_urlopen)
    transport = FakeTransport()
    manager = _manager(transport)
    manager.notify_surebets([_surebet()], mode="prematch", now=NOW)
    assert manager.wait_idle()
    alert = transport.attempts[0]

    WebhookTransport("https://hooks.example/SECRETHOOK").send(alert)
    TelegramTransport("123:SECRETTOKEN", "42").send(alert)

    webhook_body = json.loads(sent[0][1].decode("utf-8"))
    assert webhook_body["data"]["surebets"][0]["legs"][0]["stake"] is not None
    for _url, data in sent:
        assert b"SECRETHOOK" not in data
        assert b"SECRETTOKEN" not in data
    assert "SECRET" not in repr(manager)


def test_telegram_text_stays_under_the_bot_api_limit():
    alert = Alert("surebet", "sig", "title", "x" * 10_000)

    assert len(telegram_text(alert)) <= 4000


# ─── dispatch before the persist ─────────────────────────────────────────────


def test_the_surebet_message_is_queued_before_the_scan_caches_persist(monkeypatch):
    order: list[str] = []

    async def stage(*args, **kwargs):
        return None

    async def persist(*args, **kwargs):
        order.append("persist")

    monkeypatch.setattr(api, "_closing_capture_stage", stage)
    monkeypatch.setattr(api, "_opportunity_stage", stage)
    monkeypatch.setattr(api, "_stamp_first_seen", lambda *args: None)
    monkeypatch.setattr(api, "_publish_caches_stage", persist)
    monkeypatch.setattr(
        api, "_scan_metrics_stage", lambda *args: (order.append("metrics") or (1.0, 1, []))
    )
    monkeypatch.setattr(api, "_publish_stage", lambda *args: order.append("publish"))
    monkeypatch.setattr(
        api,
        "_notify_surebet_alerts",
        lambda mode, surebets: order.append(f"alert:{len(surebets)}"),
    )
    state = SimpleNamespace(
        status=api.ScanStatus(), surebets=[], matches=[], report=[]
    )
    product = SimpleNamespace(
        groups=[],
        surebets=[_surebet()],
        all_matches=[],
        price_dropped=[],
        quarantined=set(),
        scan_metrics=None,
        scan_finished_at=NOW + timedelta(seconds=1),
    )

    asyncio.run(api._finalize_stage("prematch", state, product, 0.0, api._StageClock()))

    assert order == ["alert:1", "persist", "metrics", "publish"]


def test_the_scan_alert_helper_still_sends_its_surebets_as_one_message(monkeypatch):
    transport = FakeTransport()
    manager = _manager(transport)
    monkeypatch.setattr(api, "alert_manager", manager)

    api._notify_surebet_alerts("prematch", [_surebet("Sarajevo"), _surebet("Borac")])
    assert manager.wait_idle()

    assert len(transport.attempts) == 1
