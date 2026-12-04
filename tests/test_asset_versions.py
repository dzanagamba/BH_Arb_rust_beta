"""UX1-12: asset URLs carry a content hash, so an upgrade never runs old JS.

The cache-buster used to be a hand-kept ``?v=9`` that missed fourteen
``app.js`` commits, ``i18n.js`` had none, and ``/css`` and ``/js`` were served
without ``Cache-Control``. The server now fills one token with a hash of the
shell assets, in the page and in the service worker, and asks the browser to
revalidate the static files.
"""

from __future__ import annotations

import re
from pathlib import Path

from fastapi.testclient import TestClient

from server import app as app_module
from server.app import ASSET_VERSION, app, asset_version

ROOT = Path(__file__).resolve().parents[1]
FRONTEND = ROOT / "frontend"


def test_the_page_names_every_shell_asset_with_the_hash():
    html = TestClient(app).get("/").text
    assert "__ASSET_V__" not in html
    urls = re.findall(r'(?:href|src)="(/(?:css|js)/[^"]+)"', html)
    assert sorted(urls) == sorted(
        f"{path}?v={ASSET_VERSION}"
        for path in ("/css/style.css", "/css/skins.css", "/js/i18n.js", "/js/app.js")
    )


def test_the_service_worker_caches_the_same_urls():
    response = TestClient(app).get("/sw.js")
    assert response.status_code == 200
    assert "__ASSET_V__" not in response.text
    assert f"bh-arb-shell-{ASSET_VERSION}" in response.text
    assert f"'/js/app.js?v={ASSET_VERSION}'" in response.text
    assert response.headers["cache-control"] == "no-cache"
    assert response.headers["service-worker-allowed"] == "/"
    assert response.headers["content-type"].startswith("application/javascript")


def test_one_changed_byte_changes_the_hash(tmp_path):
    for relative in app_module.ASSET_FILES:
        target = tmp_path / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes((FRONTEND / relative).read_bytes())
    before = asset_version(tmp_path)
    assert before == ASSET_VERSION
    app_js = tmp_path / "js" / "app.js"
    app_js.write_bytes(app_js.read_bytes() + b"\n")
    assert asset_version(tmp_path) != before
    assert re.fullmatch(r"[0-9a-f]{10}", before)


def test_static_files_are_revalidated():
    client = TestClient(app)
    for url in ("/js/app.js", "/js/i18n.js", "/css/style.css", "/css/skins.css"):
        response = client.get(url)
        assert response.status_code == 200, url
        assert response.headers["cache-control"] == "no-cache", url


def test_no_hand_kept_version_is_left():
    for name in ("index.html", "sw.js"):
        assert not re.search(r"\?v=\d", (FRONTEND / name).read_text(encoding="utf-8")), name
