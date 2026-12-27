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


if __name__ == "__main__":
    unittest.main()
