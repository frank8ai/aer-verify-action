#!/usr/bin/env python3
"""AER Default Trusted Auto-Merge Policy Gate.

Separates product policy default (auto-merge enabled by default) from
repository execution eligibility (requires verified PASS verdict, valid
authoritative identity, live PR SHA freshness, non-protected change tier,
GitHub repo allow_auto_merge=true, and active branch protection/rulesets).

Never bypasses GitHub Required Checks, Required Reviews, Branch Protection,
or Rulesets. When a repository lacks required protection or permissions,
explicitly reports BLOCKED with machine-readable reason codes.
"""

from __future__ import annotations

import argparse
import fnmatch
import json
import os
import re
import subprocess
import sys
import urllib.error
import urllib.request
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Mapping, Sequence

PROTECTED_PATTERNS: tuple[str, ...] = (
    ".github/workflows/*",
    ".github/workflows/**",
    ".aer/*",
    ".aer/**",
    "contracts/*",
    "contracts/**",
    "tests/golden/*",
    "tests/golden/**",
    "config/verification-manifest.json",
    "config/known-failures.json",
    "config/merge-policy.json",
    "config/forbidden-claims.json",
    "agent-workflow.yml",
    "policies/relayon-automation-policy.json",
    "core/aer/auto_merge_executor.py",
    "core/aer/merge_policy.py",
    "core/aer/trusted_verifier.py",
    "core/aer/workflow_semantic_proof.py",
    "core/aer/change_acceptance.py",
    "core/aer/closure.py",
    "gate/action.yml",
    "action.yml",
    "auto_merge_gate.py",
)

DOCS_DEPS_CONFIG_PATTERNS: tuple[str, ...] = (
    "*.md",
    "**/*.md",
    "*.mdx",
    "**/*.mdx",
    "*.rst",
    "**/*.rst",
    "*.adoc",
    "**/*.adoc",
    "docs/*",
    "docs/**",
    ".gitignore",
    ".gitattributes",
    ".editorconfig",
    "requirements*.txt",
    "constraints*.txt",
    "*.lock",
    "**/*.lock",
    "package-lock.json",
    "pnpm-lock.yaml",
    "go.sum",
)

# Mirrors aer-runtime config/merge-policy.json verdictConfigurationFiles:
# files that decide which tests run or what counts as pass are NEVER tier-1.
VERDICT_CONFIG_FILES: frozenset[str] = frozenset({
    "pytest.ini",
    "tox.ini",
    "setup.cfg",
    "pyproject.toml",
    "package.json",
    "makefile",
    "gnumakefile",
    "conftest.py",
})

# Human opt-out labels that lower autonomy to HUMAN_REQUIRED (never raise it).
HIGH_RISK_LABELS: frozenset[str] = frozenset({
    "high-risk",
    "do-not-merge",
    "manual-review-required",
    "aer:no-auto-merge",
})

TIER_ORDER: dict[str, int] = {
    "none": 0,
    "docs-deps-config": 1,
    "local-bugfix": 2,
    "maximum": 3,
}


def _matches_any(path: str, patterns: Sequence[str]) -> bool:
    norm = path.replace("\\", "/")
    while norm.startswith("./"):
        norm = norm[2:]
    norm = norm.lstrip("/")
    for pat in patterns:
        if fnmatch.fnmatch(norm, pat):
            return True
        if pat.endswith("/**") and norm.startswith(pat[:-3] + "/"):
            return True
    return False


def _is_verdict_config(path: str) -> bool:
    norm = path.replace("\\", "/")
    while norm.startswith("./"):
        norm = norm[2:]
    return norm.rsplit("/", 1)[-1].lower() in VERDICT_CONFIG_FILES


