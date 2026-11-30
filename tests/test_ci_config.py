"""Checks on the coverage config and the rendered CI workflows (FR-17, FR-19 to FR-22, FR-27,
FR-28; AC-14, AC-16, AC-17, AC-25, AC-26).

``.coveragerc`` is checked in the repo. The six new workflows are rendered by the engine from the
test engineer's ``ci_jobs`` request (Q-011), so a PC that has no rendered file yet skips the checks
that read them (with that reason); once any of them is present all six must be, and every check
applies. The workflow files are read as text, so no YAML library is needed.
"""
import configparser
import re
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
WORKFLOWS = ROOT / ".github" / "workflows"

REQUIRED_CHECKS = ["build", "smoke-test", "unit-tests", "contract-tests", "integration-tests", "coverage",
                   "secret-scan", "static-analysis", "dependency-audit", "workflow-audit"]
NEW_JOBS = ["contract-tests", "integration-tests", "coverage", "secret-scan", "static-analysis", "fuzz"]
FUZZ_FILE = WORKFLOWS / "factory-fuzz.yml"


def rendered(job):
    return WORKFLOWS / f"factory-{job}.yml"


def need_rendered_workflows():
    present = [j for j in NEW_JOBS if rendered(j).exists()]
    if not present:
        pytest.skip("workflows not rendered yet: the engine renders .github/workflows/factory-<job>.yml "
                    "from the ci_jobs request after the owner approves it")
    return present


def triggers(text):
    """The event names under the top-level ``on:`` key."""
    names = []
    lines = text.splitlines()
    for i, line in enumerate(lines):
        m = re.match(r"""^(?:on|"on"|'on'):\s*(.*)$""", line)
        if not m:
            continue
        inline = m.group(1).split("#")[0].strip()
        if inline:
            return re.findall(r"[A-Za-z_]+", inline)
        for nxt in lines[i + 1:]:
            if nxt.strip() == "" or nxt.lstrip().startswith("#"):
                continue
            if not nxt.startswith(" "):
                break
            k = re.match(r"^  ([A-Za-z_]+):", nxt)
            if k:
                names.append(k.group(1))
        return names
    return names


def job_names(text):
    """Job ids and ``name:`` values of the jobs in a workflow."""
    names = set()
    in_jobs = False
    for line in text.splitlines():
        if re.match(r"^jobs:\s*$", line):
            in_jobs = True
            continue
        if in_jobs and re.match(r"^\S", line):
            in_jobs = False
        if in_jobs:
            m = re.match(r"^  ([A-Za-z0-9_-]+):\s*(#.*)?$", line)
            if m:
                names.add(m.group(1))
            m = re.match(r"^    name:\s*['\"]?([^'\"#]+?)['\"]?\s*(#.*)?$", line)
            if m:
                names.add(m.group(1).strip())
    return names


# ------------------------------------------------------------------------------ .coveragerc

def _coveragerc():
    path = ROOT / ".coveragerc"
    assert path.exists(), ".coveragerc is missing at the repo root (FR-19)"
    cp = configparser.RawConfigParser()
    cp.read(path, encoding="utf-8")
    return cp


def _values(cp, section, option):
    return cp.get(section, option, fallback="") if cp.has_section(section) else ""


def test_coveragerc_turns_on_branch_coverage():
    assert _coveragerc().getboolean("run", "branch", fallback=False) is True


def test_coveragerc_measures_the_application_code_and_excludes_tests():
    cp = _coveragerc()
    measured = _values(cp, "run", "source") + "\n" + _values(cp, "run", "include")
    for target in ("main.py", "server.py", "name_utils.py", "scripts"):
        assert target in measured, f"{target} is not measured by .coveragerc"
    omitted = _values(cp, "run", "omit")
    assert "tests" in omitted or "tests" not in measured
    assert "tests" in omitted, "tests/ must be excluded explicitly"


def test_coveragerc_gate_is_65_percent_when_it_sets_one():
    cp = _coveragerc()
    fail_under = _values(cp, "report", "fail_under").strip()
    if fail_under:
        assert float(fail_under) >= 65


