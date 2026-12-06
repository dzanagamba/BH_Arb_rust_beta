"""The native decoder (``parsers/``) matches the Python path it replaces.

The extension is optional: without it these tests skip, and the adapters run
their Python path. With it, every payload either comes back exactly as the
Python path would produce it, or as ``None`` (the adapter then runs Python).
The Python path is the oracle throughout.
"""

from __future__ import annotations

import copy
import json
import re
from collections import Counter
from pathlib import Path
from typing import Any

import pytest
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st
from pydantic import ValidationError

bh_arb_parse = pytest.importorskip("bh_arb_parse")

from engine import structural_drift as sd  # noqa: E402
from scrapers import mbet, mozzartbet, native, wire_schemas  # noqa: E402
from scrapers.errors import ScrapeError  # noqa: E402

WIRE = Path("tests/fixtures/wire")
MARKETS = Path("tests/fixtures/markets")


class _Resp:
    def __init__(self, body: bytes) -> None:
        self.content = body

    def json(self) -> Any:
        return json.loads(self.content)


def _python_shape(payload: Any) -> tuple[bool, list[str], list[str]]:
    if not sd._informative(payload):
        return (False, [], [])
    required, optional = sd._structure(payload)
    return (True, sorted(sd._entries(required)), sorted(optional))


def _native_shape(payload: Any) -> tuple[bool, list[str], list[str]] | None:
    result = bh_arb_parse.shape(json.dumps(payload).encode())
    if result is None:
        return None
    _payload, informative, points, optional, _unknown = result
    return (informative, points, optional)


# ---- fixtures -------------------------------------------------------------


def _mozzart_odds_rows() -> list[dict]:
    return json.loads((WIRE / "mozzart_ba_odds_batch.json").read_text("utf-8"))["payload"]


def _mozzart_list() -> dict:
    return json.loads((WIRE / "mozzart_ba_betoffer2_page.json").read_text("utf-8"))["payload"]


def _mozzart_discovery() -> list[dict]:
    return json.loads((WIRE / "mozzart_ba_odds_discovery.json").read_text("utf-8"))["payload"]


def _mbet_page(events: int = 12) -> dict:
    """An events page in MBet's shape, built from the dated odds fixture."""
    fixture = json.loads((MARKETS / "mbet_prematch.json").read_text("utf-8"))
    excluded = [
        key
        for key in json.loads(Path("config/bookmaker_markets.json").read_text("utf-8"))[
            "_excluded"
        ]["mbet"]
        if key.startswith("ofb:")
    ][:6]
    out = []
    for i in range(events):
        odds: dict[str, Any] = {}
        for key, entry in fixture["bets"].items():
            full = dict(entry)
            full.update(extras=None, manual_status=None, special_value=None,
                        special_value_order=0, keyboard_code_oddtype="7",
                        special_value_history=[], result=None, settlement=None)
            odds[key] = full
        for market in excluded:
            odds[f"{market}:{i}"] = {
                "value": 1.5 + i / 100, "market_key": market, "oddtype_key": f"{market}:{i}",
                "market_status": "ACTIVE", "oddtype_status": 1, "extras": {"x": [1, 2]},
            }
        odds["ofb:fhg:0"] = 2.25  # a bare-number entry
        odds["ofb:fhg:1+"] = None  # a null entry
        out.append({
            "id": f"e:fb:t{i}:000{i}",
            "id_sport": "fb",
            "finished": False,
            "competitors": [
                {"name": f"Domaći {i}", "id": 1, "logo": None},
                {"name": f"Gost {i}", "id": 2},
            ],
            "utc_scheduled": "2026-12-07T18:00:00Z",
            "tournament": {"name": "Premijer liga BiH", "id": 5},
            "category": {"name": "BiH"},
            "odds": odds,
            "ratio": 0.1,
        })
    return {"events": out, "count": events}


# ---- model fields ---------------------------------------------------------


def test_the_native_field_lists_are_the_python_models_fields():
    fields = bh_arb_parse.model_fields()
    for name in (
        "MbetResponse", "MbetOdd", "MozzartBaListPage", "MozzartBaMatch",
        "MozzartBaParticipant", "MozzartBaCompetition", "MozzartBaOdd",
        "MozzartBaOddsRow",
    ):
        model = getattr(wire_schemas, name)
        assert list(fields[name]) == list(model.model_fields), name


