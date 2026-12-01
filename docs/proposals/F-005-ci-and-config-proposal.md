# F-005 proposal: CI jobs and configuration outside the developer's paths

Status: **proposal** (Architecture / Interfaces), updated for spec version 3 (Q-011, Q-012).
The F-005 developer may not edit `.github/workflows/`, root config files or the lock files.
This file records what those files still need for the Beta checks. Under spec v3:

- `.github/workflows/factory-ci.yml` is **not** edited by F-005 (FR-27). The required-check
  list lives in the spec and in branch protection, not in a workflow header.
- Each new job (contract-tests, integration-tests, coverage, secret-scan, static-analysis,
  fuzz) is requested by the test engineer through `ci_jobs` from its F-026 template. After the
  owner approves it, the engine renders it as `.github/workflows/factory-<job>.yml`.
- The `coverage` job runs the unit, property and integration tests itself in one run and
  holds the only 65% gate (Q-012). No job uploads or combines coverage artifacts.

The earlier version of this file proposed factory-ci edits and a coverage-artifact merge
(Q-009). Spec v3 replaces both, so they are removed here.

## 1. Dependencies: nothing new to lock (FR-28)

An earlier version of this file said `requirements-dev.lock` was missing Hypothesis. That no
longer applies. The test engineer removed `hypothesis` from `requirements-dev.txt` and deleted
`tests/test_fuzz_targets.py`. The fuzzer (`tests/fuzz_harness.py`) and the property tests
use only the standard library and packages that are already locked. So no CI job needs a new
lock entry.

## 2. Coverage config (FR-19): `.coveragerc`

The `.coveragerc` at the repo root (written by the test engineer) already turns on branch
mode over `main.py`, `server.py`, `name_utils.py` and `scripts/` and leaves out `tests/`.
The 65% gate is passed on the `coverage` job's command line
(`coverage report --fail-under=65`) or set as `[report] fail_under = 65`. Either works,
because no other job runs `coverage report` against `.coveragerc` with a gate.

## 3. Rendered jobs: what each one needs from mesbot

Every job uses `ubuntu-24.04`, `actions/checkout` with `persist-credentials: false`,
`permissions: contents: read`, and hash-locked installs. No `secrets.` reference appears and
`LOG_LEVEL=DEBUG` is never set (SEC-01, SEC-05, SEC-08).

### MySQL service (contract-tests, integration-tests, coverage)

A MySQL 8 service container with a throwaway root password, plus a health check so the job
waits for readiness (spec section 6). The tests read the connection from
`MESBOT_TEST_MYSQL_HOST`, `MESBOT_TEST_MYSQL_PORT`, `MESBOT_TEST_MYSQL_USER`,
`MESBOT_TEST_MYSQL_PASSWORD` and `MESBOT_TEST_MYSQL_DATABASE`. The image tag and digest are a
design choice for the orchestrator (spec section 5).

### contract-tests (FR-06)

`python -m pytest tests/test_contract_portal.py tests/test_contract_mysql.py tests/test_contract_mysql_inventory.py tests/test_contract_discord.py -p no:cacheprovider`.
No coverage is collected (FR-19).

### integration-tests (FR-14)

`python -m pytest -m integration -p no:cacheprovider`.

### coverage (FR-20)

`python -m pytest --ignore=tests/test_contract_portal.py --ignore=tests/test_contract_mysql.py --ignore=tests/test_contract_mysql_inventory.py --ignore=tests/test_contract_discord.py --cov --cov-branch --cov-config=.coveragerc --cov-report=xml:test-results/coverage.xml`
(pytest.ini registers no `contract` marker, so the contract files are left out by path,
FR-19), followed by `python -m coverage report --rcfile=.coveragerc --fail-under=65`. It runs the
unit, property and integration-marked tests together against its own MySQL container.

### secret-scan (FR-21, needs the gitleaks S4.1 approval first)

Full history (`fetch-depth: 0`). Download a pinned gitleaks release, check it with
`sha256sum --check --strict`, then run `gitleaks git --redact --exit-code 1 .` on push and
schedule, and with `--log-opts="${BASE_SHA}..${HEAD_SHA}"` on pull_request. Pass the SHAs
through `env:`, not inline `${{ }}`, so zizmor stays clean. Any allowlist file is a Security
decision.

### static-analysis (FR-22, Semgrep per ADR 0024)

Install a hash-pinned Semgrep, then
`semgrep scan --metrics=off --disable-version-check --config <checked-in rules> --error --severity ERROR --include '*.py' .`
plus a report-only run at `--severity WARNING`. The SQL rule (SEC-03) is checked in at
`tests/semgrep/sql-string-building.yml`. `scripts/sql_inventory.py` also refuses any
`execute` call whose SQL isn't a string literal. `build_event_attendee_query` builds its
SQL with an f-string, but only from constant fragments and `%s` placeholders, never values.
Confirm this on the job's first run.

### fuzz (FR-16 to FR-18, scheduled, not required)

Triggers: `schedule` (`0 6 * * 1`) and `workflow_dispatch` only. `timeout-minutes: 60`.
Run `python tests/fuzz_harness.py --target all --seconds 720 --artifact-dir fuzz-artifacts`
(3 targets x 12 min = 36 min, at least 10 min each). The harness exits 1 when any target
finds a crashing input and writes that input to `fuzz-artifacts/`. On failure, upload
`fuzz-artifacts/`. Only that job gets the permission the upload needs. The fuzzer is a seeded
mutation fuzzer built on the standard library, so it adds no tool that needs an S4.1 review
(A-001).
