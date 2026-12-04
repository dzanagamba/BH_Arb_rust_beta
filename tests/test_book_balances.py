"""M12-5: book balances are numbers the operator types in.

WHAT THESE TESTS PROVE
----------------------
A balance is stored per book in ``cache/book_balances.json`` and read back
through ``GET /api/balances``; ``PUT /api/balances/{book}`` sets, overwrites
or (with ``null``) removes one entry, and nothing but the operator's typing
ever changes the file. A book that is not configured answers 404, an amount
outside ``0 … 1_000_000`` (or not a number at all) answers 422 and stores
nothing, and the route needs a key like every other ``/api`` route.

WHAT THESE TESTS DO NOT PROVE
-----------------------------
They do not prove the balances match a real account: the scanner never reads
one (Rejected table), so the number is only as true as the operator keeps it.
"""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from server import api
from server.app import app
from server.auth import ApiKeyStore


def _client(monkeypatch) -> TestClient:
    monkeypatch.setattr(api, "_book_balances", {})
    return TestClient(app)


def _put(client: TestClient, book: str, amount: object) -> object:
    return client.put(f"/api/balances/{book}", json={"amount": amount})


def test_a_balance_is_set_read_back_and_overwritten(tmp_path, monkeypatch):
    client = _client(monkeypatch)

    assert _put(client, "mbet", 120).status_code == 200
    balances = client.get("/api/balances").json()["balances"]
    assert balances["mbet"]["amount"] == 120.0

    assert _put(client, "mbet", 90.5).status_code == 200
    assert client.get("/api/balances").json()["balances"]["mbet"]["amount"] == 90.5


def test_an_amount_is_stored_rounded_with_a_timestamp(tmp_path, monkeypatch):
    client = _client(monkeypatch)

    _put(client, "mbet", 10.126)

    entry = client.get("/api/balances").json()["balances"]["mbet"]
    assert entry["amount"] == 10.13
    assert re.match(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}", entry["updated_at"])


def test_null_removes_the_entry(tmp_path, monkeypatch):
    client = _client(monkeypatch)

    _put(client, "mbet", 120)
    assert _put(client, "mbet", None).status_code == 200

    assert client.get("/api/balances").json()["balances"] == {}


def test_an_unknown_book_is_404(tmp_path, monkeypatch):
    client = _client(monkeypatch)

    response = _put(client, "not-a-book", 5)

    assert response.status_code == 404
    assert client.get("/api/balances").json()["balances"] == {}


@pytest.mark.parametrize("amount", [-1, "x", 2e6, True])
def test_a_bad_amount_is_422_and_stores_nothing(tmp_path, monkeypatch, amount):
    client = _client(monkeypatch)

    response = _put(client, "mbet", amount)

    assert response.status_code == 422, amount
    assert api._book_balances == {}
    assert not Path(api._BOOK_BALANCES_FILE).exists()


@pytest.mark.parametrize("literal", ["NaN", "Infinity", "-Infinity"])
def test_a_non_finite_json_number_is_422(tmp_path, monkeypatch, literal):
    client = _client(monkeypatch)

    response = client.put(
        "/api/balances/mbet",
        content=f'{{"amount": {literal}}}'.encode(),
        headers={"Content-Type": "application/json"},
    )

    assert response.status_code == 422, literal
    assert api._book_balances == {}


def test_zero_is_a_valid_balance(tmp_path, monkeypatch):
    client = _client(monkeypatch)

    assert _put(client, "mbet", 0).status_code == 200
    assert client.get("/api/balances").json()["balances"]["mbet"]["amount"] == 0.0


def test_the_routes_need_a_key(tmp_path, monkeypatch):
    monkeypatch.setattr(api, "_book_balances", {})
    monkeypatch.setattr(api, "api_key_store", ApiKeyStore(str(tmp_path / "keys.json")))
    monkeypatch.setattr(api, "API_KEY", "secret")
    client = TestClient(app)

    assert client.get("/api/balances").status_code == 401
    assert client.put("/api/balances/mbet", json={"amount": 1}).status_code == 401

    headers = {"X-API-Key": "secret"}
    assert client.get("/api/balances", headers=headers).status_code == 200
    assert client.put("/api/balances/mbet", json={"amount": 1}, headers=headers).status_code == 200


def test_a_read_key_cannot_set_a_balance(tmp_path, monkeypatch):
    store = ApiKeyStore(str(tmp_path / "keys.json"))
    token, _ = store.create("laptop", ["read"])
    monkeypatch.setattr(api, "_book_balances", {})
    monkeypatch.setattr(api, "api_key_store", store)
    monkeypatch.setattr(api, "API_KEY", "")
    client = TestClient(app)

    assert client.get("/api/balances", headers={"X-API-Key": token}).status_code == 200
    assert client.put("/api/balances/mbet", json={"amount": 1}, headers={"X-API-Key": token}).status_code == 403


def test_the_value_survives_a_save_module_reset_and_load(tmp_path, monkeypatch):
    client = _client(monkeypatch)

    _put(client, "mbet", 120)
    saved = json.loads(Path(api._BOOK_BALANCES_FILE).read_text(encoding="utf-8"))
    assert saved["mbet"]["amount"] == 120.0

    # A restart loses the module state but not the file.
    monkeypatch.setattr(api, "_book_balances", {})
    api._load_book_balances()

    assert api._book_balances["mbet"]["amount"] == 120.0
    assert client.get("/api/balances").json()["balances"]["mbet"]["amount"] == 120.0


def test_a_corrupt_file_loads_as_empty(tmp_path, monkeypatch):
    monkeypatch.setattr(api, "_book_balances", {})
    Path(api._BOOK_BALANCES_FILE).write_text("{not json", encoding="utf-8")

    api._load_book_balances()

    assert api._book_balances == {}


def test_the_store_is_redirected_away_from_the_real_cache(monkeypatch):
    """The conftest map points the store at the per-run temp cache."""

    assert Path(api._BOOK_BALANCES_FILE).parent != Path("cache").resolve()
    assert api._BOOK_BALANCES_FILE.endswith("book_balances.json")
