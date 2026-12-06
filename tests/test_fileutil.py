"""The one atomic replace for runtime files (engine.fileutil).

Windows refuses to rename over a file another handle holds open; the holds are
brief, so the replace retries a few times there and nowhere else.
"""

from __future__ import annotations

import os

import pytest

from engine import fileutil


@pytest.fixture
def flaky_replace(monkeypatch):
    """`os.replace` that fails with PermissionError a given number of times."""
    calls: list[tuple[str, str]] = []
    real_replace = os.replace
    state = {"failures": 0}

    def replace(source, target):
        calls.append((str(source), str(target)))
        if state["failures"] > 0:
            state["failures"] -= 1
            raise PermissionError(13, "The process cannot access the file")
        real_replace(source, target)

    monkeypatch.setattr(fileutil.os, "replace", replace)
    monkeypatch.setattr(fileutil.time, "sleep", lambda seconds: None)
    return state, calls


def test_a_transient_windows_hold_is_retried(tmp_path, monkeypatch, flaky_replace):
    state, calls = flaky_replace
    monkeypatch.setattr(fileutil, "SHARING_HOLDS", True)
    source, target = tmp_path / "new.tmp", tmp_path / "state.json"
    source.write_text("new", encoding="utf-8")
    target.write_text("old", encoding="utf-8")
    state["failures"] = 2

    fileutil.replace_file(source, target)

    assert target.read_text(encoding="utf-8") == "new"
    assert not source.exists()
    assert len(calls) == 3


def test_a_persistent_hold_still_raises(tmp_path, monkeypatch, flaky_replace):
    state, calls = flaky_replace
    monkeypatch.setattr(fileutil, "SHARING_HOLDS", True)
    source, target = tmp_path / "new.tmp", tmp_path / "state.json"
    source.write_text("new", encoding="utf-8")
    state["failures"] = fileutil.REPLACE_ATTEMPTS

    with pytest.raises(PermissionError):
        fileutil.replace_file(source, target)
    assert len(calls) == fileutil.REPLACE_ATTEMPTS


def test_posix_raises_a_permission_error_at_once(tmp_path, monkeypatch, flaky_replace):
    state, calls = flaky_replace
    monkeypatch.setattr(fileutil, "SHARING_HOLDS", False)
    source, target = tmp_path / "new.tmp", tmp_path / "state.json"
    source.write_text("new", encoding="utf-8")
    state["failures"] = 1

    with pytest.raises(PermissionError):
        fileutil.replace_file(source, target)
    assert len(calls) == 1
