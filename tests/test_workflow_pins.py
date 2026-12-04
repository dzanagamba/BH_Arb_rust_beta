"""GitHub Actions are pinned (M4-3).

A moving `@v4` tag can be repointed at new code. This project pins every action
to a commit SHA with the version in a comment (which Dependabot reads and
updates). These checks are offline: they prove the pins are present and
well-formed, not that a SHA is still the newest release.
"""

from __future__ import annotations

import re
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
WORKFLOWS = sorted((REPO_ROOT / ".github" / "workflows").glob("*.yml"))
DEPENDABOT = (REPO_ROOT / ".github" / "dependabot.yml").read_text(encoding="utf-8")

# owner/repository@<40 hex>  # vX.Y.Z or vX
_USES = re.compile(
    r"^\s*-?\s*uses:\s*(?P<repo>[\w.-]+/[\w.-]+)@(?P<sha>[0-9a-f]{40})"
    r"\s+#\s*(?P<version>v?\d[^\s]*)\s*$"
)


def test_every_action_is_pinned_to_a_commit_sha_with_a_version_comment():
    offenders: list[str] = []
    checked = 0
    for workflow in WORKFLOWS:
        for number, line in enumerate(
            workflow.read_text(encoding="utf-8").splitlines(), start=1
        ):
            if "uses:" not in line:
                continue
            checked += 1
            if not _USES.match(line):
                offenders.append(f"{workflow.name}:{number}: {line.strip()}")
    assert checked > 0, "no action uses found; the check is untested"
    assert offenders == [], (
        "workflow actions must be pinned to a commit SHA with a version "
        f"comment so Dependabot can update them: {offenders}"
    )


def test_dependabot_covers_the_action_pins():
    assert 'package-ecosystem: "github-actions"' in DEPENDABOT
    # Dependabot updates a SHA pin only when the version comment names it.
    assert "version comment" in DEPENDABOT or "SHA" in DEPENDABOT