# ----------------------------------------------------------------------------------- fuzz workflow

def test_fuzz_workflow_triggers_are_exactly_schedule_and_workflow_dispatch():
    if not FUZZ_FILE.exists():
        need_rendered_workflows()
        pytest.fail("factory-fuzz.yml is missing although other new workflows are rendered")
    text = FUZZ_FILE.read_text(encoding="utf-8")
    assert set(triggers(text)) == {"schedule", "workflow_dispatch"}
    assert re.search(r"""cron:\s*['"]?0 6 \* \* 1['"]?\s*(#.*)?$""", text, re.M)
    assert "pull_request" not in text and not re.search(r"^\s+push:", text, re.M)


def test_fuzz_workflow_runs_each_target_for_at_least_ten_minutes_within_an_hour():
    if not FUZZ_FILE.exists():
        need_rendered_workflows()
        pytest.fail("factory-fuzz.yml is missing although other new workflows are rendered")
    text = FUZZ_FILE.read_text(encoding="utf-8")
    assert "fuzz_harness.py" in text
    targets = ("oauth_params", "portal_json", "command_text")
    runs_all = bool(re.search(r"--target[= \"',\n-]+all\b", text))
    assert runs_all or all(t in text for t in targets), "all three targets must be fuzzed"
    seconds = [int(s) for s in re.findall(r"--seconds[= \"',\n-]+(\d+)", text)]
    assert seconds and min(seconds) >= 600, f"each target needs >= 600 s of fuzzing, got {seconds}"
    timeouts = [int(t) for t in re.findall(r"timeout-minutes:\s*(\d+)", text)]
    assert timeouts and max(timeouts) <= 60
    assert len(targets) * min(seconds) <= max(timeouts) * 60, "three targets must fit in the job timeout"


def test_fuzz_workflow_receives_no_secrets_and_uploads_the_crashing_input():
    if not FUZZ_FILE.exists():
        need_rendered_workflows()
        pytest.fail("factory-fuzz.yml is missing although other new workflows are rendered")
    text = FUZZ_FILE.read_text(encoding="utf-8")
    assert "secrets." not in text
    assert "upload-artifact" in text and "fuzz-artifacts" in text
    assert re.search(r"if:\s*(failure\(\)|always\(\)|\$\{\{\s*(failure|always)\(\)\s*\}\})", text)


def test_fuzz_job_is_not_a_required_check():
    assert not any("fuzz" in name for name in REQUIRED_CHECKS)
    assert len(REQUIRED_CHECKS) == 10


# ------------------------------------------------------------------------------ coverage workflow

def test_coverage_workflow_runs_all_three_suites_with_mysql_and_the_65_percent_gate():
    cov = rendered("coverage")
    if not cov.exists():
        need_rendered_workflows()
        pytest.fail("factory-coverage.yml is missing although other new workflows are rendered")
    text = cov.read_text(encoding="utf-8")
    assert set(triggers(text)) >= {"pull_request"}
    assert re.search(r"image:\s*mysql:8", text), "needs a MySQL 8 service container"
    assert ".coveragerc" in text
    assert "--cov-branch" in text or "branch" in text
    assert re.search(r"65", text)
    assert "pytest" in text
    assert len(re.findall(r"-m(?:\s|=)+[\"']?integration", text)) == 0, "must not run only the integration marker"


@pytest.mark.parametrize("job", ["contract-tests", "integration-tests"])
def test_mysql_jobs_start_a_mysql_8_service_container(job):
    path = rendered(job)
    if not path.exists():
        need_rendered_workflows()
        pytest.fail(f"factory-{job}.yml is missing although other new workflows are rendered")
    text = path.read_text(encoding="utf-8")
    assert re.search(r"image:\s*mysql:8", text)
    assert "pull_request" in triggers(text)


# ---------------------------------------------------------------------------- AC-25 layout and AC-26