def test_the_mbet_projection_keeps_every_entry_key_the_adapter_reads():
    source = Path("scrapers/mbet.py").read_text("utf-8")
    read = set(re.findall(r'entry\.get\("([a-z_]+)"\)', source))
    assert read, "the adapter's entry readers moved; update this test"
    assert read <= set(bh_arb_parse.model_fields()["mbet_entry_keys"])


# ---- structural shape -----------------------------------------------------


@pytest.mark.parametrize(
    "payload",
    [
        [],
        {},
        {"events": []},
        {"filters": {"a": 1}},
        {"filters": {}},
        5,
        "x",
        None,
        [1, 2, None],
        [{"a": 1, "b": None}, {"a": None}, {"a": "x", "c": [1]}],
        {"k": [[{"a": 1}], [{"a": 2, "b": 3}]], "m": {"1": {"2": {"3": {"4": {"5": {"6": {"7": 1}}}}}}}},
        {str(i): i for i in range(80)},
        {f"key{i:03d}": {"n": i} for i in range(75)},
        {"a" * 210: {"b": {"c": 1}}},
        [{"x": True}, {"x": 1.5}, {"x": "s"}],
    ],
)
def test_the_native_shape_matches_python(payload):
    assert _native_shape(payload) == _python_shape(payload)


def test_the_native_shape_matches_python_on_the_captured_payloads():
    payloads = [_mozzart_odds_rows(), _mozzart_list(), _mozzart_discovery(), _mbet_page()]
    for payload in payloads:
        assert _native_shape(payload) == _python_shape(payload)


def test_a_non_ascii_key_sends_the_shape_to_python():
    assert _native_shape({"šifra": 1}) is None


_json_leaf = st.one_of(
    st.none(),
    st.booleans(),
    st.integers(min_value=-(2**70), max_value=2**70),
    st.floats(allow_nan=False, allow_infinity=False),
    st.text(max_size=5),
)
_json_key = st.one_of(
    st.sampled_from(["id", "name", "odds", "1", "22", "value", "events", ""]),
    st.text(min_size=0, max_size=4),
)
_json = st.recursive(
    _json_leaf,
    lambda children: st.one_of(
        st.lists(children, max_size=5),
        st.dictionaries(_json_key, children, max_size=6),
    ),
    max_leaves=40,
)


@settings(max_examples=400, deadline=None, suppress_health_check=[HealthCheck.too_slow])
@given(_json)
def test_the_native_decode_is_python_or_declines(payload):
    for ascii_only in (True, False):
        body = json.dumps(payload, ensure_ascii=ascii_only).encode()
        result = bh_arb_parse.shape(body)
        if result is None:
            assert _declinable(payload), payload
            continue
        decoded, informative, points, optional, _unknown = result
        assert _same(decoded, json.loads(body))
        assert (informative, points, optional) == _python_shape(payload)


def _same(a: Any, b: Any) -> bool:
    """Equal, with int/float kept apart and float bits compared exactly."""
    if type(a) is not type(b):
        return False
    if isinstance(a, float):
        return a.hex() == b.hex()
    if isinstance(a, dict):
        return list(a) == list(b) and all(_same(a[k], b[k]) for k in a)
    if isinstance(a, list):
        return len(a) == len(b) and all(_same(x, y) for x, y in zip(a, b, strict=True))
    return a == b


def _declinable(value: Any) -> bool:
    """A payload the native decoder may hand back to Python (see json.rs)."""
    if isinstance(value, bool):
        return False
    if isinstance(value, int):
        return value < -(2**63) or value >= 2**64
    if isinstance(value, float):
        return value == 0.0 or (value == int(value) and abs(value) >= 9.2e18)
    if isinstance(value, dict):
        return any(not k.isascii() or _declinable(v) for k, v in value.items())
    if isinstance(value, list):
        return any(_declinable(v) for v in value)
    return False


@pytest.mark.parametrize(
    "body",
    [b"[-0.0]", b"[-0]", b"[0.0]", b'{"a": 1, "a": 2}', b"[18446744073709551616]",
     b"[-9223372036854775809]", b"[NaN]", b"[1e400]", b"\xef\xbb\xbf[1]", b'["\\ud800"]',
     b"[1] x", b'"\xff"'],
)
def test_bodies_python_reads_differently_are_declined(body):
    assert bh_arb_parse.shape(body) is None