def classify_change_tier(
    changed_files: Sequence[str],
    file_statuses: Mapping[str, str] | None = None,
) -> str:
    """Classify changed files into protected, docs-deps-config, local-bugfix, or maximum.

    Mirrors aer-runtime core/aer/merge_policy.py classify_tier without introducing new tiers.
    """
    files = [f.strip().replace("\\", "/") for f in changed_files if f and f.strip()]
    if not files:
        return "protected"
    for f in files:
        if _matches_any(f, PROTECTED_PATTERNS):
            return "protected"
    if all((not _is_verdict_config(f)) and _matches_any(f, DOCS_DEPS_CONFIG_PATTERNS) for f in files):
        return "docs-deps-config"
    if file_statuses:
        for f in files:
            if (not _is_verdict_config(f)) and _matches_any(f, DOCS_DEPS_CONFIG_PATTERNS):
                continue
            st = str(file_statuses.get(f, "")).strip().lower()
            if st not in ("m", "modified"):
                return "maximum"
    return "local-bugfix"


@dataclass(frozen=True)
class AutoMergeDecision:
    status: str  # AUTO_MERGE_ENABLED | WOULD_ENABLE | BLOCKED | HUMAN_REQUIRED | DISABLED | SKIPPED_NON_PR
    policy_enabled: bool
    configured_tier: str
    detected_tier: str
    eligible: bool
    executed: bool
    reasons: tuple[str, ...]
    repo: str
    pr_number: int | None
    expected_head_sha: str
    live_head_sha: str
    aer_verdict: str
    aer_identity: str
    timestamp: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "schemaVersion": "aer-auto-merge-decision/v1",
            "status": self.status,
            "policyEnabled": self.policy_enabled,
            "configuredTier": self.configured_tier,
            "detectedTier": self.detected_tier,
            "eligible": self.eligible,
            "executed": self.executed,
            "reasons": list(self.reasons),
            "repository": self.repo,
            "prNumber": self.pr_number,
            "expectedHeadSha": self.expected_head_sha,
            "liveHeadSha": self.live_head_sha,
            "aerVerdict": self.aer_verdict,
            "aerIdentity": self.aer_identity,
            "timestamp": self.timestamp,
        }


def _gh_api_get(api_base: str, path: str, token: str) -> tuple[int, Any]:
    url = f"{api_base.rstrip('/')}{path}"
    headers = {
        "Accept": "application/vnd.github+json",
        "User-Agent": "aer-auto-merge-gate",
        "X-GitHub-Api-Version": "2022-11-28",
    }
    if token:
        headers["Authorization"] = f"Bearer {token}"
    req = urllib.request.Request(url, headers=headers, method="GET")
    try:
        with urllib.request.urlopen(req, timeout=15) as resp:
            return resp.status, json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        body = exc.read().decode("utf-8", errors="replace")
        try:
            parsed = json.loads(body)
        except Exception:
            parsed = {"message": body}
        return exc.code, parsed
    except Exception as exc:
        return 0, {"message": str(exc)}


