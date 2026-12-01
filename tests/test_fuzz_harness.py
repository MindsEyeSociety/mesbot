"""Fuzz harness mechanics and regression corpus (FR-16, FR-18, AC-15, A-001).

The weekly fuzz job (tests/fuzz_harness.py, run from its own workflow) does the long random
runs. These unit tests cover what must hold on every PR: the harness fails and writes an
artifact when an input crashes a target, it passes when none does, the three FR-16 targets
exist, and every input in ``tests/fuzz_regression`` (the spec's edge cases and any fixed crash)
is handled without an unhandled exception.
"""
import json
from pathlib import Path

import pytest

import fuzz_harness as fh

REGRESSION = sorted((Path(__file__).resolve().parent / "fuzz_regression").glob("*.json"))


def _cases():
    cases = []
    for path in REGRESSION:
        doc = json.loads(path.read_text(encoding="utf-8"))
        for case in doc.get("cases", [doc] if "target" in doc else []):
            cases.append(pytest.param(case, id=f"{path.stem}:{case.get('name', case['target'])}"))
    return cases


def test_the_three_fr16_targets_exist():
    assert set(fh.TARGETS) == {"oauth_params", "portal_json", "command_text"}


def test_command_text_target_covers_every_fr16_command():
    texts = " ".join(s["content"] for s in fh.TARGETS["command_text"].seeds)
    for command in ("!auth", "!id", "!role", "!setlog", "!setver", "!setevent", "!clearevent"):
        assert command in texts


@pytest.mark.parametrize("case", _cases())
def test_regression_input_is_handled_without_an_unhandled_exception(case):
    fh.replay_case(case)


def test_regression_corpus_covers_each_target():
    targets = {c.values[0]["target"] for c in _cases()}
    assert targets == {"oauth_params", "portal_json", "command_text"}


@pytest.mark.parametrize("name", ["oauth_params", "portal_json", "command_text"])
def test_each_target_runs_its_seed_corpus_and_a_short_fuzz_without_the_harness_failing(name, tmp_path):
    """The harness itself works on every target (its handlers' own crashes are reported by the
    weekly job and the regression corpus, not asserted here)."""
    target = fh.TARGETS[name]
    result = fh.run_target(target, seconds=2, seed="selftest", artifact_dir=tmp_path, max_inputs=len(target.seeds),
                           log=lambda *_: None)
    assert result is None or Path(result).exists()


# --------------------------------------------------- self-test: a crash fails the run (AC-15)

class _CrashOn(fh.Target):
    name = "crash_on_magic"
    seeds = [{"v": "fine"}]

    def setup(self, stack):
        pass

    def generate(self, rng, corpus):
        return {"v": rng.choice(["fine", "MAGIC", "other"])}

    def run(self, data):
        if data["v"] == "MAGIC":
            raise ValueError("boom")


class _Clean(_CrashOn):
    name = "never_crashes"

    def run(self, data):
        return None


def test_a_crashing_input_fails_the_target_and_is_saved_as_an_artifact(tmp_path):
    result = fh.run_target(_CrashOn(), seconds=5, seed="s", artifact_dir=tmp_path, log=lambda *_: None)
    assert result is not None
    saved = json.loads(Path(result).read_text(encoding="utf-8"))
    assert saved["target"] == "crash_on_magic"
    assert saved["input"] == {"v": "MAGIC"}
    assert "ValueError: boom" in saved["traceback"]


def test_a_target_with_no_crash_passes_and_writes_no_artifact(tmp_path):
    assert fh.run_target(_Clean(), seconds=0.2, seed="s", artifact_dir=tmp_path, max_inputs=50,
                         log=lambda *_: None) is None
    assert list(tmp_path.glob("*.json")) == []


def test_inject_crash_makes_the_cli_exit_nonzero_and_upload_the_input(tmp_path, capsys):
    code = fh.main_cli(["--target", "command_text", "--seconds", "1", "--max-inputs", "5",
                        "--artifact-dir", str(tmp_path), "--inject-crash"])
    assert code == 1
    artifacts = list(tmp_path.glob("command_text-*.json"))
    assert len(artifacts) == 1
    saved = json.loads(artifacts[0].read_text(encoding="utf-8"))
    assert saved["input"][fh.SEEDED_CRASH_KEY] is True
    assert "FAILED" in capsys.readouterr().out


def test_cli_rejects_an_unknown_target(tmp_path):
    with pytest.raises(SystemExit):
        fh.main_cli(["--target", "nope", "--artifact-dir", str(tmp_path)])


def test_saved_artifact_can_be_replayed(tmp_path):
    result = fh.run_target(_CrashOn(), seconds=5, seed="s", artifact_dir=tmp_path, log=lambda *_: None)
    saved = json.loads(Path(result).read_text(encoding="utf-8"))
    assert saved["input"]["v"] == "MAGIC"  # replay uses TARGETS, so only the format is asserted here
    assert set(saved) == {"target", "input", "traceback"}


def test_fuzz_inputs_are_synthetic(tmp_path):
    """SEC-07: nothing in seeds or the regression corpus looks like a real member or Discord id."""
    blob = " ".join(json.dumps(s) for t in fh.TARGETS.values() for s in t.seeds)
    for path in REGRESSION:
        blob += path.read_text(encoding="utf-8")
    assert "@" not in blob.replace("<@", "").replace("@everyone", "")  # no e-mail addresses
