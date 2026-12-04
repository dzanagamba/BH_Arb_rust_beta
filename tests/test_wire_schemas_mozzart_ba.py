"""SR12-6: strict wire schemas for the Mozzart portal API.

WHAT THESE TESTS PROVE
----------------------
The mozzartbet adapter reads the Bosnian Mozzart portal
(www.mozzart.ba — the same book as mozzartbet.ba; evidence in
``docs/evidence/2026-11-21-sr12-6-scan/README.md``) over plain HTTP, so its
three raw shapes are validated at the boundary exactly like every other
book's:

* The dated captures (``tests/fixtures/wire/mozzart_ba_*.json``) satisfy the
  ``betOffer2`` page, the ``getAllGames`` catalog and the ``getBettingOdds``
  batch schemas with no unknown keys.
* A renamed ``total``/``startTime``, a negative total or a price cell of the
  wrong type is ``schema_drift``: the adapter raises ``ScrapeError`` and the
  book drops out of the scan (fail closed), never a silent empty page.
* A ``null`` odds cell is the portal's suspended pick (SR4-10's batch form):
  legitimate, and never a leg.
* An unknown key is kept (``extra="allow"``) and counted in
  ``bh_wire_unknown_keys_total``, never fatal.
* A non-JSON body is ``schema_drift`` through the adapter's decode path.
* The discovery row's learned table carries exactly the families the platform
  parser consumes, with the platform's own game ids.

WHAT THESE TESTS DO NOT PROVE
-----------------------------
That the portal keeps these shapes across deployments: SR4-4's structural
drift alarm owns that, with these validators as the hard floor.
"""

from __future__ import annotations

import asyncio
import json
import logging
from pathlib import Path
from typing import Any

import pytest

from scrapers import mozzartbet as mozzart_module
from scrapers.errors import ScrapeError, ScrapeKind
from scrapers.wire_schemas import (
    validate_mozzart_ba_catalog,
    validate_mozzart_ba_list,
    validate_mozzart_ba_odds,
)
from server.observability import metrics

WIRE = Path(__file__).resolve().parents[1] / "tests" / "fixtures" / "wire"


def _load(name: str) -> Any:
    return json.loads((WIRE / name).read_text(encoding="utf-8"))["payload"]


@pytest.fixture(autouse=True)
def _fresh_metrics():
    metrics.reset_values()
    yield
    metrics.reset_values()


class _FakeResponse:
    def __init__(self, payload: Any = None, error: Exception | None = None) -> None:
        self._payload = payload
        self._error = error

    def json(self) -> Any:
        if self._error is not None:
            raise self._error
        return self._payload


def test_every_capture_satisfies_its_schema():
    page = validate_mozzart_ba_list(_load("mozzart_ba_betoffer2_page.json"))
    catalog = validate_mozzart_ba_catalog(_load("mozzart_ba_all_games.json"))
    odds = validate_mozzart_ba_odds(_load("mozzart_ba_odds_batch.json"))

    assert page.total == 1046 and len(page.matches) == 3
    assert "1" in catalog
    assert len(odds) == 3
    assert metrics.render().count('bh_wire_unknown_keys_total{book="mozzartbet"') == 0


def test_a_renamed_total_is_drift():
    payload = _load("mozzart_ba_betoffer2_page.json")
    payload["totalCount"] = payload.pop("total")

    with pytest.raises(ScrapeError) as caught:
        validate_mozzart_ba_list(payload)
    assert caught.value.kind is ScrapeKind.SCHEMA_DRIFT
    assert "total" in str(caught.value)


def test_a_negative_total_is_drift():
    payload = _load("mozzart_ba_betoffer2_page.json")
    payload["total"] = -1

    with pytest.raises(ScrapeError) as caught:
        validate_mozzart_ba_list(payload)
    assert caught.value.kind is ScrapeKind.SCHEMA_DRIFT


def test_a_shell_of_the_wrong_type_is_drift():
    payload = _load("mozzart_ba_betoffer2_page.json")
    payload["matches"][0]["startTime"] = "2026-11-24T17:45:00Z"

    with pytest.raises(ScrapeError) as caught:
        validate_mozzart_ba_list(payload)
    assert caught.value.kind is ScrapeKind.SCHEMA_DRIFT


def test_a_renamed_kodds_is_drift():
    payload = _load("mozzart_ba_odds_batch.json")
    payload[0]["prices"] = payload[0].pop("kodds")

    with pytest.raises(ScrapeError) as caught:
        validate_mozzart_ba_odds(payload)
    assert caught.value.kind is ScrapeKind.SCHEMA_DRIFT


