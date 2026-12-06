"""One SQLite connection policy for the runtime database.

`Storage`, `BetStore` and the maintenance runner all open
`cache/bh_arb.sqlite3`. They used to each spell out the connection: every one
set `journal_mode=WAL`, but only `Storage` also set `synchronous=NORMAL`, so the
same file was opened under two durability policies depending on which store
happened to run. This module is the one place that decides.

The policy is WAL with `synchronous=NORMAL` (docs/STORAGE.md): durable across an
application crash, not a power-loss guarantee, and the right trade for a single
scanner process whose data is reproducible from feeds. WAL mode persists in the
database file; `synchronous` is per connection, which is why setting it on one
store's connection did not cover the others.

Read-only connections deliberately do not touch WAL state or the pragmas: a dry
run must be able to count what it would prune without changing the file.
"""

from __future__ import annotations

import sqlite3
from pathlib import Path
from types import TracebackType
from typing import Literal

#: Busy timeout for every connection. A maintenance job holds its own handle
#: while the scanner appends history, so a lock is expected, not exceptional.
SQLITE_TIMEOUT_SECONDS = 30


class ClosingConnection(sqlite3.Connection):
    """A connection that the outermost ``with`` block also closes.

    ``sqlite3.Connection.__exit__`` only commits or rolls back, so every
    ``with connect(...) as connection:`` used to leave its handle open until
    garbage collection. On Windows an open handle locks the file: a temporary
    store could not be removed and a pruned database stayed held. The stores
    nest ``with connection:`` inside the opening block for a transaction, so
    only the outermost exit closes; the inner ones keep their commit/rollback.
    """

    _with_depth = 0

    def __enter__(self) -> ClosingConnection:
        self._with_depth += 1
        super().__enter__()
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        traceback: TracebackType | None,
    ) -> Literal[False]:
        self._with_depth -= 1
        try:
            super().__exit__(exc_type, exc, traceback)
        finally:
            if self._with_depth == 0:
                self.close()
        return False


def connect(path: str | Path) -> sqlite3.Connection:
    """Open the shared database read-write under the one connection policy."""
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    connection = sqlite3.connect(
        str(path), timeout=SQLITE_TIMEOUT_SECONDS, factory=ClosingConnection
    )
    connection.row_factory = sqlite3.Row
    connection.execute("PRAGMA journal_mode=WAL")
    connection.execute("PRAGMA synchronous=NORMAL")
    return connection


def connect_readonly(path: str | Path) -> sqlite3.Connection:
    """Open an existing database without creating, migrating or touching WAL."""
    # as_uri() percent-encodes the path: a checkout under a folder with `#`,
    # `?` or `%` in its name used to open the wrong file.
    uri = f"{Path(path).resolve().as_uri()}?mode=ro"
    connection = sqlite3.connect(
        uri, uri=True, timeout=SQLITE_TIMEOUT_SECONDS, factory=ClosingConnection
    )
    connection.row_factory = sqlite3.Row
    return connection
