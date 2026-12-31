"""Contract tests for F01 authoritative gate, version compatibility, and F03 default auto-merge gate."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT))

import auto_merge_gate as amg
from tests.test_gate_fail_closed_scenarios import (
    _base_env,
    _extract_gate_python_script,
    _valid_shared_result,
)


class F01AuthoritativeGateTests(unittest.TestCase):
    def setUp(self) -> None:
        self.gate_py = _extract_gate_python_script()

    def _run_gate(self, cwd: Path, env: dict[str, str]) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [sys.executable, "-c", self.gate_py],
            cwd=str(cwd),
            env=env,
            capture_output=True,
            text=True,
            check=False,
        )

    def test_missing_aer_verdict_fails_closed(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / "artifacts" / "shared").mkdir(parents=True)
            (root / "artifacts" / "shared" / "shared-result.json").write_text(
                json.dumps(_valid_shared_result()), encoding="utf-8"
            )
            proc = self._run_gate(
                root,
                _base_env({"AER_VERDICT": "", "AER_IDENTITY": "c" * 64}),
            )
            self.assertEqual(proc.returncode, 1)
            self.assertIn("authoritative aer-verdict must be PASS", proc.stderr)

    def test_missing_aer_identity_fails_closed_no_fallback_hash(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / "artifacts" / "shared").mkdir(parents=True)
            (root / "artifacts" / "shared" / "shared-result.json").write_text(
                json.dumps(_valid_shared_result()), encoding="utf-8"
            )
            proc = self._run_gate(root, _base_env({"AER_IDENTITY": ""}))
            self.assertEqual(proc.returncode, 2)
            self.assertIn("missing or invalid authoritative aer-identity", proc.stderr)

    def test_expired_shared_evidence_fails_closed(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / "artifacts" / "shared").mkdir(parents=True)
            (root / "artifacts" / "shared" / "shared-result.json").write_text(
                json.dumps(_valid_shared_result(expiresAt="2020-01-01T00:00:00Z")),
                encoding="utf-8",
            )
            proc = self._run_gate(root, _base_env({"AER_IDENTITY": "c" * 64}))
            self.assertEqual(proc.returncode, 1)
            self.assertIn("shared evidence expired", proc.stderr)

    def test_unsupported_runtime_version_fails_closed(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / "artifacts" / "shared").mkdir(parents=True)
            (root / "artifacts" / "shared" / "shared-result.json").write_text(
                json.dumps(_valid_shared_result()), encoding="utf-8"
            )
            proc = self._run_gate(
                root,
                _base_env(
                    {
                        "AER_IDENTITY": "c" * 64,
                        "RUNTIME_VERSION": "v0.0.1-unsupported",
                        "ACTION_ROOT": str(REPO_ROOT),
                    }
                ),
            )
            self.assertEqual(proc.returncode, 2)
            self.assertIn("not in supportedRuntimeVersions", proc.stderr)

    def test_version_compatibility_manifest_is_valid(self) -> None:
        compat = json.loads((REPO_ROOT / "version-compatibility.json").read_text(encoding="utf-8"))
        self.assertEqual(compat["schemaVersion"], "aer-version-compatibility/v1")
        self.assertIn(compat["defaultRuntimeVersion"], compat["supportedRuntimeVersions"])
        self.assertTrue(compat["autoMergeDefaults"]["policyEnabledByDefault"])
        self.assertEqual(compat["autoMergeDefaults"]["defaultTier"], "docs-deps-config")


class F03AutoMergeGateTests(unittest.TestCase):
    def _base_kwargs(self) -> dict[str, object]:
        return {
            "event_name": "pull_request",
            "policy_enabled": True,
            "kill_switch_active": False,
            "configured_tier": "docs-deps-config",
            "repo": "frank8ai/aer-verify-beta-fixture",
            "pr_number": 42,
            "expected_head_sha": "a" * 40,
            "expected_base_sha": "b" * 40,
            "aer_verdict": "PASS",
            "aer_identity": "c" * 64,
            "reconcile_passed": True,
            "live_pr": {
                "state": "open",
                "draft": False,
                "head": {"sha": "a" * 40},
                "base": {"sha": "b" * 40, "ref": "main"},
            },
            "changed_files": ["docs/guide.md"],
            "repo_info": {"allow_auto_merge": True},
            "branch_protection_status": 200,
            "branch_protection": {"required_status_checks": {"contexts": ["AER Verify", "CI"]}},
        }

    def test_eligible_docs_pr_reaches_would_enable(self) -> None:
        res = amg.evaluate_auto_merge_gate(**self._base_kwargs())
        self.assertEqual(res.status, "WOULD_ENABLE")
        self.assertTrue(res.eligible)
        self.assertEqual(res.detected_tier, "docs-deps-config")

    def test_failed_verdict_is_blocked(self) -> None:
        kw = self._base_kwargs()
        kw["aer_verdict"] = "FAIL"
        res = amg.evaluate_auto_merge_gate(**kw)
        self.assertEqual(res.status, "BLOCKED")
        self.assertFalse(res.eligible)
        self.assertTrue(any("AER_VERDICT_NOT_PASS" in r for r in res.reasons))

    def test_head_sha_drift_blocks_stale_verdict(self) -> None:
        kw = self._base_kwargs()
        kw["live_pr"] = {
            "state": "open",
            "draft": False,
            "head": {"sha": "f" * 40},
            "base": {"sha": "b" * 40, "ref": "main"},
        }
        res = amg.evaluate_auto_merge_gate(**kw)
        self.assertEqual(res.status, "BLOCKED")
        self.assertFalse(res.eligible)
        self.assertTrue(any("PR_HEAD_SHA_DRIFTED" in r for r in res.reasons))

    def test_protected_surface_routes_to_human_required(self) -> None:
        kw = self._base_kwargs()
        kw["changed_files"] = ["docs/guide.md", ".github/workflows/aer-verify.yml"]
        res = amg.evaluate_auto_merge_gate(**kw)
        self.assertEqual(res.status, "HUMAN_REQUIRED")
        self.assertFalse(res.eligible)
        self.assertIn("PROTECTED_SURFACE_TOUCHED", res.reasons)

    def test_branch_protection_403_reports_blocked_never_bypassed(self) -> None:
        kw = self._base_kwargs()
        kw["branch_protection_status"] = 403
        kw["branch_protection"] = {"message": "Upgrade to GitHub Pro"}
        kw["repo_info"] = {"allow_auto_merge": False}
        res = amg.evaluate_auto_merge_gate(**kw)
        self.assertEqual(res.status, "BLOCKED")
        self.assertFalse(res.eligible)
        self.assertIn("REPO_AUTO_MERGE_DISABLED", res.reasons)
        self.assertIn("BRANCH_PROTECTION_FORBIDDEN_403", res.reasons)

    def test_kill_switch_and_opt_out_disable_auto_merge(self) -> None:
        kw = self._base_kwargs()
        kw["kill_switch_active"] = True
        res = amg.evaluate_auto_merge_gate(**kw)
        self.assertEqual(res.status, "DISABLED")
        self.assertFalse(res.eligible)
        self.assertIn("KILL_SWITCH_ACTIVE", res.reasons)

        kw2 = self._base_kwargs()
        kw2["policy_enabled"] = False
        res2 = amg.evaluate_auto_merge_gate(**kw2)
        self.assertEqual(res2.status, "DISABLED")
        self.assertIn("AUTO_MERGE_POLICY_DISABLED", res2.reasons)

    def test_runtime_policy_parity_verdict_config_labels_and_maximum_tier(self) -> None:
        # verdictConfigurationFiles must never classify as docs-deps-config
        self.assertEqual(amg.classify_change_tier(["conftest.py"]), "local-bugfix")
        self.assertEqual(amg.classify_change_tier(["pyproject.toml"]), "local-bugfix")
        # Added/removed non-tier1 files classify as maximum (matching core/aer/merge_policy.py)
        self.assertEqual(
            amg.classify_change_tier(["src/new_module.py"], file_statuses={"src/new_module.py": "added"}),
            "maximum",
        )
        self.assertEqual(
            amg.classify_change_tier(["src/app.py"], file_statuses={"src/app.py": "modified"}),
            "local-bugfix",
        )
        # High-risk opt-out label forces HUMAN_REQUIRED even for docs-only PR
        kw = self._base_kwargs()
        kw["live_pr"] = {**kw["live_pr"], "labels": [{"name": "high-risk"}]}
        res = amg.evaluate_auto_merge_gate(**kw)
        self.assertEqual(res.status, "HUMAN_REQUIRED")
        self.assertFalse(res.eligible)
        self.assertIn("HIGH_RISK_LABEL_PRESENT:high-risk", res.reasons)

    def test_gate_cost_summary_consumes_runtime_metrics_not_hardcoded(self) -> None:
        root = Path(__file__).resolve().parents[1]
        gate_text = (root / "gate" / "action.yml").read_text(encoding="utf-8")
        self.assertNotIn('"legitimateReuses": 1 if require_aer else 0', gate_text)
        self.assertIn("runtime-acceptance-evidence", gate_text)
        self.assertIn("runtime-reconcile-obligations", gate_text)
        self.assertIn("testDurationSeconds", gate_text)
        self.assertIn("runnerComputeSeconds", gate_text)
        self.assertIn("fullPrVerificationSeconds", gate_text)
        action_text = (root / "action.yml").read_text(encoding="utf-8")
        self.assertIn("reusedCandidateGateCount", action_text)
        self.assertIn("executedCandidateGateCount", action_text)
        self.assertIn("aer-duration-seconds", action_text)
        shared_text = (root / "shared-run" / "action.yml").read_text(encoding="utf-8")
        self.assertIn('"durationSeconds": duration_seconds', shared_text)


if __name__ == "__main__":
    unittest.main()