def evaluate_auto_merge_gate(
    *,
    event_name: str,
    policy_enabled: bool,
    kill_switch_active: bool,
    configured_tier: str,
    repo: str,
    pr_number: int | None,
    expected_head_sha: str,
    expected_base_sha: str,
    aer_verdict: str,
    aer_identity: str,
    reconcile_passed: bool,
    live_pr: Mapping[str, Any] | None,
    changed_files: Sequence[str] | None,
    file_statuses: Mapping[str, str] | None = None,
    repo_info: Mapping[str, Any] | None,
    branch_protection_status: int,
    branch_protection: Mapping[str, Any] | None,
    rulesets_status: int = 404,
    rulesets: Sequence[Mapping[str, Any]] | None = None,
    branch_rules_status: int = 404,
    branch_rules: Sequence[Mapping[str, Any]] | None = None,
) -> AutoMergeDecision:
    now_ts = datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")
    tier_cfg = (configured_tier or "docs-deps-config").strip().lower()
    exp_head = (expected_head_sha or "").strip().lower()
    exp_base = (expected_base_sha or "").strip().lower()
    verdict = (aer_verdict or "").strip().upper()
    identity = (aer_identity or "").strip().lower()
    live_head = ""
    if isinstance(live_pr, Mapping):
        live_head = str(((live_pr.get("head") or {}).get("sha")) or live_pr.get("headRefOid") or "").strip().lower()

    if event_name != "pull_request" or not pr_number:
        return AutoMergeDecision(
            status="SKIPPED_NON_PR",
            policy_enabled=policy_enabled,
            configured_tier=tier_cfg,
            detected_tier="unknown",
            eligible=False,
            executed=False,
            reasons=("not_pull_request_event",),
            repo=repo,
            pr_number=pr_number,
            expected_head_sha=exp_head,
            live_head_sha=live_head,
            aer_verdict=verdict,
            aer_identity=identity,
            timestamp=now_ts,
        )

    if kill_switch_active or not policy_enabled or tier_cfg == "none":
        reasons = []
        if kill_switch_active:
            reasons.append("KILL_SWITCH_ACTIVE")
        if not policy_enabled:
            reasons.append("AUTO_MERGE_POLICY_DISABLED")
        if tier_cfg == "none":
            reasons.append("AUTO_MERGE_TIER_NONE")
        return AutoMergeDecision(
            status="DISABLED",
            policy_enabled=False,
            configured_tier=tier_cfg,
            detected_tier="unknown",
            eligible=False,
            executed=False,
            reasons=tuple(reasons),
            repo=repo,
            pr_number=pr_number,
            expected_head_sha=exp_head,
            live_head_sha=live_head,
            aer_verdict=verdict,
            aer_identity=identity,
            timestamp=now_ts,
        )

    if tier_cfg not in TIER_ORDER:
        return AutoMergeDecision(
            status="BLOCKED",
            policy_enabled=policy_enabled,
            configured_tier=tier_cfg,
            detected_tier="unknown",
            eligible=False,
            executed=False,
            reasons=(f"INVALID_AUTO_MERGE_TIER:{tier_cfg}",),
            repo=repo,
            pr_number=pr_number,
            expected_head_sha=exp_head,
            live_head_sha=live_head,
            aer_verdict=verdict,
            aer_identity=identity,
            timestamp=now_ts,
        )

    # 1. Authoritative verification checks (fail-closed)
    fail_reasons: list[str] = []
    if not reconcile_passed:
        fail_reasons.append("RECONCILE_OBLIGATIONS_NOT_PASSED")
    if verdict != "PASS":
        fail_reasons.append(f"AER_VERDICT_NOT_PASS:{verdict or 'MISSING'}")
    if not re.fullmatch(r"[0-9a-f]{64}", identity) or identity == "0" * 64:
        fail_reasons.append("MISSING_AUTHORITATIVE_AER_IDENTITY")

    # 2. Live PR freshness checks
    if not isinstance(live_pr, Mapping):
        fail_reasons.append("LIVE_PR_STATE_UNAVAILABLE")
    else:
        pr_state = str(live_pr.get("state") or "").lower()
        if pr_state != "open":
            fail_reasons.append(f"PR_NOT_OPEN:{pr_state or 'UNKNOWN'}")
        if bool(live_pr.get("draft")):
            fail_reasons.append("PR_IS_DRAFT")
        if not exp_head or not live_head or live_head != exp_head:
            fail_reasons.append(f"PR_HEAD_SHA_DRIFTED:expected={exp_head},live={live_head}")
        live_base = str(((live_pr.get("base") or {}).get("sha")) or "").strip().lower()
        if exp_base and live_base and live_base != exp_base:
            fail_reasons.append(f"PR_BASE_SHA_DRIFTED:expected={exp_base},live={live_base}")

    if fail_reasons:
        return AutoMergeDecision(
            status="BLOCKED",
            policy_enabled=policy_enabled,
            configured_tier=tier_cfg,
            detected_tier="unknown",
            eligible=False,
            executed=False,
            reasons=tuple(fail_reasons),
            repo=repo,
            pr_number=pr_number,
            expected_head_sha=exp_head,
            live_head_sha=live_head,
            aer_verdict=verdict,
            aer_identity=identity,
            timestamp=now_ts,
        )

    # 3. Human opt-out labels & change tier / protected surface classification
    pr_labels = [
        str(lbl.get("name") if isinstance(lbl, Mapping) else lbl).strip().lower()
        for lbl in (live_pr.get("labels") or [])
    ] if isinstance(live_pr, Mapping) else []
    opt_out_label = next((lbl for lbl in pr_labels if lbl in HIGH_RISK_LABELS), "")
    if opt_out_label:
        return AutoMergeDecision(
            status="HUMAN_REQUIRED",
            policy_enabled=policy_enabled,
            configured_tier=tier_cfg,
            detected_tier="protected",
            eligible=False,
            executed=False,
            reasons=(f"HIGH_RISK_LABEL_PRESENT:{opt_out_label}",),
            repo=repo,
            pr_number=pr_number,
            expected_head_sha=exp_head,
            live_head_sha=live_head,
            aer_verdict=verdict,
            aer_identity=identity,
            timestamp=now_ts,
        )

    if changed_files is None:
        return AutoMergeDecision(
            status="HUMAN_REQUIRED",
            policy_enabled=policy_enabled,
            configured_tier=tier_cfg,
            detected_tier="protected",
            eligible=False,
            executed=False,
            reasons=("CHANGED_FILES_UNAVAILABLE",),
            repo=repo,
            pr_number=pr_number,
            expected_head_sha=exp_head,
            live_head_sha=live_head,
            aer_verdict=verdict,
            aer_identity=identity,
            timestamp=now_ts,
        )

    detected_tier = classify_change_tier(changed_files, file_statuses=file_statuses)
    if detected_tier == "protected":
        return AutoMergeDecision(
            status="HUMAN_REQUIRED",
            policy_enabled=policy_enabled,
            configured_tier=tier_cfg,
            detected_tier=detected_tier,
            eligible=False,
            executed=False,
            reasons=("PROTECTED_SURFACE_TOUCHED",),
            repo=repo,
            pr_number=pr_number,
            expected_head_sha=exp_head,
            live_head_sha=live_head,
            aer_verdict=verdict,
            aer_identity=identity,
            timestamp=now_ts,
        )

    if TIER_ORDER.get(detected_tier, 99) > TIER_ORDER[tier_cfg]:
        return AutoMergeDecision(
            status="HUMAN_REQUIRED",
            policy_enabled=policy_enabled,
            configured_tier=tier_cfg,
            detected_tier=detected_tier,
            eligible=False,
            executed=False,
            reasons=(f"TIER_EXCEEDS_POLICY:detected={detected_tier},allowed={tier_cfg}",),
            repo=repo,
            pr_number=pr_number,
            expected_head_sha=exp_head,
            live_head_sha=live_head,
            aer_verdict=verdict,
            aer_identity=identity,
            timestamp=now_ts,
        )

    # 4. Repository auto-merge & branch protection eligibility checks
    repo_blockers: list[str] = []
    if not isinstance(repo_info, Mapping):
        repo_blockers.append("REPO_METADATA_UNAVAILABLE")
    elif repo_info.get("allow_auto_merge") is not True:
        repo_blockers.append("REPO_AUTO_MERGE_DISABLED")

    has_active_protection = False
    has_required_checks = False
    # Prefer /repos/{repo}/rules/branches/{branch} (works with standard GITHUB_TOKEN contents:read)
    if branch_rules_status == 200 and isinstance(branch_rules, Sequence) and len(branch_rules) > 0:
        has_active_protection = True
        for rule in branch_rules:
            if isinstance(rule, Mapping) and rule.get("type") == "required_status_checks":
                params = rule.get("parameters") or {}
                checks = params.get("required_status_checks") or []
                if checks:
                    has_required_checks = True
    elif branch_protection_status == 200 and isinstance(branch_protection, Mapping):
        has_active_protection = True
        rsc = branch_protection.get("required_status_checks")
        if isinstance(rsc, Mapping):
            contexts = list(rsc.get("contexts") or []) + [
                c.get("context") for c in (rsc.get("checks") or []) if isinstance(c, Mapping) and c.get("context")
            ]
            if contexts:
                has_required_checks = True
    elif branch_protection_status == 403 or branch_rules_status == 403:
        repo_blockers.append("BRANCH_PROTECTION_FORBIDDEN_403")
    elif branch_protection_status == 404:
        # Check if active repository rulesets protect the default branch instead
        active_rulesets = [
            r for r in (rulesets or [])
            if isinstance(r, Mapping) and r.get("enforcement") == "active" and r.get("target") == "branch"
        ]
        if rulesets_status == 200 and active_rulesets:
            has_active_protection = True
            has_required_checks = True
        elif rulesets_status == 403:
            repo_blockers.append("RULESETS_FORBIDDEN_403")
        else:
            repo_blockers.append("BRANCH_NOT_PROTECTED_404")
    else:
        repo_blockers.append(f"BRANCH_PROTECTION_QUERY_FAILED:{branch_protection_status}")

    if has_active_protection and not has_required_checks:
        repo_blockers.append("NO_REQUIRED_CHECKS_CONFIGURED")

    if repo_blockers:
        return AutoMergeDecision(
            status="BLOCKED",
            policy_enabled=policy_enabled,
            configured_tier=tier_cfg,
            detected_tier=detected_tier,
            eligible=False,
            executed=False,
            reasons=tuple(repo_blockers),
            repo=repo,
            pr_number=pr_number,
            expected_head_sha=exp_head,
            live_head_sha=live_head,
            aer_verdict=verdict,
            aer_identity=identity,
            timestamp=now_ts,
        )

    return AutoMergeDecision(
        status="WOULD_ENABLE",
        policy_enabled=policy_enabled,
        configured_tier=tier_cfg,
        detected_tier=detected_tier,
        eligible=True,
        executed=False,
        reasons=("ELIGIBLE_FOR_GITHUB_NATIVE_AUTO_MERGE",),
        repo=repo,
        pr_number=pr_number,
        expected_head_sha=exp_head,
        live_head_sha=live_head,
        aer_verdict=verdict,
        aer_identity=identity,
        timestamp=now_ts,
    )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--event-name", default=os.environ.get("EVENT_NAME", ""))
    parser.add_argument("--policy-enabled", default=os.environ.get("AUTO_MERGE_ENABLED", "true"))
    parser.add_argument("--kill-switch", default=os.environ.get("AER_AUTO_MERGE_KILL_SWITCH", "false"))
    parser.add_argument("--tier", default=os.environ.get("AUTO_MERGE_TIER", "docs-deps-config"))
    parser.add_argument("--merge-method", default=os.environ.get("AUTO_MERGE_METHOD", "squash"))
    parser.add_argument("--repo", default=os.environ.get("GITHUB_REPOSITORY", ""))
    parser.add_argument("--pr-number", default=os.environ.get("PR_NUMBER", ""))
    parser.add_argument("--expected-head", default=os.environ.get("EXPECTED_HEAD", ""))
    parser.add_argument("--expected-base", default=os.environ.get("EXPECTED_BASE", ""))
    parser.add_argument("--aer-verdict", default=os.environ.get("AER_VERDICT", ""))
    parser.add_argument("--aer-identity", default=os.environ.get("AER_IDENTITY", ""))
    parser.add_argument("--reconcile-passed", default="true")
    parser.add_argument("--output", default="artifacts/shared/auto-merge-decision.json")
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args(argv)

    token = os.environ.get("GH_TOKEN") or os.environ.get("GITHUB_TOKEN") or ""
    api_base = os.environ.get("GITHUB_API_URL", "https://api.github.com")
    pr_num = int(args.pr_number) if str(args.pr_number).strip().isdigit() else None
    policy_enabled = str(args.policy_enabled).strip().lower() in ("true", "1", "yes")
    kill_switch = str(args.kill_switch).strip().lower() in ("true", "1", "yes")
    reconcile_passed = str(args.reconcile_passed).strip().lower() in ("true", "1", "yes")

    live_pr = None
    changed_files = None
    file_statuses = None
    repo_info = None
    bp_status = 0
    bp_data = None
    rs_status = 0
    rs_data = None
    br_status = 0
    br_data = None

    if args.event_name == "pull_request" and pr_num and args.repo and policy_enabled and not kill_switch:
        st, pr_payload = _gh_api_get(api_base, f"/repos/{args.repo}/pulls/{pr_num}", token)
        if st == 200 and isinstance(pr_payload, dict):
            live_pr = pr_payload
            target_branch = str((pr_payload.get("base") or {}).get("ref") or "main")
            fst, files_payload = _gh_api_get(api_base, f"/repos/{args.repo}/pulls/{pr_num}/files?per_page=100", token)
            if fst == 200 and isinstance(files_payload, list):
                changed_files = [str(f.get("filename") or "") for f in files_payload if isinstance(f, dict)]
                file_statuses = {
                    str(f.get("filename") or "").replace("\\", "/"): str(f.get("status") or "")
                    for f in files_payload
                    if isinstance(f, dict) and f.get("filename")
                }
            rst, repo_payload = _gh_api_get(api_base, f"/repos/{args.repo}", token)
            if rst == 200 and isinstance(repo_payload, dict):
                repo_info = repo_payload
            br_status, br_payload = _gh_api_get(
                api_base, f"/repos/{args.repo}/rules/branches/{target_branch}", token
            )
            if isinstance(br_payload, list):
                br_data = br_payload
            if not (br_status == 200 and br_data):
                bp_status, bp_data = _gh_api_get(
                    api_base, f"/repos/{args.repo}/branches/{target_branch}/protection", token
                )
                if bp_status == 404:
                    rs_status, rs_payload = _gh_api_get(api_base, f"/repos/{args.repo}/rulesets", token)
                    if isinstance(rs_payload, list):
                        rs_data = rs_payload

    decision = evaluate_auto_merge_gate(
        event_name=args.event_name,
        policy_enabled=policy_enabled,
        kill_switch_active=kill_switch,
        configured_tier=args.tier,
        repo=args.repo,
        pr_number=pr_num,
        expected_head_sha=args.expected_head,
        expected_base_sha=args.expected_base,
        aer_verdict=args.aer_verdict,
        aer_identity=args.aer_identity,
        reconcile_passed=reconcile_passed,
        live_pr=live_pr,
        changed_files=changed_files,
        file_statuses=file_statuses,
        repo_info=repo_info,
        branch_protection_status=bp_status,
        branch_protection=bp_data if isinstance(bp_data, dict) else None,
        rulesets_status=rs_status,
        rulesets=rs_data,
        branch_rules_status=br_status,
        branch_rules=br_data,
    )

    final_doc = decision.to_dict()
    if decision.eligible and not args.dry_run and pr_num:
        method_flag = "--squash"
        if args.merge_method == "merge":
            method_flag = "--merge"
        elif args.merge_method == "rebase":
            method_flag = "--rebase"
        cmd = [
            "gh",
            "pr",
            "merge",
            str(pr_num),
            "--repo",
            args.repo,
            "--auto",
            method_flag,
            "--match-head-commit",
            decision.expected_head_sha,
        ]
        proc = subprocess.run(cmd, capture_output=True, text=True, check=False)
        if proc.returncode == 0:
            final_doc["status"] = "AUTO_MERGE_ENABLED"
            final_doc["executed"] = True
        else:
            stderr = (proc.stderr or proc.stdout or "").strip()
            final_doc["status"] = "BLOCKED"
            final_doc["eligible"] = False
            final_doc["executed"] = False
            final_doc["reasons"] = list(final_doc["reasons"]) + [f"GH_AUTO_MERGE_ENABLE_FAILED:{stderr[:240]}"]

    out_path = Path(args.output)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(final_doc, indent=2, sort_keys=True) + "\n", encoding="utf-8")

    gh_out = os.environ.get("GITHUB_OUTPUT", "")
    if gh_out:
        with open(gh_out, "a", encoding="utf-8") as fh:
            fh.write(f"auto-merge-status={final_doc['status']}\n")
            fh.write(f"auto-merge-eligible={'true' if final_doc['eligible'] else 'false'}\n")

    summary_path = os.environ.get("GITHUB_STEP_SUMMARY", "")
    if summary_path:
        with open(summary_path, "a", encoding="utf-8") as fh:
            fh.write("\n### AER Trusted Auto-Merge Gate\n")
            fh.write(f"- **Policy Enabled**: `{final_doc['policyEnabled']}` (tier: `{final_doc['configuredTier']}`)\n")
            fh.write(f"- **Detected Change Tier**: `{final_doc['detectedTier']}`\n")
            fh.write(f"- **Status**: `{final_doc['status']}`\n")
            fh.write(f"- **Reasons**: `{', '.join(final_doc['reasons'])}`\n")

    print(
        f"AER_AUTO_MERGE_STATUS={final_doc['status']} "
        f"tier={final_doc['detectedTier']} reasons={','.join(final_doc['reasons'])}"
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
