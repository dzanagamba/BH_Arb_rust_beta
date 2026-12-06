"""The one atomic file replace for runtime state, safe on Windows.

POSIX lets ``os.replace`` rename over a file another handle has open. Windows
refuses with ``PermissionError`` while any handle without delete sharing holds
the target: a reader in another thread (Python's ``open`` never shares delete),
an antivirus or a search indexer. Those holds last milliseconds, so the rename
is retried a few times on Windows before the caller's own failure handling
runs. Elsewhere a ``PermissionError`` is a real permission problem and is
raised at once. Only the local rename is repeated, never a request.
"""

from __future__ import annotations

import os
import time

#: Attempts before the ``PermissionError`` reaches the caller (Windows only).
REPLACE_ATTEMPTS = 5
#: Linear backoff step between attempts; the whole budget is about 0.5 s.
REPLACE_BACKOFF_SECONDS = 0.05
#: Whether a ``PermissionError`` can be a transient sharing hold (test seam).
SHARING_HOLDS = os.name == "nt"


def replace_file(source: str | os.PathLike[str], target: str | os.PathLike[str]) -> None:
    """``os.replace(source, target)``, retrying a transient Windows sharing hold."""
    for attempt in range(REPLACE_ATTEMPTS):
        try:
            os.replace(source, target)
            return
        except PermissionError:
            if not SHARING_HOLDS or attempt == REPLACE_ATTEMPTS - 1:
                raise
            time.sleep(REPLACE_BACKOFF_SECONDS * (attempt + 1))