def test_floats_decode_bit_for_bit_like_python():
    import random
    import struct

    rng = random.Random(11)
    literals = []
    for _ in range(20000):
        roll = rng.random()
        if roll < 0.4:
            literals.append(f"{rng.uniform(1.01, 60):.2f}")
        elif roll < 0.7:
            bits = rng.getrandbits(64)
            value = struct.unpack("d", struct.pack("Q", bits))[0]
            if value == value and abs(value) != float("inf") and value != 0.0:
                literals.append(repr(value))
        else:
            whole = str(rng.randint(1, 10**rng.randint(1, 20)))
            frac = "".join(rng.choice("0123456789") for _ in range(rng.randint(1, 25)))
            literals.append(f"{whole}.{frac}e{rng.randint(-300, 290)}")
    body = ("[" + ",".join(literals) + "]").encode()
    python = json.loads(body)
    # Zero and integral floats from 2^63 up are declined by design (json.rs).
    keep = [
        i for i, v in enumerate(python)
        if v != 0.0 and abs(v) != float("inf") and not (v == int(v) and abs(v) >= 9.2e18)
    ]
    assert len(keep) > 12000
    body = ("[" + ",".join(literals[i] for i in keep) + "]").encode()
    decoded = bh_arb_parse.shape(body)[0]
    assert [v.hex() for v in decoded] == [v.hex() for v in json.loads(body)]


# ---- accept-side validator parity -----------------------------------------


def _python_unknown(validator_counts: Any) -> list[tuple[str, int]]:
    return sorted(validator_counts.items())


def _counts(fn, payload) -> Counter[str]:
    captured: Counter[str] = Counter()
    original = wire_schemas._record_unknown_keys

    def capture(counts, *, book):
        captured.update(counts)

    wire_schemas._record_unknown_keys = capture
    try:
        try:
            fn(payload)
        except ScrapeError:
            pass
    finally:
        wire_schemas._record_unknown_keys = original
    return captured


def _python_accepts(fn, payload) -> bool:
    try:
        fn(payload)
    except (ScrapeError, ValidationError):
        return False
    return True


def _mutations(payload: Any, rng_values: list[Any]) -> list[Any]:
    """Every payload with one value (at any path) replaced by each probe value."""
    out = []

    def walk(value: Any, setter) -> None:
        for probe in rng_values:
            out.append(setter(copy.deepcopy(probe)))
        if isinstance(value, dict):
            for key in list(value)[:8]:
                walk(value[key], lambda new, key=key, value=value, setter=setter: setter(
                    {**value, key: new}))
            out.append(setter({k: v for k, v in list(value.items())[1:]}))
        elif isinstance(value, list):
            for index in range(min(len(value), 2)):
                walk(value[index], lambda new, index=index, value=value, setter=setter: setter(
                    value[:index] + [new] + value[index + 1:]))

    walk(payload, lambda new: new)
    return out


_PROBES: list[object] = [None, True, 0, -1, 1.5, "1.5", "", [], {}, 10**30]


@pytest.mark.parametrize(
    ("native_fn", "python_fn", "payload"),
    [
        ("mozzart_odds_batch", wire_schemas.validate_mozzart_ba_odds, "odds"),
        ("mozzart_odds_batch", wire_schemas.validate_mozzart_ba_odds, "discovery"),
        ("mozzart_list_page", wire_schemas.validate_mozzart_ba_list, "list"),
        ("mbet_page", wire_schemas.validate_mbet_response, "mbet"),
    ],
)
def test_the_native_check_never_accepts_what_python_rejects(native_fn, python_fn, payload):
    base = {
        "odds": lambda: _mozzart_odds_rows()[:1],
        "discovery": _mozzart_discovery,
        "list": lambda: {"total": 3, "matches": _mozzart_list()["matches"][:1]},
        "mbet": lambda: _mbet_page(1),
    }[payload]()
    accepted = 0
    for mutated in _mutations(base, _PROBES):
        body = json.dumps(mutated).encode()
        result = getattr(bh_arb_parse, native_fn)(body)
        if result is None:
            continue
        accepted += 1
        assert _python_accepts(python_fn, json.loads(body)), mutated
        expected = sorted(_counts(python_fn, json.loads(body)).items())
        assert sorted((p, c) for p, c in result[4]) == expected
    assert accepted > 0


