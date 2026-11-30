# F-005 proposal: CI jobs and configuration outside the developer's paths

Status: **proposal** (Architecture / Interfaces). The F-005 developer may not edit
`.github/workflows/`, root config files or the lock files, so this records what those
files need for the Beta checks in the F-005 spec. The product code, contract artifacts
and tests are already on the branch; the items below are what `tests/test_ci_workflow.py`
and the spec still expect.

Values marked `<TO PIN>` must be filled with a verified release, SHA-256 or commit SHA.
They are left blank on purpose: a guessed hash is worse than none.

## 1. Coverage config (FR-19): new file `.coveragerc`

```ini
[run]
branch = True
source =
    .
include =
    main.py
    server.py
    name_utils.py
    scripts/*.py
omit =
    tests/*
parallel = True
relative_files = True

[report]
fail_under = 65
show_missing = True
```

`fail_under` lives here so local runs and the `coverage` job share one gate; unit-tests
and integration-tests must not run `coverage report` with it (Q-009).

## 2. Lock file (FR-28): `requirements-dev.lock`

`requirements-dev.txt` now lists `hypothesis>=6.170`, but `requirements-dev.lock` has no
`hypothesis` (or its dependency `sortedcontainers`/`attrs`) entry. CI installs the lock
with `--require-hashes`, so the property and fuzz tests would fail to import in CI.
Regenerate with `scripts/lock_requirements.py`.

## 3. factory-ci.yml

### Header (FR-27)

```yaml
# Factory CI for mesbot at beta (ADR 0008). Change-controlled.
# Beta required checks (ADR 0030): build, smoke-test, unit-tests, contract-tests,
# integration-tests, coverage, secret-scan, static-analysis, dependency-audit, workflow-audit.
# The weekly fuzz job is scheduled (Monday cron and workflow_dispatch) and is not required.
```

Keep the existing header lines about pinning, credentials and hash-locked installs.

### Triggers

Add `workflow_dispatch:` under `on:` next to the existing `schedule`.

### Shared MySQL service (contract-tests and integration-tests)

```yaml
    services:
      mysql:
        image: mysql:8.<TO PIN>@sha256:<TO PIN>
        env:
          MYSQL_ROOT_PASSWORD: throwaway-ci-only   # SEC-01: not a real credential
          MYSQL_DATABASE: mesbot_test
        ports: ["3306:3306"]
        options: >-
          --health-cmd="mysqladmin ping -h 127.0.0.1 -pthrowaway-ci-only"
          --health-interval=5s --health-timeout=5s --health-retries=30
    env:
      MESBOT_TEST_MYSQL_HOST: 127.0.0.1
      MESBOT_TEST_MYSQL_PORT: "3306"
      MESBOT_TEST_MYSQL_USER: root
      MESBOT_TEST_MYSQL_PASSWORD: throwaway-ci-only
      MESBOT_TEST_MYSQL_DATABASE: mesbot_test
```

The health check keeps the job from starting before MySQL is ready (spec section 6).
No `secrets.` reference and no `LOG_LEVEL=DEBUG` in any job (SEC-01, SEC-08).

### unit-tests (changed)

Run with branch coverage, write the raw data and upload it, with no gate:

```yaml
      - run: '"$RUNNER_TEMP/venv/bin/python" -m pytest -m "not integration" --junitxml=test-results/junit.xml --cov --cov-branch --cov-config=.coveragerc --cov-report='
        env:
          COVERAGE_FILE: .coverage.unit
      - uses: actions/upload-artifact@<TO PIN 40-char SHA> # v4.x
        with:
          name: coverage-unit
          path: .coverage.unit
          include-hidden-files: true
```

### contract-tests (new)

MySQL service as above, then
`python -m pytest tests/test_contract_portal.py tests/test_contract_mysql.py tests/test_contract_discord.py -p no:cacheprovider`
(`pytest ... contract`). No coverage is collected (FR-19).

### integration-tests (new)

MySQL service as above, then
`python -m pytest -m integration --cov --cov-branch --cov-config=.coveragerc --cov-report=`
with `COVERAGE_FILE: .coverage.integration`, and upload `coverage-integration` like unit-tests.

### coverage (new)

