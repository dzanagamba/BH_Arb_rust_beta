"""The optional native response decoder (``bh_arb_parse``, built from ``parsers/``).

The extension decodes a response body, runs the accept side of the book's
strict wire schema, computes the structural-drift shape and counts unknown
keys, mostly without the GIL. It never decides a failure: for any payload it
does not accept with certainty it returns ``None`` and the adapter runs its
Python path unchanged, which produces the real error. Python remains the
oracle; ``tests/test_native_parse.py`` pins the two paths to the same output.

Without the built extension, or with ``BH_ARB_PARSER=python``, every call
returns ``None`` and the scan uses the Python path, exactly as before.
"""

from __future__ import annotations

import logging
import os
from typing import Any

logger = logging.getLogger(__name__)

try:  # pragma: no cover - depends on whether the extension is installed
    import bh_arb_parse as _native
except ImportError:  # pragma: no cover
    _native = None


def _panic_type(module: Any) -> type[BaseException] | None:
    """The extension's ``PanicException`` when the module exports it."""
    panic = getattr(module, "PanicException", None)
    if isinstance(panic, type) and issubclass(panic, BaseException):
        return panic
    return None


_PANIC = _panic_type(_native)


def _is_panic(exc: BaseException) -> bool:
    """Whether ``exc`` is a Rust panic surfaced by pyo3.

    pyo3 raises a panic as ``pyo3_runtime.PanicException``, which subclasses
    ``BaseException``, so ``except Exception`` misses it. The type is used when
    the extension exports it; otherwise it is recognised by pyo3's fixed
    module and class name. KeyboardInterrupt, SystemExit and CancelledError
    are never a panic.
    """
    if _PANIC is not None and isinstance(exc, _PANIC):
        return True
    cls = type(exc)
    return cls.__name__ == "PanicException" and cls.__module__ == "pyo3_runtime"


def enabled() -> bool:
    """Whether the native decoder is installed and not pinned off."""
    if _native is None:
        return False
    return os.getenv("BH_ARB_PARSER", "").strip().lower() != "python"


def _body(resp: Any) -> bytes | None:
    try:
        content = resp.content
    except Exception:  # noqa: BLE001 - a fake or streamed response: use Python
        return None
    if isinstance(content, bytes):
        return content
    return bytes(content) if isinstance(content, bytearray) else None


def decode(function: str, resp: Any) -> tuple[Any, bool, list[str], list[str], list] | None:
    """``(payload, informative, points, optional, unknown)`` or ``None``.

    ``None`` means "use the Python path": the extension is missing or pinned
    off, the response has no readable body, or the payload is outside what the
    native check accepts with certainty.
    """
    if not enabled():
        return None
    body = _body(resp)
    if body is None:
        return None
    try:
        return getattr(_native, function)(body)
    except Exception as exc:  # noqa: BLE001 - never a new failure mode
        logger.warning("native %s failed, using the Python path: %s", function, exc)
        return None
    except BaseException as exc:
        # A Rust panic is a BaseException (pyo3_runtime.PanicException); it is
        # a native failure like any other. Everything else (interrupt, exit,
        # task cancellation) propagates untouched.
        if not _is_panic(exc):
            raise
        logger.warning("native %s panicked, using the Python path: %s", function, exc)
        return None


__all__ = ["decode", "enabled"]
