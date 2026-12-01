"""Static checks of ``.github/workflows/factory-ci.yml`` against the F-005 spec (v3).

In spec v3 the new Beta jobs (contract-tests, integration-tests, coverage, secret-scan,
static-analysis and the fuzz job) are rendered into their own ``factory-<job>.yml`` files and are
checked in ``tests/test_ci_config.py`` (FR-06, FR-14, FR-17, FR-20 to FR-22, FR-27, AC-25).
``factory-ci.yml`` itself is not edited by this feature and its header carries no required-checks
list (FR-27), so this file only checks what still applies to it: the pinning and hash rules
(FR-28, AC-26, SEC-04, SEC-05, SEC-08) and the no-inline-suppression rule (FR-22).
"""
import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
WORKFLOW = ROOT / ".github" / "workflows" / "factory-ci.yml"


@pytest.fixture(scope="module")
def text():
    return WORKFLOW.read_text(encoding="utf-8")


def jobs(text):
    """``{job name: block text}`` for the jobs under the top-level ``jobs:`` key."""
    body = text.split("\njobs:\n", 1)[1]
    parts = re.split(r"^  ([a-z][a-z0-9-]*):[^\n]*$", body, flags=re.M)
    return {parts[i]: parts[i + 1] for i in range(1, len(parts), 2)}


# --- FR-22: no inline suppressions ----------------------------------------------------------------

def test_no_inline_nosemgrep_comments_in_python_files():
    # Only a "# nosemgrep" comment suppresses a finding; tests that merely mention the word as
    # text (for example, checking the rule file does not contain it) are not suppressions.
    offenders = [str(p) for p in ROOT.rglob("*.py")
                 if ".git" not in p.parts
                 and re.search(r"#\s*nosemgrep", p.read_text(encoding="utf-8", errors="ignore"))
                 and p.name != Path(__file__).name]
    assert not offenders, offenders


# --- FR-27: factory-ci.yml carries no required-checks list ----------------------------------------

def test_factory_ci_header_does_not_carry_a_required_checks_list():
    header = []
    for line in WORKFLOW.read_text(encoding="utf-8").splitlines():
        if line.startswith("name:"):
            break
        header.append(line)
    assert not re.search(r"beta required checks", "\n".join(header), re.I)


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
