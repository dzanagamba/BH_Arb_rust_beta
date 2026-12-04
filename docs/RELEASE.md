# Release checklist (N1-4)

A release is a tag push (`v*`). CI is manual-only, so start it on the tag
(`gh workflow run ci.yml --ref v<version>`); its `sbom` job produces the artifact that must be proven at release time: an
SBOM generated from the runtime environment that `requirements.lock` resolves
to. (A separate `Release` workflow repeated that job; REL1-12 removed it.)

## What runs where

| Workflow | Trigger | Proof |
|---|---|---|
| `CI` | manual (Actions → Run workflow, or `gh workflow run ci.yml`) | Ruff, MyPy, generated market doc, admissibility audit, parser contracts, full pytest on 3.11/3.12 with coverage, both ledger modes, the load budgets, pip-audit, Bandit, CycloneDX SBOM artifact. |
| `Browser checks` | manual (`gh workflow run browser.yml`) | The Chromium tests (`BH_ARB_TEST_BROWSER=1`): page fetch, HAR replay, accessibility (axe) and route-leak checks. Run it after a Playwright bump. |
| Dependabot | weekly | Grouped runtime and dev dependency PRs; start CI on the PR branch before merging. |

## Release checklist

1. Move the `[Unreleased]` entries of `CHANGELOG.md` under a new version heading
   and set `APP_VERSION` in `config/settings.py` to the same number
   (`tests/test_version.py` fails when they differ).
2. Start CI on the commit you will tag and confirm it is green.
3. Confirm `sbom` is green and the `sbom-cyclonedx` artifact is present.
4. Build and test the Rust post-scrape core — CI does not do it: `cargo fmt
   --check`, `cargo clippy --all-targets -- -D warnings`, `cargo test --locked
   --all-targets`, `cargo build --release --locked --bin bh-arb-rust`, then
   `.venv/bin/python scripts/differential_post_scrape.py` (19/19 scenarios,
   zero unexplained differences). The release is what the operator's built
   binary runs, so the core is release-gated even though CI is Python-only.
5. Check `docs/DEPLOYMENT.md` still matches the install steps and the systemd
   unit.
6. Tag and push; the `CI` run on the tag is the final gate.

## Local equivalents

```bash
# Quality and tests
python -m pytest -n auto
BH_ARB_TEST_RUNTIME_LEDGER=populated python -m pytest -n auto
BH_ARB_TEST_SLOW=1 python -m pytest tests/test_perf_budgets.py  # serial
python -m ruff check .
python -m mypy .
python scripts/generate_market_mapping_doc.py --check
python scripts/audit_admissibility.py --check
python scripts/refresh_fixtures.py --check

# Rust post-scrape core (CI does not run these; see docs/RUST_PORT.md)
cargo fmt --check
cargo clippy --all-targets -- -D warnings
cargo test --locked --all-targets
cargo build --release --locked --bin bh-arb-rust
.venv/bin/python scripts/differential_post_scrape.py

# Security
python -m pip_audit -r requirements.lock --progress-spinner off
python -m pip_audit -r requirements-dev.lock --progress-spinner off
python -m bandit -r engine server scrapers config models main.py scripts -ll -q

# SBOM (the resolved runtime lock a checkout installs, not the manifest)
python -m venv .sbom-venv
.sbom-venv/bin/pip install -r requirements.lock
.sbom-venv/bin/pip freeze --all > sbom-requirements.txt
cyclonedx-py requirements sbom-requirements.txt \
  --of JSON --output-reproducible -o sbom.cdx.json
python - <<'PY'
import json
p = json.load(open("sbom.cdx.json", encoding="utf-8"))
assert p["bomFormat"] == "CycloneDX" and len(p["components"]) >= 27
print(len(p["components"]), "components")
PY
```

## Dependency updates

`.github/dependabot.yml` groups updates into:

- **runtime-dependencies** — FastAPI, Uvicorn, Playwright, Pydantic, RapidFuzz,
  HTTPX, python-dotenv and tzdata;
- **dev-dependencies** — pytest/coverage, Ruff, MyPy, Hypothesis, pip-audit,
  Bandit and CycloneDX;
- **github-actions** — all action bumps in one PR; Dependabot rewrites the
  commit-SHA pin and its `# vX.Y.Z` comment together.

The other dev pins (`respx`, `syrupy`, `httpx2`, `rjsmin`) are in no group,
so each gets its own PR.

CI does not start on a Dependabot PR: start it on the PR branch
(`gh workflow run ci.yml --ref <branch>`) before merging. When an update
changes the Playwright pin, also run `browser.yml` and re-run
`playwright install chromium` locally before the next link check (scans do
not use Chromium).

The FastAPI 0.162, MyPy 2.x, Ruff 0.17 and dev-only `httpx2` TestClient moves
were applied on 2026-11-11 (M4-5).
[`docs/DEPENDENCY_UPGRADES.md`](DEPENDENCY_UPGRADES.md) keeps their plan, the
measured dry run and each upgrade's acceptance and rollback as the record.

## Notes and limits

- The SBOM is an inventory of the runtime environment `requirements.lock`
  resolves to; it is not a vulnerability report. `pip-audit` remains the
  vulnerability gate.