```yaml
  coverage:
    needs: [unit-tests, integration-tests]
    runs-on: ubuntu-24.04
    steps:
      - uses: actions/checkout@11d5960a326750d5838078e36cf38b85af677262 # v4.4.0
        with:
          persist-credentials: false
      - uses: actions/download-artifact@<TO PIN 40-char SHA> # v4.x
        with:
          pattern: coverage-*
          merge-multiple: true
      - run: |
          python3 -m venv "$RUNNER_TEMP/venv"
          "$RUNNER_TEMP/venv/bin/pip" install --require-hashes -r requirements-dev.lock
      - run: |
          "$RUNNER_TEMP/venv/bin/python" -m coverage combine --rcfile=.coveragerc .coverage.unit .coverage.integration
          "$RUNNER_TEMP/venv/bin/python" -m coverage xml --rcfile=.coveragerc -o test-results/coverage.xml
          "$RUNNER_TEMP/venv/bin/python" -m coverage report --rcfile=.coveragerc --fail-under=65
```

### secret-scan (new, needs the gitleaks S4.1 approval first)

Checkout with `fetch-depth: 0`, download gitleaks `<TO PIN vX.Y.Z>`, check it with
`sha256sum --check --strict` against `<TO PIN sha256>`, then
`gitleaks git --redact --exit-code 1 .` on push and schedule, and
`--log-opts="${BASE_SHA}..${HEAD_SHA}"` on pull_request (pass the SHAs through `env:`, not
inline `${{ }}`, to keep zizmor clean). An allowlist file is a Security decision (FR-21).

### static-analysis (new, Semgrep per ADR 0024)

Install `semgrep==<TO PIN> --hash=sha256:<TO PIN>` with `--require-hashes`, then
`semgrep scan --metrics=off --disable-version-check --config <checked-in rules dir> --error --severity ERROR --include '*.py' .`
plus a second report-only run at `--severity WARNING`. The checked-in rules need the
vendored Python, Flask and secrets rulesets and this SQL rule (SEC-03):

```yaml
rules:
  - id: mesbot-sql-built-by-string-formatting
    severity: ERROR
    languages: [python]
    message: SQL built by string formatting or concatenation; pass values as query parameters.
    patterns:
      - pattern-either:
          - pattern: $CUR.execute(f"...", ...)
          - pattern: $CUR.execute("..." % $X, ...)
          - pattern: $CUR.execute("...".format(...), ...)
          - pattern: $CUR.execute("..." + $X, ...)
          - pattern: |
              $Q = f"..."
              ...
              $CUR.execute($Q, ...)
```

A search of `main.py`, `server.py` and `name_utils.py` found no `execute(f"...")` call.
`build_event_attendee_query` uses an f-string, but it joins only constant SQL fragments and
`%s` placeholders, never values. Semgrep has not been run here, so confirm on the job's first run.

### fuzz (new, scheduled, not required)

```yaml
  fuzz:
    if: github.event_name == 'schedule' || github.event_name == 'workflow_dispatch'
    runs-on: ubuntu-24.04
    timeout-minutes: 60
    permissions:
      contents: read
    env:
      MESBOT_FUZZ: "1"
      MESBOT_FUZZ_SECONDS: "720"     # 3 targets x 12 min = 36 min, inside 60 (A-001)
      MESBOT_FUZZ_ARTIFACT_DIR: fuzz-artifacts
    steps:
      - uses: actions/checkout@11d5960a326750d5838078e36cf38b85af677262 # v4.4.0
        with:
          persist-credentials: false
      - run: |
          python3 -m venv "$RUNNER_TEMP/venv"
          "$RUNNER_TEMP/venv/bin/pip" install --require-hashes -r requirements-dev.lock
      - run: '"$RUNNER_TEMP/venv/bin/python" -m pytest tests/test_fuzz_targets.py -p no:cacheprovider'
      - if: failure()
        uses: actions/upload-artifact@<TO PIN 40-char SHA> # v4.x
        with:
          name: fuzz-crash-inputs
          path: fuzz-artifacts/
```

The fuzzer is Hypothesis, already used by the property tests; if the orchestrator treats
its use for fuzzing as a new tool, it needs the S4.1 review and owner approval (A-001).