def test_every_new_job_has_its_own_rendered_workflow_and_required_checks_run_on_pull_request():
    need_rendered_workflows()
    missing = [j for j in NEW_JOBS if not rendered(j).exists()]
    assert missing == [], f"missing rendered workflows: {missing}"
    on_pr = set()
    for path in WORKFLOWS.glob("factory-*.yml"):
        text = path.read_text(encoding="utf-8")
        if "pull_request" in triggers(text):
            on_pr |= job_names(text)
    absent = [c for c in REQUIRED_CHECKS if c not in on_pr]
    assert absent == [], f"required checks with no job that runs on pull_request: {absent}"


def test_factory_ci_is_unchanged_from_main():
    need_rendered_workflows()
    for ref in ("origin/main", "main"):
        probe = subprocess.run(["git", "rev-parse", "--verify", "--quiet", ref], cwd=ROOT, capture_output=True)
        if probe.returncode == 0:
            diff = subprocess.run(["git", "diff", "--quiet", ref, "--", ".github/workflows/factory-ci.yml"],
                                  cwd=ROOT, capture_output=True)
            assert diff.returncode == 0, "factory-ci.yml differs from main"
            return
    pytest.skip("no main branch ref available to compare factory-ci.yml with")


def all_workflow_texts():
    return {p.name: p.read_text(encoding="utf-8") for p in sorted(WORKFLOWS.glob("*.yml"))}


def test_every_action_is_pinned_to_a_full_commit_sha():
    unpinned = []
    for name, text in all_workflow_texts().items():
        for line in text.splitlines():
            m = re.match(r"^\s*-?\s*uses:\s*(\S+)", line)
            if m and not m.group(1).startswith("./") and not re.search(r"@[0-9a-f]{40}$", m.group(1)):
                unpinned.append(f"{name}: {m.group(1)}")
    assert unpinned == []


def test_every_pip_install_uses_require_hashes():
    bad = []
    for name, text in all_workflow_texts().items():
        for line in text.splitlines():
            if re.search(r"\bpip3?\s+install\b", line) and "--require-hashes" not in line:
                bad.append(f"{name}: {line.strip()}")
    assert bad == []


def test_every_downloaded_binary_is_checked_against_a_sha256_before_it_runs():
    bad = []
    for name, text in all_workflow_texts().items():
        if re.search(r"\b(curl|wget)\b", text) and not re.search(r"sha256sum\s+(--check|-c)", text):
            bad.append(name)
    assert bad == []


def test_workflows_checkout_without_persisted_credentials_and_read_only_by_default():
    bad = []
    for name, text in all_workflow_texts().items():
        lines = text.splitlines()
        for i, line in enumerate(lines):
            if re.match(r"^\s*-?\s*uses:\s*actions/checkout@", line):
                if "persist-credentials: false" not in "\n".join(lines[i + 1:i + 4]):
                    bad.append(f"{name}:{i + 1}: checkout keeps credentials")
        if not re.search(r"^permissions:\s*\n\s+contents:\s*read", text, re.M):
            bad.append(f"{name}: no top-level 'permissions: contents: read'")
    assert bad == []


def test_no_workflow_enables_debug_logging():
    """SEC-08: LOG_LEVEL=DEBUG would print OAuth state tokens and membership data in CI logs."""
    for name, text in all_workflow_texts().items():
        assert not re.search(r"LOG_LEVEL\s*[:=]\s*['\"]?DEBUG", text, re.I), name


# ------------------------------------------------------------------------------------ self-tests

def test_selftest_trigger_parser_sees_a_pull_request_trigger():
    text = "name: x\non:\n  schedule:\n    - cron: '0 6 * * 1'\n  workflow_dispatch:\n  pull_request:\njobs:\n  a:\n"
    assert triggers(text) == ["schedule", "workflow_dispatch", "pull_request"]
    assert triggers("on: [push]\njobs:\n") == ["push"]


def test_selftest_job_name_parser():
    text = "jobs:\n  build:\n    runs-on: x\n  unit:\n    name: unit-tests\n"
    assert job_names(text) == {"build", "unit", "unit-tests"}