def test_python_float_strictness_matches_the_port():
    # A JSON int is a strict float (pydantic accepts it) and the port agrees.
    page = _mbet_page(1)
    next(iter(page["events"][0]["odds"].values()))["value"] = 2
    assert _python_accepts(wire_schemas.validate_mbet_response, page)
    assert bh_arb_parse.mbet_page(json.dumps(page).encode()) is not None


# ---- adapter outputs, native against Python --------------------------------


def _both(monkeypatch, fn, *args):
    monkeypatch.setenv("BH_ARB_PARSER", "python")
    expected = fn(*args)
    monkeypatch.setenv("BH_ARB_PARSER", "native")
    assert native.enabled()
    actual = fn(*args)
    return expected, actual


def _dump(matches) -> list[dict]:
    return [m.model_dump(exclude={"fetched_at"}) for m in matches]


def test_mbet_pages_parse_to_the_same_matches(monkeypatch):
    body = json.dumps(_mbet_page(12)).encode()
    calls = []
    real = bh_arb_parse.mbet_page
    monkeypatch.setattr(bh_arb_parse, "mbet_page", lambda b: calls.append(1) or real(b))
    expected_events, native_events = _both(monkeypatch, mbet._decode_page, _Resp(body), 0)
    assert calls, "the native path was not taken"
    scraper = mbet.MBetScraper()
    for live in (False, True):
        expected = scraper._parse_events(expected_events, set(), live, {"football"})
        actual = scraper._parse_events(native_events, set(), live, {"football"})
        assert expected or live, "the synthetic page must produce matches"
        assert _dump(actual) == _dump(expected)


def test_mozzart_batches_build_the_same_matches(monkeypatch):
    rows = _mozzart_odds_rows()
    shells = {str(m["id"]): m for m in _mozzart_list()["matches"]}
    for row in rows:
        shells.setdefault(str(row["id"]), {**_mozzart_list()["matches"][0], "id": row["id"]})
    body = json.dumps(rows).encode()
    assert bh_arb_parse.mozzart_odds_batch(body) is not None
    expected_rows, native_rows = _both(
        monkeypatch, mozzartbet._decode_odds_batch, _Resp(body), "betting-odds"
    )
    assert native_rows == expected_rows
    meta = mozzartbet.learn_family_table(_mozzart_discovery())
    assert meta
    expected = mozzartbet._build_pairs(shells, expected_rows, meta, False, set())
    actual = mozzartbet._build_pairs(shells, native_rows, meta, False, set())
    assert [k for k, _ in actual] == [k for k, _ in expected]
    assert _dump([m for _, m in actual]) == _dump([m for _, m in expected])


def test_mozzart_list_pages_decode_the_same(monkeypatch):
    body = json.dumps(_mozzart_list()).encode()
    assert bh_arb_parse.mozzart_list_page(body) is not None
    expected, actual = _both(monkeypatch, mozzartbet._decode_list_page, _Resp(body), 0)
    assert actual == expected


def test_a_rejected_payload_still_fails_through_the_python_path(monkeypatch):
    monkeypatch.setenv("BH_ARB_PARSER", "native")
    bad = json.dumps([{"id": "not-an-int", "kodds": {}}]).encode()
    with pytest.raises(ScrapeError):
        mozzartbet._decode_odds_batch(_Resp(bad), "betting-odds")
    with pytest.raises(ScrapeError):
        mbet._decode_page(_Resp(b"not json"), 0)


def test_both_paths_write_the_same_drift_baseline(monkeypatch, tmp_path):
    body = json.dumps(_mbet_page(3)).encode()
    for mode, name in (("python", "py.json"), ("native", "rs.json")):
        monkeypatch.setenv("BH_ARB_PARSER", mode)
        monkeypatch.setattr(sd, "DEFAULT_PATH", tmp_path / name)
        sd._STATE_CACHE.clear()
        mbet._decode_page(_Resp(body), 0)
    py = json.loads((tmp_path / "py.json").read_text("utf-8"))["baselines"]
    rs = json.loads((tmp_path / "rs.json").read_text("utf-8"))["baselines"]
    for entry in (*py.values(), *rs.values()):
        entry.pop("updated_at")
    assert py == rs and py


def test_the_parser_can_be_pinned_to_python(monkeypatch):
    monkeypatch.setenv("BH_ARB_PARSER", "python")
    assert not native.enabled()
    assert native.decode("mbet_page", _Resp(b"{}")) is None
