"""`scrapers.common.loads_json` / `response_json`: jiter speed, stdlib results.

The adapters decode every book response with these helpers instead of
``response.json()``. The contract is that nothing a parser or the wire schema
sees changes: every captured payload decodes to the same Python values, and
every body pydantic-core refuses is decided by ``json.loads`` exactly as before.
"""

from __future__ import annotations

import json
import math
from pathlib import Path
from typing import Any

import httpx
import pytest

from scrapers.common import loads_json, response_json

FIXTURES = Path(__file__).parent / "fixtures"
CAPTURES = sorted(
    [*FIXTURES.glob("markets/*.json"), *FIXTURES.glob("wire/*.json")]
)


def _same(left: Any, right: Any) -> bool:
    """Equal values *and* types (``1 == 1.0`` would hide an int/float flip)."""
    if type(left) is not type(right):
        return False
    if isinstance(left, dict):
        return list(left) == list(right) and all(
            _same(left[key], right[key]) for key in left
        )
    if isinstance(left, list):
        return len(left) == len(right) and all(
            _same(a, b) for a, b in zip(left, right, strict=True)
        )
    return bool(left == right)


@pytest.mark.parametrize("path", CAPTURES, ids=lambda p: f"{p.parent.name}/{p.name}")
def test_every_capture_decodes_to_the_stdlib_values(path: Path) -> None:
    raw = path.read_bytes()
    assert _same(loads_json(raw), json.loads(raw))


def test_prices_keep_their_exact_float_value() -> None:
    raw = b'[1.0, 1.85, 2.1, 3.333333333333333, 1.7976931348623157e308, 5e-324, 10]'
    decoded = loads_json(raw)
    assert _same(decoded, json.loads(raw))
    assert type(decoded[-1]) is int


@pytest.mark.parametrize(
    "raw",
    [
        b'{"odd": NaN}',
        b'{"id": 123456789012345678901234567890}',  # wider than 64 bits
        b'{"a": 1, "a": 2}',  # a repeated key: the last one wins
        b'"\\ud800"',  # a lone surrogate, refused by pydantic-core
        b'\xef\xbb\xbf{"events": []}',  # a UTF-8 byte-order mark
        '{"events": [1]}'.encode("utf-16"),  # a UTF-16 body
    ],
    ids=["nan", "bigint", "duplicate-key", "lone-surrogate", "bom", "utf16"],
)
def test_edge_bodies_decode_as_the_stdlib_decodes_them(raw: bytes) -> None:
    expected = json.loads(raw)
    decoded = loads_json(raw)
    if isinstance(expected, dict) and isinstance(expected.get("odd"), float):
        assert math.isnan(decoded["odd"])
    else:
        assert _same(decoded, expected)


@pytest.mark.parametrize("raw", [b"", b"<html>challenge</html>", b'{"a": 1', b"[1,]", b"1 2", b"\xff\xfe\x00"])
def test_a_non_json_body_raises_the_stdlib_error(raw: bytes) -> None:
    with pytest.raises(ValueError) as stdlib:
        json.loads(raw)
    with pytest.raises(ValueError) as ours:
        loads_json(raw)
    assert type(ours.value) is type(stdlib.value)
    assert str(ours.value) == str(stdlib.value)


def test_a_double_serialised_text_body_decodes() -> None:
    # SportPlus sometimes serialises its payload twice: the outer body is a
    # JSON string holding the real document.
    inner = loads_json(b'"{\\"matches\\": [1, 2]}"')
    assert inner == '{"matches": [1, 2]}'
    assert loads_json(inner) == {"matches": [1, 2]}


def test_response_json_reads_the_httpx_body() -> None:
    response = httpx.Response(200, content=b'{"events": [{"odd": 1.85}]}')
    assert _same(response_json(response), response.json())


def test_response_json_falls_back_to_a_doubles_own_json() -> None:
    class _Double:
        def json(self) -> Any:
            return {"from": "json()"}

    assert response_json(_Double()) == {"from": "json()"}
