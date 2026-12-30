"""Contract tests for the AV03 Single-DAG thin workflow template."""

from __future__ import annotations

import unittest
from pathlib import Path

import yaml

REPO_ROOT = Path(__file__).resolve().parents[1]
TEMPLATE_PATH = REPO_ROOT / "templates" / "aer-unified-verify.yml"


class SingleDagTemplateTests(unittest.TestCase):
    def setUp(self) -> None:
        self.raw = TEMPLATE_PATH.read_text(encoding="utf-8")
        self.doc = yaml.safe_load(self.raw)

    def test_supplement_e_concurrency_contract(self) -> None:
        conc = self.doc["concurrency"]
        self.assertEqual(
            conc["group"],
            "${{ github.workflow }}-${{ github.event_name }}-${{ github.event.pull_request.number || github.run_id }}",
        )
        self.assertEqual(
            conc["cancel-in-progress"],
            "${{ github.event_name == 'pull_request' }}",
        )

    def test_minimal_permissions_no_checks_write(self) -> None:
        perms = self.doc["permissions"]
        self.assertEqual(perms.get("contents"), "read")
        self.assertEqual(perms.get("pull-requests"), "read")
        self.assertNotIn("checks", perms)

    def test_dual_gates_fail_closed_and_retention_7d(self) -> None:
        jobs = self.doc["jobs"]
        self.assertIn("shared-tests", jobs)
        self.assertIn("aer-differential", jobs)
        self.assertIn("ci-gate", jobs)
        self.assertIn("aer-verify-gate", jobs)

        for gate_key in ("ci-gate", "aer-verify-gate"):
            gate_if = jobs[gate_key]["if"]
            self.assertIn("always()", gate_if)

        self.assertIn("retention-days: 7", self.raw)
        gate_action = (REPO_ROOT / "gate" / "action.yml").read_text(encoding="utf-8")
        shared_action = (REPO_ROOT / "shared-run" / "action.yml").read_text(encoding="utf-8")
        self.assertIn("pull_request.head.sha", gate_action)
        self.assertIn("pull_request.base.sha", gate_action)
        self.assertIn("executionCount", shared_action)
        self.assertIsInstance(yaml.safe_load(gate_action), dict)
        self.assertIsInstance(yaml.safe_load(shared_action), dict)

    def test_no_mutable_main_or_old_v023_in_template(self) -> None:
        self.assertNotIn("@main", self.raw)
        self.assertNotIn("v0.2.3", self.raw)
        self.assertIn("v0.2.4-rc.2", self.raw)
        self.assertIn("producer-attempt:", self.raw)
        self.assertIn("aer-producer-attempt:", self.raw)

    def test_reference_workflow_uses_approved_release_not_private_git_pip(self) -> None:
        ref_wf = (REPO_ROOT / ".github" / "workflows" / "l1-reference-verify.yml").read_text(encoding="utf-8")
        self.assertNotIn("git+https://github.com/aer-runtime/aer-runtime.git", ref_wf)
        installer = REPO_ROOT / "scripts" / "install_runtime.sh"
        self.assertTrue(installer.is_file())
        inst_raw = installer.read_text(encoding="utf-8")
        self.assertIn("sha256sum -c --strict", inst_raw)
        self.assertIn("frank8ai/aer-verify-action", inst_raw)

    def test_shared_run_has_no_fallback_hash_or_zero_placeholders(self) -> None:
        shared_action = (REPO_ROOT / "shared-run" / "action.yml").read_text(encoding="utf-8")
        self.assertNotIn('b"aer-comp-id/v1\\x00" + raw', shared_action)
        self.assertNotIn('"imageDigest": "host@sha256:" + "0" * 64', shared_action)
        self.assertNotIn('"contractSha256": "sha256:" + "0" * 64', shared_action)
        self.assertNotIn('"oracleSha256": "sha256:" + "0" * 64', shared_action)
        self.assertNotIn('"proofPlanSha256": "sha256:" + "0" * 64', shared_action)
        self.assertNotIn('"inputClosureVerified": True', shared_action)
        self.assertNotIn('"secretsExcluded": True', shared_action)
        self.assertNotIn('"retryObservability": "OBSERVED_ZERO"', shared_action)
        self.assertIn("UNAVAILABLE_FALLBACK_FULL", shared_action)

    def test_gate_calls_runtime_reconcile_and_binds_attempts(self) -> None:
        gate_action = (REPO_ROOT / "gate" / "action.yml").read_text(encoding="utf-8")
        self.assertIn("reconcile-obligations", gate_action)
        self.assertIn("producer-attempt:", gate_action)
        self.assertIn("consumer-attempt:", gate_action)
        self.assertIn("aer-producer-attempt:", gate_action)
        self.assertIn("PRODUCER_ATTEMPT", gate_action)
        # B6: missing aer runtime must fail closed, never silently skip reconcile-obligations
        self.assertIn("authoritative aer runtime not available for reconcile-obligations", gate_action)
        self.assertNotIn("aer binary not mounted", gate_action)

    def test_action_passes_through_shared_evidence_flags(self) -> None:
        # B7: action.yml must forward --shared-evidence / --run-id / --consumer-attempt to aer accept
        root_action = (REPO_ROOT / "action.yml").read_text(encoding="utf-8")
        self.assertIn("shared-evidence-path:", root_action)
        self.assertIn("--shared-evidence", root_action)
        self.assertIn("--run-id", root_action)
        self.assertIn("--consumer-attempt", root_action)
        self.assertIn("B5:", root_action)

    def test_shared_run_requires_authoritative_runtime(self) -> None:
        # B4: shared-run must fail closed when authoritative aer runtime is absent
        shared_action = (REPO_ROOT / "shared-run" / "action.yml").read_text(encoding="utf-8")
        self.assertIn("require-runtime:", shared_action)
        self.assertIn("Authoritative aer runtime", shared_action)
        self.assertIn("refusing to emit empty identity", shared_action)

    def test_plan_incremental_action_uses_authoritative_runtime_and_shadow_hold_defaults(self) -> None:
        plan_action_path = REPO_ROOT / "plan-incremental" / "action.yml"
        self.assertTrue(plan_action_path.is_file())
        raw = plan_action_path.read_text(encoding="utf-8")
        doc = yaml.safe_load(raw)
        self.assertIsInstance(doc, dict)
        self.assertEqual(doc["inputs"]["mode"]["default"], "shadow")
        self.assertEqual(doc["inputs"]["l2-trust-posture"]["default"], "HOLD")
        self.assertIn("plan-incremental", raw)
        self.assertIn("no fallback hash allowed", raw)
        self.assertNotIn('b"aer-comp-id/v1\\x00"', raw)


if __name__ == "__main__":
    unittest.main()
