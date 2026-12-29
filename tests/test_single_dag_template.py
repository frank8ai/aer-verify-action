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
        self.assertIn("v0.2.4-rc.1", self.raw)
        self.assertIn("producer-attempt:", self.raw)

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
        self.assertIn("PRODUCER_ATTEMPT", gate_action)


if __name__ == "__main__":
    unittest.main()
