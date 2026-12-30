#!/usr/bin/env python3
"""F02 Product-Level Repository Compatibility & Test Deduplication Auditor.

Inspects a repository's `.github/workflows/*.yml` and `.aer/acceptance/*.yml`
to report:
1. Onboarding status & current AER action/runtime version
2. Version compatibility against `version-compatibility.json`
3. Ordinary CI vs AER execution entrypoints & duplicate test scope detection
4. Minimal migration plan & fallback mechanism verification
5. Config validation errors (fail-closed)
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path
from typing import Any

import yaml

COMPAT_PATH = Path(__file__).resolve().parents[1] / "version-compatibility.json"


def _load_compat() -> dict[str, Any]:
    if COMPAT_PATH.is_file():
        return json.loads(COMPAT_PATH.read_text(encoding="utf-8"))
    return {"supportedRuntimeVersions": ["v0.2.4"], "defaultRuntimeVersion": "v0.2.4"}


def audit_repository(repo_root: Path) -> dict[str, Any]:
    compat = _load_compat()
    supported = set(compat.get("supportedRuntimeVersions") or [])
    wf_dir = repo_root / ".github" / "workflows"
    aer_dir = repo_root / ".aer" / "acceptance"

    workflows = sorted(list(wf_dir.glob("*.yml")) + list(wf_dir.glob("*.yaml"))) if wf_dir.is_dir() else []
    contracts = sorted(list(aer_dir.glob("*.yml")) + list(aer_dir.glob("*.yaml"))) if aer_dir.is_dir() else []

    aer_workflows: list[str] = []
    ci_workflows: list[str] = []
    action_refs: list[str] = []
    uses_shared_run = False
    uses_gate = False
    has_force_full_fallback = False
    ci_test_commands: list[dict[str, str]] = []
    aer_test_commands: list[dict[str, str]] = []
    validation_errors: list[str] = []

    for wf in workflows:
        raw = wf.read_text(encoding="utf-8", errors="replace")
        try:
            doc = yaml.safe_load(raw) or {}
        except Exception as exc:
            validation_errors.append(f"{wf.name}: invalid YAML ({exc})")
            continue

        is_aer_wf = bool(re.search(r"aer-verify-action|aer\s+accept|aer-trusted", raw))
        if is_aer_wf:
            aer_workflows.append(wf.name)
        else:
            ci_workflows.append(wf.name)

        for m in re.finditer(r"uses:\s*['\"]?frank8ai/aer-verify-action(?:/[a-z-]+)?@([A-Za-z0-9._-]+)", raw):
            action_refs.append(m.group(1))
        if "aer-verify-action/shared-run@" in raw or "./shared-run" in raw:
            uses_shared_run = True
        if "aer-verify-action/gate@" in raw or "./gate" in raw:
            uses_gate = True
        if "CI_DISABLE_REUSE" in raw or "force-full" in raw or "force_full_ci" in raw:
            has_force_full_fallback = True

        jobs = doc.get("jobs") if isinstance(doc, dict) else {}
        if isinstance(jobs, dict):
            for job_id, job in jobs.items():
                if not isinstance(job, dict):
                    continue
                for step in job.get("steps") or []:
                    if not isinstance(step, dict):
                        continue
                    run_cmd = str(step.get("run") or "")
                    with_cmd = str((step.get("with") or {}).get("test-command") or "")
                    cmd = with_cmd or run_cmd
                    if re.search(r"\b(pytest|unittest|vitest|jest|cargo test|go test|verify_non_postgres)\b", cmd):
                        entry = {"workflow": wf.name, "job": job_id, "command": cmd.strip().splitlines()[0][:120]}
                        if is_aer_wf:
                            aer_test_commands.append(entry)
                        else:
                            ci_test_commands.append(entry)

    current_version = action_refs[0] if action_refs else ("in-repo-runtime" if aer_workflows else "none")
    compatible = bool(
        current_version in supported
        or re.fullmatch(r"[0-9a-f]{40}", current_version)
        or current_version == "in-repo-runtime"
    )
    if not contracts and aer_workflows:
        validation_errors.append("AER workflow detected but .aer/acceptance/*.yml contract is missing")

    duplicate_risk = bool(ci_test_commands and aer_test_commands and not (uses_shared_run and uses_gate))
    migration_steps: list[str] = []
    if not aer_workflows:
        migration_steps.append("Adopt templates/aer-unified-verify.yml with default L1 dedup and default auto-merge policy.")
    else:
        if not compatible:
            migration_steps.append(f"Upgrade aer-verify-action ref from {current_version!r} to pinned {compat.get('defaultRuntimeVersion')!r} or immutable commit SHA.")
        if not uses_shared_run or not uses_gate:
            migration_steps.append("Adopt shared-run + gate single-DAG template so equivalent tests execute once for CI and AER.")
        if ci_test_commands and aer_test_commands:
            migration_steps.append("Gate redundant PR test job in ordinary CI workflow on `vars.CI_DISABLE_REUSE == 'true'` or non-PR events; keep non-equivalent checks independent.")
        if not has_force_full_fallback:
            migration_steps.append("Add explicit `force_full_ci` / `CI_DISABLE_REUSE` fallback override.")

    return {
        "schemaVersion": "aer-dedup-audit/v1",
        "repositoryPath": str(repo_root),
        "onboarded": bool(aer_workflows),
        "currentAerVersion": current_version,
        "compatibleWithLatest": compatible,
        "usesUnifiedL1Template": uses_shared_run and uses_gate,
        "hasFallbackOverride": has_force_full_fallback,
        "aerWorkflows": aer_workflows,
        "ordinaryCiWorkflows": ci_workflows,
        "acceptanceContracts": [c.name for c in contracts],
        "ordinaryCiTestEntries": ci_test_commands,
        "aerTestEntries": aer_test_commands,
        "duplicateComputeDetected": duplicate_risk,
        "validationErrors": validation_errors,
        "minimalMigrationPlan": migration_steps,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("repo_root", nargs="?", default=".")
    args = parser.parse_args(argv)
    report = audit_repository(Path(args.repo_root).resolve())
    print(json.dumps(report, indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    sys.exit(main())
