"""Static checks of ``.github/workflows/factory-ci.yml`` against the F-005 spec.

These read the workflow as text (no YAML library is a project dependency, and nothing is run or
fetched). They cover what the spec requires of CI: the Beta job set (section 2, FR-06, FR-14, FR-20
to FR-22), the header comment (FR-27, AC-25), the fuzz job's trigger and limits (FR-17, AC-16),
and the pinning and hash rules (FR-28, AC-26, SEC-04, SEC-05, SEC-08).
"""
import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
WORKFLOW = ROOT / ".github" / "workflows" / "factory-ci.yml"
REQUIRED = ["build", "smoke-test", "unit-tests", "contract-tests", "integration-tests", "coverage",
            "secret-scan", "static-analysis", "dependency-audit", "workflow-audit"]


@pytest.fixture(scope="module")
def text():
    return WORKFLOW.read_text(encoding="utf-8")


@pytest.fixture(scope="module")
def header(text):
    out = []
    for line in text.splitlines():
        if line.startswith("name:"):
            break
        out.append(line)
    return "\n".join(out)


def jobs(text):
    """``{job name: block text}`` for the jobs under the top-level ``jobs:`` key."""
    body = text.split("\njobs:\n", 1)[1]
    parts = re.split(r"^  ([a-z][a-z0-9-]*):[^\n]*$", body, flags=re.M)
    return {parts[i]: parts[i + 1] for i in range(1, len(parts), 2)}


def fuzz_job(text):
    found = {n: b for n, b in jobs(text).items() if "fuzz" in n}
    return found


# --- AC-25 / FR-27 ------------------------------------------------------------------------------

def test_header_lists_exactly_the_beta_required_checks(header):
    line = next((l for l in header.splitlines() if re.search(r"required checks?", l, re.I) and "beta" in l.lower()), None)
    assert line is not None or "Beta required" in header, "header must have a Beta required checks list"
    block = header[header.lower().index("beta"):]
    listed = [n for n in re.findall(r"[a-z]+(?:-[a-z]+)*", block) if n in REQUIRED]
    assert sorted(set(listed)) == sorted(REQUIRED)


def test_header_says_the_fuzz_job_is_scheduled_and_not_required(header):
    low = header.lower()
    assert "fuzz" in low
    assert "scheduled" in low and "not required" in low


# --- jobs ---------------------------------------------------------------------------------------

@pytest.mark.parametrize("name", REQUIRED)
def test_every_beta_required_job_exists(text, name):
    assert name in jobs(text)


def test_there_is_a_fuzz_job(text):
    assert len(fuzz_job(text)) == 1


def test_contract_tests_job_runs_the_contract_tests_with_a_mysql_service_and_no_secrets(text):
    block = jobs(text)["contract-tests"]
    assert "mysql:8" in block and "services:" in block
    assert re.search(r"pytest[^\n]*contract", block)
    assert "secrets." not in block
    assert re.search(r"health|mysqladmin ping|--health-cmd", block), "must wait for MySQL readiness"


def test_integration_tests_job_runs_the_integration_marker_against_mysql_8(text):
    block = jobs(text)["integration-tests"]
    assert "mysql:8" in block and "services:" in block
    assert re.search(r"-m\s+['\"]?integration", block)
    assert re.search(r"health|mysqladmin ping|--health-cmd", block)
    assert "secrets." not in block


def test_unit_tests_and_integration_tests_upload_branch_coverage_data(text):
    for name in ("unit-tests", "integration-tests"):
        block = jobs(text)[name]
        assert "coverage" in block or "--cov" in block, f"{name} must save coverage data"
        assert "--cov-branch" in block or "branch" in block or "--rcfile" in block or ".coveragerc" in block, name
        assert "actions/upload-artifact@" in block, name
        assert "--cov-fail-under" not in block and "--fail-under" not in block, f"{name} must not gate coverage"


def test_coverage_job_needs_both_and_gates_at_65(text):
    block = jobs(text)["coverage"]
    needs = re.search(r"needs:\s*\[?([^\n\]]*)", block)
    assert needs and "unit-tests" in needs.group(1) and "integration-tests" in needs.group(1)
    assert "actions/download-artifact@" in block
    assert re.search(r"coverage combine", block)
    assert re.search(r"--fail-under[= ]65\b", block) or re.search(r"fail_under\s*=\s*65", block)


def test_coverage_config_is_checked_in_with_branch_mode_and_the_right_sources():
    candidates = [ROOT / n for n in (".coveragerc", "coveragerc", "pyproject.toml", "setup.cfg", "tox.ini")]
    cfg = next((p for p in candidates
                if p.exists() and re.search(r"\[(tool\.)?coverage", p.read_text(encoding="utf-8"))), None)
    assert cfg is not None, "no coverage config file is checked in"
    body = cfg.read_text(encoding="utf-8")
    assert re.search(r"branch\s*=\s*(True|true|1)", body)
    for src in ("main.py", "server.py", "name_utils.py", "scripts"):
        assert src in body
    assert "tests" in body  # tests/ is excluded


