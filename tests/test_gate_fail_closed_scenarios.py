"""Fail-closed scenario tests for gate/action.yml (failure, cancel, missing evidence, rerun)."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import textwrap
import unittest
from pathlib import Path

import yaml

REPO_ROOT = Path(__file__).resolve().parents[1]
GATE_ACTION_PATH = REPO_ROOT / "gate" / "action.yml"


def _extract_gate_python_script() -> str:
    doc = yaml.safe_load(GATE_ACTION_PATH.read_text(encoding="utf-8"))
    for step in doc["runs"]["steps"]:
        run_src = step.get("run", "")
        if "python3 - <<'PY'" in run_src:
            start = run_src.index("python3 - <<'PY'") + len("python3 - <<'PY'")
            end = run_src.rindex("\nPY")
            return textwrap.dedent(run_src[start:end]).lstrip("\n")
    raise AssertionError("Could not locate embedded Python script in gate/action.yml")


def _base_env(overrides: dict[str, str] | None = None) -> dict[str, str]:
    env = dict(os.environ)
    env.update(
        {
            "GATE_NAME": "AER Verify",
            "SHARED_RESULT": "success",
            "EXPECTED_IDENTITY": "a" * 64,
            "EXPECTED_TREE": "b" * 40,
            "PRODUCER_ATTEMPT": "1",
            "CONSUMER_ATTEMPT": "1",
            "REQUIRE_AER": "true",
            "AER_RESULT": "success",
            "AER_VERDICT": "PASS",
            "AER_PRODUCER_ATTEMPT": "1",
            "AER_IDENTITY": "",
            "EVENT_NAME": "push",
            "PR_NUMBER": "",
            "EXPECTED_HEAD": "",
            "EXPECTED_BASE": "",
            "LIVE_PR_JSON": "",
            "GITHUB_RUN_ID": "999001",
            "GITHUB_RUN_ATTEMPT": "1",
        }
    )
    if overrides:
        env.update(overrides)
    return env


def _valid_shared_result(**overrides: object) -> dict[str, object]:
    doc: dict[str, object] = {
        "groupId": "unit",
        "disposition": "EXECUTED",
        "executionCount": 1,
        "verdict": "PASS",
        "identitySha256": "a" * 64,
        "testedTreeSha": "b" * 40,
        "runId": "999001",
        "jobLogicalKey": "shared:unit",
        "producerAttempt": 1,
        "consumerAttempt": 1,
        "flakyObserved": False,
        "retryObservability": "UNKNOWN",
    }
    doc.update(overrides)
    return doc


class GateFailClosedScenarioTests(unittest.TestCase):
    def setUp(self) -> None:
        self.gate_py = _extract_gate_python_script()
        self.gate_doc = yaml.safe_load(GATE_ACTION_PATH.read_text(encoding="utf-8"))

    def _run_gate_py(self, cwd: Path, env: dict[str, str]) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [sys.executable, "-c", self.gate_py],
            cwd=str(cwd),
            env=env,
            capture_output=True,
            text=True,
            check=False,
        )

    def test_failure_and_cancellation_blocked_by_shell_guard(self) -> None:
        reconcile_step = next(
            s for s in self.gate_doc["runs"]["steps"] if "Reconcile obligations" in s.get("name", "")
        )
        run_src = reconcile_step["run"]
        self.assertIn('if [ "$SHARED_RESULT" != "success" ]; then', run_src)
        self.assertIn('if [ "$AER_RESULT" != "success" ]; then', run_src)
        self.assertIn("never skipped-success", run_src)

    def test_missing_shared_evidence_fails_closed(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            proc = self._run_gate_py(Path(td), _base_env())
            self.assertEqual(proc.returncode, 2)
            self.assertIn("Shared L1 evidence file missing", proc.stderr)

    def test_failed_verdict_in_shared_evidence_fails_closed(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / "artifacts" / "shared").mkdir(parents=True)
            (root / "artifacts" / "shared" / "shared-result.json").write_text(
                json.dumps(_valid_shared_result(verdict="FAIL", disposition="UNSATISFIED")),
                encoding="utf-8",
            )
            proc = self._run_gate_py(root, _base_env())
            self.assertEqual(proc.returncode, 1)
            self.assertIn("shared verdict='FAIL'", proc.stderr)

    def test_rerun_producer_attempt_mismatch_fails_closed(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / "artifacts" / "shared").mkdir(parents=True)
            (root / "artifacts" / "shared" / "shared-result.json").write_text(
                json.dumps(_valid_shared_result(producerAttempt=1)),
                encoding="utf-8",
            )
            # Consumer expects producerAttempt=2 on rerun, but stale artifact is from attempt 1.
            proc = self._run_gate_py(
                root,
                _base_env({"PRODUCER_ATTEMPT": "2", "CONSUMER_ATTEMPT": "2", "GITHUB_RUN_ATTEMPT": "2"}),
            )
            self.assertEqual(proc.returncode, 1)
            self.assertIn("producerAttempt mismatch", proc.stderr)

    def test_rerun_future_producer_attempt_fails_closed(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / "artifacts" / "shared").mkdir(parents=True)
            (root / "artifacts" / "shared" / "shared-result.json").write_text(
                json.dumps(_valid_shared_result(producerAttempt=3)),
                encoding="utf-8",
            )
            proc = self._run_gate_py(
                root,
                _base_env({"PRODUCER_ATTEMPT": "3", "CONSUMER_ATTEMPT": "2", "GITHUB_RUN_ATTEMPT": "2"}),
            )
            self.assertEqual(proc.returncode, 1)
            self.assertIn("invalid producerAttempt=3 consumerAttempt=2", proc.stderr)

    def test_missing_aer_producer_attempt_fails_closed(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / "artifacts" / "shared").mkdir(parents=True)
            (root / "artifacts" / "shared" / "shared-result.json").write_text(
                json.dumps(_valid_shared_result()),
                encoding="utf-8",
            )
            proc = self._run_gate_py(root, _base_env({"AER_PRODUCER_ATTEMPT": ""}))
            self.assertEqual(proc.returncode, 2)
            self.assertIn("missing real aer-producer-attempt", proc.stderr)

    def test_zero_placeholder_identity_fails_closed(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / "artifacts" / "shared").mkdir(parents=True)
            (root / "artifacts" / "shared" / "shared-result.json").write_text(
                json.dumps(_valid_shared_result(identitySha256="0" * 64)),
                encoding="utf-8",
            )
            proc = self._run_gate_py(root, _base_env({"EXPECTED_IDENTITY": "0" * 64}))
            self.assertEqual(proc.returncode, 2)
            self.assertIn("missing or placeholder identitySha256", proc.stderr)


if __name__ == "__main__":
    unittest.main()