def test_a_price_cell_of_the_wrong_type_is_drift():
    payload = _load("mozzart_ba_odds_batch.json")
    for cell in payload[0]["kodds"].values():
        if isinstance(cell, dict):
            cell["value"] = {"odd": "1.38"}
            break

    with pytest.raises(ScrapeError) as caught:
        validate_mozzart_ba_odds(payload)
    assert caught.value.kind is ScrapeKind.SCHEMA_DRIFT
    assert "value" in str(caught.value)


def test_null_cells_are_the_suspended_pick_and_stay_legitimate():
    payload = _load("mozzart_ba_odds_batch.json")
    nulls = [cell for row in payload for cell in row["kodds"].values() if cell is None]

    assert nulls, "the capture freezes at least one suspended cell"
    assert len(validate_mozzart_ba_odds(payload)) == len(payload)


def test_an_empty_batch_is_legitimate():
    assert validate_mozzart_ba_odds([]) == []


def test_an_unknown_key_is_kept_counted_and_logged(caplog):
    payload = _load("mozzart_ba_odds_batch.json")
    payload[0]["brandNewRowField"] = 1

    with caplog.at_level(logging.INFO, logger="scrapers.wire_schemas"):
        validate_mozzart_ba_odds(payload)

    assert (
        'bh_wire_unknown_keys_total{book="mozzartbet",field="brandNewRowField",'
        'level="oddsrow"} 1' in metrics.render()
    )
    assert "brandNewRowField" in caplog.text


def test_a_missing_union_group_is_a_missing_declaration():
    catalog = _load("mozzart_ba_all_games.json")
    catalog["1"] = [
        group for group in catalog["1"]
        if group["name"] != mozzart_module.DISCOVERY_GROUP
    ]

    with pytest.raises(ScrapeError) as caught:
        mozzart_module.resolve_discovery_ids(catalog)
    assert caught.value.kind is ScrapeKind.SCHEMA_DRIFT
    assert mozzart_module.DISCOVERY_GROUP in str(caught.value)


def test_the_union_ids_are_deduplicated():
    catalog = _load("mozzart_ba_all_games.json")
    union = next(
        group for group in catalog["1"]
        if group["name"] == mozzart_module.DISCOVERY_GROUP
    )
    assert len(union["subgameIds"]) > len(set(union["subgameIds"]))

    ids = mozzart_module.resolve_discovery_ids(catalog)

    assert len(ids) == len(set(ids))


def test_a_non_json_body_is_schema_drift():
    response = _FakeResponse(error=ValueError("not json"))

    with pytest.raises(ScrapeError) as caught:
        asyncio.run(mozzart_module._decode_odds_batch(response, "betting-odds"))
    assert caught.value.kind is ScrapeKind.SCHEMA_DRIFT


def test_the_learned_table_is_exactly_the_scanner_families():
    discovery = _load("mozzart_ba_odds_discovery.json")
    meta = mozzart_module.learn_family_table(discovery)

    families = mozzart_module.FAMILIES
    by_short: dict[str, int] = {}
    for _sid, (_gid, short, _gname) in meta.items():
        by_short[short] = by_short.get(short, 0) + 1

    # The 2026-11-21 discovery capture predates the optional half families.
    assert set(by_short) == set(families) - mozzart_module.OPTIONAL_FAMILIES
    assert by_short == {"ki": 3, "ds": 3, "ug": 9, "tgg": 2, "1pp": 3}, by_short
    for _sid, (gid, short, _gname) in meta.items():
        assert gid == families[short][0]


def test_an_unpriced_cell_yields_no_leg_and_does_not_drop_the_event():
    batch = _load("mozzart_ba_odds_batch.json")
    page = _load("mozzart_ba_betoffer2_page.json")
    discovery = _load("mozzart_ba_odds_discovery.json")
    meta = mozzart_module.learn_family_table(discovery)
    shells = {str(row["id"]): row for row in page["matches"]}

    # The first priced cell family (1X2) goes null: the event keeps its other
    # markets, exactly as a suspended pick behaved on the platform feed.
    ki_ids = {sid for sid, (gid, _s, _n) in meta.items() if gid == 1}
    for sid in ki_ids:
        if isinstance(batch[0]["kodds"].get(str(sid)), dict):
            batch[0]["kodds"][str(sid)] = None

    matches = mozzart_module._build_matches(shells, batch, meta, False, set())

    assert matches
    first = next(m for m in matches if str(m.event_id) == str(batch[0]["id"]))
    types = {market.market_type.value for market in first.markets}
    assert "1x2" not in types
    assert types