def test_secret_scan_uses_pinned_gitleaks_checked_by_sha256_over_full_history(text):
    block = jobs(text)["secret-scan"]
    assert "gitleaks" in block
    assert re.search(r"sha256sum\s+(--check|-c)|SHA256", block, re.I)
    assert re.search(r"[0-9a-f]{64}", block)
    assert re.search(r"v?\d+\.\d+\.\d+", block)
    assert "fetch-depth: 0" in block or "--log-opts" in block


def test_static_analysis_runs_semgrep_offline_with_checked_in_rules(text):
    block = jobs(text)["static-analysis"]
    assert "semgrep" in block.lower()
    assert "--error" in block or "--severity" in block or "ERROR" in block
    assert re.search(r"--hash=sha256:[0-9a-f]{64}|--require-hashes", block)
    assert "--metrics" in block and "off" in block or "--metrics=off" in block


def test_no_inline_nosemgrep_comments_in_python_files():
    offenders = [str(p) for p in ROOT.rglob("*.py")
                 if ".git" not in p.parts and "nosemgrep" in p.read_text(encoding="utf-8", errors="ignore")
                 and p.name != Path(__file__).name]
    assert not offenders, offenders


# --- fuzz job (FR-17, AC-16) --------------------------------------------------------------------

def test_workflow_has_the_monday_schedule_and_a_manual_trigger(text):
    on = text.split("\njobs:\n", 1)[0]
    assert re.search(r'cron:\s*"0 6 \* \* 1"', on)
    assert "workflow_dispatch" in on


def test_fuzz_job_does_not_run_on_pull_requests(text):
    (name, block), = fuzz_job(text).items()
    cond = re.search(r"^\s+if:\s*(.+)$", block, re.M)
    assert cond, "the fuzz job needs an if: that keeps it off pull requests"
    c = cond.group(1)
    assert "pull_request" in c and ("!=" in c or "schedule" in c or "workflow_dispatch" in c)


def test_fuzz_job_is_bounded_and_uploads_the_crashing_input(text):
    (name, block), = fuzz_job(text).items()
    mins = re.search(r"timeout-minutes:\s*(\d+)", block)
    assert mins and int(mins.group(1)) <= 60
    assert "MESBOT_FUZZ" in block
    assert "actions/upload-artifact@" in block and re.search(r"if:\s*(failure\(\)|always\(\))", block)
    secs = re.search(r"MESBOT_FUZZ_SECONDS['\"]?:?\s*['\"]?(\d+)", block)
    assert secs and 600 <= int(secs.group(1)) and 3 * int(secs.group(1)) <= 3600


def test_fuzz_job_receives_no_secrets_and_is_not_required(text, header):
    (name, block), = fuzz_job(text).items()
    assert "secrets." not in block
    assert name not in re.findall(r"[a-z]+(?:-[a-z]+)*", header[header.lower().index("beta"):] if "beta" in header.lower() else "")


# --- FR-28 / AC-26 / SEC-04 / SEC-05 / SEC-08 ---------------------------------------------------

def test_every_uses_is_pinned_to_a_full_commit_sha(text):
    uses = re.findall(r"^\s*-?\s*uses:\s*(\S+)", text, re.M)
    assert uses
    for u in uses:
        assert re.fullmatch(r"[\w./-]+@[0-9a-f]{40}", u), u


def test_every_pip_install_uses_hashes(text):
    for m in re.finditer(r"^.*pip\"? install.*$", text, re.M):
        assert "--require-hashes" in m.group(0), m.group(0)


def test_every_downloaded_binary_is_checked_against_a_sha256(text):
    for name, block in jobs(text).items():
        if re.search(r"\b(curl|wget)\b", block):
            assert re.search(r"sha256sum\s+(--check|-c)|shasum -a 256", block), name


def test_workflow_permissions_are_read_only_by_default_and_checkout_keeps_no_credentials(text):
    assert re.search(r"^permissions:\n  contents: read\n", text, re.M)
    for name, block in jobs(text).items():
        for m in re.finditer(r"actions/checkout@[0-9a-f]{40}[^\n]*\n((?:\s+with:\n(?:\s+[^\n]+\n)+)?)", block):
            assert "persist-credentials: false" in m.group(1), name


def test_artifact_uploading_jobs_get_no_more_than_the_permission_needed(text):
    for name, block in jobs(text).items():
        perms = re.search(r"^    permissions:\n((?:      [^\n]+\n)+)", block, re.M)
        if perms:
            assert "write-all" not in perms.group(1)
            assert not re.search(r"(contents|id-token|packages|pull-requests):\s*write", perms.group(1)), name


def test_ci_does_not_turn_on_debug_logging(text):
    assert not re.search(r"LOG_LEVEL\s*[:=]\s*['\"]?DEBUG", text, re.I)
