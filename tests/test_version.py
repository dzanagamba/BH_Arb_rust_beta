"""REL1-2: one version constant, reported by the app and shown in Settings.

The version used to be a literal inside the ``FastAPI(`` call, so nothing could
show the operator which build is running. It now lives in
``config/settings.APP_VERSION``, is served by ``/api/config`` and is painted
into the Settings drawer by ``loadConfig``.
"""

from __future__ import annotations

import re
from pathlib import Path

from fastapi.testclient import TestClient

from config.settings import APP_VERSION
from server.app import app
from tests.js_helpers import js_function as _js_function

ROOT = Path(__file__).resolve().parents[1]
INDEX = (ROOT / "frontend/index.html").read_text(encoding="utf-8")
JS = (ROOT / "frontend/js/app.js").read_text(encoding="utf-8")
APP = (ROOT / "server" / "app.py").read_text(encoding="utf-8")
CHANGELOG = ROOT / "CHANGELOG.md"
RELEASE = (ROOT / "docs" / "RELEASE.md").read_text(encoding="utf-8")


def test_the_version_is_semver():
    assert re.fullmatch(r"\d+\.\d+\.\d+", APP_VERSION)


def test_the_app_reports_the_constant():
    assert app.version == APP_VERSION


def test_the_config_route_serves_the_version():
    client = TestClient(app)

    body = client.get("/api/config").json()

    assert body["version"] == APP_VERSION


def test_the_dashboard_shows_it():
    assert 'id="app-version"' in INDEX
    assert "'app-version'" in _js_function(JS, "loadConfig")


def test_the_version_is_written_once():
    assert 'version="1.0.0"' not in APP


def test_the_changelog_names_the_running_version():
    text = CHANGELOG.read_text(encoding="utf-8")

    versions = re.findall(r"^## \[(\d+\.\d+\.\d+)\]", text, re.M)

    assert versions, "CHANGELOG.md has no version heading"
    assert versions[0] == APP_VERSION


def test_the_changelog_keeps_an_unreleased_section():
    text = CHANGELOG.read_text(encoding="utf-8")

    assert "## [Unreleased]" in text
    assert text.index("## [Unreleased]") < text.index(f"## [{APP_VERSION}]")


def test_the_release_checklist_mentions_the_changelog():
    assert "CHANGELOG.md" in RELEASE
    assert "APP_VERSION" in RELEASE
