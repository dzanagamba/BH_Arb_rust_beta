"""P1-3: the deployment assets stay complete and non-root.

These checks are the fast, offline guard that the files still describe the
deployment the roadmap promises: a local checkout or the systemd unit.
"""

from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent
SYSTEMD = (REPO_ROOT / "deploy" / "bh-arb.service").read_text(encoding="utf-8")
README = (REPO_ROOT / "README_FULL.md").read_text(encoding="utf-8")
DEPLOYMENT = (REPO_ROOT / "docs" / "DEPLOYMENT.md").read_text(encoding="utf-8")
START_SH = REPO_ROOT / "start.sh"
INDEX_HTML = (REPO_ROOT / "frontend" / "index.html").read_text(encoding="utf-8")
I18N = (REPO_ROOT / "frontend" / "js" / "i18n.js").read_text(encoding="utf-8")
JS = (REPO_ROOT / "frontend" / "js" / "app.js").read_text(encoding="utf-8")
GUIDE = REPO_ROOT / "docs" / "OPERATOR_GUIDE.md"


def test_systemd_unit_is_non_root_and_scoped_to_state_directories():
    assert "[Service]" in SYSTEMD
    assert "User=bh-arb" in SYSTEMD
    assert "Group=bh-arb" in SYSTEMD
    assert "ExecStart=/opt/bh-arb/.venv/bin/python /opt/bh-arb/main.py" in SYSTEMD
    assert "EnvironmentFile=-/etc/bh-arb.env" in SYSTEMD
    assert "Restart=on-failure" in SYSTEMD
    assert "ProtectSystem=strict" in SYSTEMD
    assert "ProtectHome=true" in SYSTEMD
    assert "ReadWritePaths=/opt/bh-arb/cache" in SYSTEMD
    assert "ReadWritePaths=/opt/bh-arb/config/generated" in SYSTEMD


def test_readme_has_copy_paste_deployment_steps():
    assert "## Deployment" in README
    assert "./start.sh" in README
    assert "docs/DEPLOYMENT.md" in README
    assert "curl -fsS http://127.0.0.1:8000/api/health" in README


def test_deployment_doc_covers_backup_and_restore_of_trust_inputs():
    for path in (
        "cache/",
        "config/generated/mapping_evidence.json",
        "config/team_alias_allowlist.json",
        "config/bookmaker_deeplinks.json",
    ):
        assert path in DEPLOYMENT, path
    assert "Backup" in DEPLOYMENT
    assert "Restore" in DEPLOYMENT
    assert "non-root" in DEPLOYMENT


def test_ci_generates_the_sbom_from_the_runtime_requirements():
    workflow = (REPO_ROOT / ".github" / "workflows" / "ci.yml").read_text(
        encoding="utf-8"
    )
    assert "pip install --disable-pip-version-check -q -r requirements.lock" in workflow
    assert "pip freeze --all" in workflow
    assert "cyclonedx-py requirements sbom-requirements.txt" in workflow
    assert "sbom.cdx.json" in workflow
    assert "upload-artifact" in workflow
    assert "sbom-cyclonedx" in workflow
    # A regression to the 8-component manifest-only SBOM must fail the check.
    assert "starlette" in workflow
    assert "pydantic-core" in workflow
    assert ">= 27" in workflow


def test_dependabot_groups_runtime_dev_and_github_actions():
    config = (REPO_ROOT / ".github" / "dependabot.yml").read_text(encoding="utf-8")
    assert 'package-ecosystem: "pip"' in config
    assert 'package-ecosystem: "github-actions"' in config
    assert "runtime-dependencies:" in config
    assert "dev-dependencies:" in config
    assert '"fastapi"' in config
    assert '"pytest*"' in config
    assert '"hypothesis"' in config
    assert "groups:" in config


def test_release_workflow_generates_the_sbom():
    """REL1-12: CI's `sbom` job is the release proof; CI is run by hand on the tagged commit."""
    workflow = (REPO_ROOT / ".github" / "workflows" / "ci.yml").read_text(
        encoding="utf-8"
    )
    on_block = workflow.split("\non:\n", 1)[1].split("\n\n", 1)[0]
    assert "  workflow_dispatch:" in on_block
    assert "\n  sbom:\n" in workflow
    assert "pip freeze --all" in workflow
    assert "cyclonedx-py requirements sbom-requirements.txt" in workflow


def test_release_doc_has_the_checklist_and_local_equivalents():
    release = (REPO_ROOT / "docs" / "RELEASE.md").read_text(encoding="utf-8")
    assert "Release checklist" in release
    assert "cyclonedx-py requirements sbom-requirements.txt" in release
    assert "pip freeze --all" in release
    assert "Dependabot" in release


# --- REL1-1: the Linux/macOS launcher ---

def test_the_unix_launcher_exists_and_is_executable():
    assert START_SH.exists(), "start.sh is missing"
    assert START_SH.read_text(encoding="utf-8").splitlines()[0] == "#!/usr/bin/env bash"
    assert os.access(START_SH, os.X_OK), "start.sh is not executable"


def test_the_unix_launcher_is_valid_bash():
    bash = shutil.which("bash")
    if bash is None:
        pytest.skip("bash is not on this machine")
    result = subprocess.run(
        [bash, "-n", str(START_SH)], capture_output=True, text=True, check=False
    )
    assert result.returncode == 0, result.stderr


def test_the_unix_launcher_only_starts_and_opens():
    """It may print the one-time setup command; it must never run it."""
    text = START_SH.read_text(encoding="utf-8")
    for required in ("set -euo pipefail", "/api/health", ".venv/bin/python", "main.py"):
        assert required in text, required
    for forbidden in ("sudo", "rm -", "curl -X", "nohup"):
        assert forbidden not in text, forbidden


def test_the_dashboard_names_both_launchers():
    assert "./start.sh" in INDEX_HTML
    assert "./start.sh" in I18N


# --- REL1-5: the operator guide and the upgrade steps ---

GUIDE_HEADINGS = (
    "## Start and stop",
    "## Scan",
    "## Read a surebet",
    "## Before you place",
    "## Place by hand",
    "## Log and settle",
    "## When something looks wrong",
    "## What the program never does",
)


def test_the_operator_guide_covers_a_whole_session():
    text = GUIDE.read_text(encoding="utf-8")

    positions = [text.index(heading) for heading in GUIDE_HEADINGS]

    assert positions == sorted(positions), [h for h in GUIDE_HEADINGS]


def test_the_operator_guide_names_only_real_buttons():
    text = GUIDE.read_text(encoding="utf-8")

    for label in ("Scan now", "Re-check odds", "Check links", "Mark placed", "Log bet"):
        assert label in text, f"the guide never mentions {label}"
        assert label in JS or label in INDEX_HTML, f"{label} is not in the frontend"


def test_the_operator_guide_states_what_it_never_does():
    text = GUIDE.read_text(encoding="utf-8")

    assert "never logs in" in text
    assert "never places a bet" in text


def test_the_deployment_doc_has_upgrade_steps():
    upgrading = DEPLOYMENT.index("## Upgrading")

    assert upgrading < DEPLOYMENT.index("## Backup and restore")
    section = DEPLOYMENT[upgrading:DEPLOYMENT.index("## Backup and restore")]
    for needle in ("git pull", "requirements.lock", "CHANGELOG.md"):
        assert needle in section, needle
