# AER Verify Action

Official GitHub Action for the compiled [AER Verify](https://github.com/aer-runtime/aer-runtime) standalone runtime. It downloads a pinned release binary, verifies its SHA-256 checksum, runs `aer accept` inside an isolated Docker sandbox (`--network none`), reconciles obligations fail-closed, and enforces the default trusted auto-merge policy.

> **Current Formal Release**: Action & Template `v0.2.6` · Runtime binary `v0.2.5` (see [`version-compatibility.json`](version-compatibility.json)).
> Do **not** pin to mutable branch refs (`@main`) or legacy releases (`v0.2.0`–`v0.2.4`).

## Choosing an Entry Point

AER Verify provides two official entry points within the same release — do not create custom deduplication scripts:

| Entry Point | When to Use | What It Does |
| :--- | :--- | :--- |
| **Basic Verification Entry** (`frank8ai/aer-verify-action@v0.2.6`) | Repositories whose normal CI and AER Verify do **not** run provably equivalent test commands/environments (e.g., different Python/Node versions, different test scopes, or `EXPLICIT_SCRIPT` defect-only contracts). | Runs `aer accept` directly in a single job without adding an extra shared-test job. |
| **Unified Single-DAG Dedup Entry** ([`templates/aer-unified-verify.yml`](templates/aer-unified-verify.yml)) | Repositories where normal CI and AER Verify execute a provably equivalent deterministic test group (same `group-id`, command, Docker image digest, and tree SHA). | Runs the shared test group **once** via `shared-run`, feeds attempt-scoped L1 evidence to `aer-differential`, and reconciles `CI` + `AER Verify` gates with default trusted auto-merge. |

> **Equivalence Rule**: When equivalence cannot be proved (different runtime version, test scope, or `independentExecutionRequired: true`), **keep those tests independent**. Never skip required tests to claim compute savings.

### 1. Basic Verification Entry (No Equivalent CI/AER Overlap)

```yaml
name: AER Verify
on:
  pull_request:
    branches: [main]

permissions:
  contents: read

jobs:
  verify:
    name: AER Verify
    runs-on: ubuntu-latest
    timeout-minutes: 30
    steps:
      - uses: actions/checkout@v4
        with:
          fetch-depth: 0
          persist-credentials: false

      - uses: frank8ai/aer-verify-action@v0.2.6
        with:
          version: 'v0.2.5'
          contract-path: '.aer/acceptance/default.yml'
          docker-image: 'python:3.12-slim'
```

### 2. Unified Single-DAG Dedup Entry (Equivalent CI/AER Tests)

Copy [`templates/aer-unified-verify.yml`](templates/aer-unified-verify.yml) into `.github/workflows/` and configure `group-id`, `test-command`, and `docker-image` to match the equivalent gate in `config/verification-manifest.json`:

- `frank8ai/aer-verify-action/shared-run@v0.2.6`: executes the shared deterministic test group **once** inside `--network none` Docker, computes authoritative Runtime identity (`aer compute-identity`), records real execution duration, and uploads attempt-scoped L1 evidence (`retention-days: 7`).
- `frank8ai/aer-verify-action@v0.2.6`: executes independent baseline/candidate differential acceptance (`aer accept --shared-evidence`) and reuses only matching candidate gates; falls back safely to independent execution on any identity mismatch, tamper, rerun attempt mismatch, or `force-full-ci` override.
- `frank8ai/aer-verify-action/gate@v0.2.6`: powers fail-closed `CI` and `AER Verify` gate jobs (`if: always()`), reconciles obligations via `aer reconcile-obligations`, emits real compute-cost metrics (`actualExecutions`, `legitimateReuses`, `fallbackCount`, `testDurationSeconds`, `runnerComputeSeconds`, `fullPrVerificationSeconds`), and evaluates the default trusted auto-merge policy.

## Reuse Levels & Freeze Policy

| Level | Scope | Current Status |
| :--- | :--- | :--- |
| **L1 (Same-Run Dedup)** | Reuses a matching candidate gate **within the same workflow run and attempt** (`runId` + `producerAttempt` + authoritative `identitySha256`). | **Default ON** in compatible unified workflows |
| **L2 (Cross-Commit Reuse)** | Reuses evidence across commits/runs. | **HOLD** (frozen by contract; must not be enabled ahead of policy) |
| **L3 (Predictive / Incremental Selection)** | Shadow selection experiments. | **SHADOW** (observe-only; never skips required gates) |

## Default Trusted Auto-Merge Policy & Eligibility

Product policy enables trusted auto-merge by **default (`ON`)** at the `docs-deps-config` tier, using GitHub's native Auto-Merge API (no second merge engine). Enabling the policy does **not** bypass GitHub protections — actual auto-merge executes only when **all** of the following hold:

1. `AER Verify` verdict is `PASS`, authoritative `aer-identity` is valid, obligation reconciliation passed, and live PR head/base SHAs match.
2. Changed files stay within the configured allowed tier (default `docs-deps-config`) and do **not** touch protected surfaces (`.github/workflows/**`, `.aer/**`, `config/verification-manifest.json`, verdict configs, etc.) or carry opt-out labels (`high-risk`, `do-not-merge`, `manual-review-required`, `aer:no-auto-merge`).
3. The GitHub repository has `allow_auto_merge: true` **and** active Branch Protection or Rulesets with Required Status Checks configured. Repositories lacking branch protection (including private repositories on GitHub Free plans) are reported as `BLOCKED` and never bypassed.

### Repository Configuration & Opt-Out / Emergency Stop

| Repository Variable / Label | Effect |
| :--- | :--- |
| `vars.AER_AUTO_MERGE_ENABLED = 'false'` | Disables auto-merge policy for the repository. |
| `vars.AER_AUTO_MERGE_KILL_SWITCH = 'true'` | Emergency stop — immediately halts auto-merge. |
| `vars.AER_AUTO_MERGE_TIER` | Sets allowed tier (`none`, `docs-deps-config`, `local-bugfix`, `maximum`). Default: `docs-deps-config`. |
| `vars.CI_DISABLE_REUSE = 'true'` or PR label `force-full-ci` | Disables L1 reuse and forces full independent candidate execution. |

## What the Result Means

| Status | Meaning |
| :--- | :--- |
| green (exit 0) | `aer accept` exited 0 **and** the evidence document binds to this exact base/candidate pair |
| red, exit 1 | the candidate was executed and a defect was reproduced or a regression occurred |
| red, exit 2 | inconclusive (`UNKNOWN`): crashed, failed schema validation, missing manifest, or mismatched commits; a human decides |

## Verifying the Binary (Integrity vs. Signature vs. Immutability)

- **Content integrity (verified at install time)**: `install_runtime.sh` / `action.yml` verifies `aer` against `SHA256SUMS` (strict `sha256sum -c`), matching `build_metadata.json`, `aer.sbom.json`, and `aer.provenance.json`.
- **Cryptographic signature / GitHub Attestation**: `aer.provenance.json` is an unsigned SLSA/in-toto JSON statement; formal Sigstore/GitHub Attestation signing is not yet attached to `v0.2.5` (an earlier tautological `aer.sigstore.json` check was removed).
- **Release immutability**: Check the repository's GitHub Release Immutability setting; availability depends on GitHub plan/repository visibility.

## Development

`validate_evidence.py` and `tests/test_evidence_admissibility.py` are mirrored from `aer-runtime/aer-runtime`. Keep them identical; only `ACTION_DIR` and the `aer accept` invocation literal differ.

```bash
python -m unittest discover -s tests -p "test_*.py"
```
