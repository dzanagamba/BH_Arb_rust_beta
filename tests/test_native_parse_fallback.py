"""S1: a Rust panic in the native decoder falls back to the Python path.

pyo3 raises a panic as ``pyo3_runtime.PanicException``, a ``BaseException``
subclass, so ``except Exception`` let it escape and fail the book: a new
failure mode the optional decoder promises never to add. These tests run
without the built extension (a fake module stands in for it), unlike
``test_native_parse.py``, which skips without it.
"""

from __future__ import annotations

import asyncio
import types

import pytest

from scrapers import native


class _Resp:
    content = b"{}"


def _module_raising(exc: BaseException, **attrs) -> types.SimpleNamespace:
    def mbet_page(body: bytes):
        raise exc

    return types.SimpleNamespace(mbet_page=mbet_page, **attrs)


def _pyo3_panic() -> BaseException:
    """An exception of the class pyo3 raises on a panic, without pyo3."""
    panic = type("PanicException", (BaseException,), {"__module__": "pyo3_runtime"})
    return panic("called `Option::unwrap()` on a `None` value")


@pytest.fixture(autouse=True)
def _native_on(monkeypatch):
    monkeypatch.delenv("BH_ARB_PARSER", raising=False)


def test_a_pyo3_panic_falls_back_to_python(monkeypatch):
    monkeypatch.setattr(native, "_native", _module_raising(_pyo3_panic()))
    monkeypatch.setattr(native, "_PANIC", None)

    assert native.decode("mbet_page", _Resp()) is None


def test_the_panic_type_the_extension_exports_is_used(monkeypatch):
    class ExportedPanic(BaseException):
        pass

    module = _module_raising(ExportedPanic("boom"), PanicException=ExportedPanic)
    monkeypatch.setattr(native, "_native", module)
    monkeypatch.setattr(native, "_PANIC", native._panic_type(module))

    assert native.decode("mbet_page", _Resp()) is None


def test_an_ordinary_native_error_still_falls_back(monkeypatch):
    monkeypatch.setattr(native, "_native", _module_raising(ValueError("bad body")))

    assert native.decode("mbet_page", _Resp()) is None


@pytest.mark.parametrize(
    "exc",
    [KeyboardInterrupt(), SystemExit(1), asyncio.CancelledError()],
    ids=["interrupt", "exit", "cancelled"],
)
def test_an_interrupt_exit_or_cancel_is_never_swallowed(monkeypatch, exc):
    monkeypatch.setattr(native, "_native", _module_raising(exc))

    with pytest.raises(type(exc)):
        native.decode("mbet_page", _Resp())
