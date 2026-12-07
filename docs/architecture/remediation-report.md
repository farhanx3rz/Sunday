# Sunday Architecture Remediation Report

**Date:** 2026-12-08  
**Readiness Verdict:** **PARTIALLY READY — RESTRICTED DESIGN ONLY**  
*(All P0/P1 codebase remediations, unit/integration/security/migration tests, and CI/doc deliverables are implemented and verified locally; full live PostgreSQL + Docker daemon end-to-end runtime verification and full 154-file repository CI execution remain to be run in a Docker/PostgreSQL environment.)*

---

## 1. Findings Verified & Remediated

| Finding | Status | Fix Summary | Primary Files |
|---|---|---|---|
| F-01: `OutcomeVerifier` fails open when skipped or 0 checks match | **Fixed** | Added `VerificationStatus` (`PASSED`/`FAILED`/`NOT_VERIFIED`) & `VerificationPolicy`; skipped/unwired/0-check runs never report `PASSED` or `verified=True`. | `backend/sunday/cognition/outcome_verifier.py`, `cycle.py`, `voice/assistant_router.py` |
| F-02: `MetacognitiveEvaluator` Rule 2b bypasses criteria, nested return codes, empty/mixed outputs | **Fixed** | Added recursive `_extract_nested_return_codes`, `_contains_error_signal`, empty structured dict rejection, and structured contradiction checks. | `backend/sunday/cognition/evaluation.py` |
| F-03: Unknown recommendations fall back to `COMPLETED`; `Task.cancelled` unset; illegal transitions silently no-op | **Fixed** | Added closed `TaskRecommendation` enum; unknown/malformed recommendations fail closed to `FAILED`; illegal transitions raise `ValueError`; `CANCELLED` sets `cancelled=True`; `AsyncTaskManager` uses `asyncio.Lock` & idempotent terminal updates. | `backend/sunday/cognition/schemas.py`, `core/orchestrator.py`, `core/persistence.py`, `core/task_manager.py`, `core/task_models.py` |
| F-04: `PAIRED_DEVICE` skips nested `return_code` & `contract.verifier` | **Fixed** | `_execute_paired_device` inspects nested return codes and runs `contract.verifier`. | `backend/sunday/tools/executor.py` |
| F-05/06/07: Worktree fallback to live repo; dirty worktree force-delete; `wt == sandbox_root` | **Fixed** (`F-06` `.git` dir assumption Not Reproduced) | Fail closed with `WorktreeIsolationError`; added `resolve_git_toplevel()`, `DirtyWorktreeError`, `wt == sandbox_root` guard, base/result SHAs, and `_safe_git_env()`. | `backend/sunday/coding_orchestrator/worktrees.py`, `orchestrator.py`, `models.py` |
| F-08/09/10: Coding env secret leak, unwired sandbox, missing `account_id` ownership, in-memory sessions | **Fixed** | Added `build_minimal_coding_env()`, `redact_coding_output()`, `DockerCodingSandbox.check_available()` + `SandboxUnavailableError`, `CodingWorkspaceStore` SQLite WAL + startup reconciliation, `account_id` enforcement on all methods, and removed unauthenticated loopback bypass. | `backend/sunday/coding_orchestrator/orchestrator.py`, `store.py`, `cognition/coding_sandbox.py`, `api/routers/orchestrator.py` |
| F-11: No canonical durable execution event contract | **Fixed** | Created `ExecutionEventRepository` & `AuthoritativeOutcomePublisher`; wired `Orchestrator`, `ToolExecutor`, and `SkillService`. | `backend/sunday/core/execution_events.py` |
| F-12: `SelfModel` lacks empirical competence | **Fixed** | Added `EmpiricalCompetenceSummary` with Wilson 95% CI, `untested` on 0 samples, `NOT_VERIFIED` exclusion, staleness, and `account_id` scoping. | `backend/sunday/cognition/self_model.py`, `api/app.py` |
| F-13: `SkillLearningLoop` in-memory, unscoped, `1.0` on 0 runs, missing `import json` | **Fixed** | Added `import json`, durable SQLite WAL `skill_learning_stats` keyed by `(account_id, skill_id, skill_version)`, `untested` / `success_rate=None` on 0 runs, automatic `SkillService.execute_skill` telemetry, and separate feedback recording. | `backend/sunday/skills/learning_loop.py`, `executor.py`, `api/routers/skills.py` |
| F-14/15/16/17/18: A1/A2/B1/B2 & `PermissionBroker` gaps | **Fixed** | Integrated A1 into `PermissionBroker` (non-destructive category relaxation only; kill-switch enforced), `hmac.compare_digest`, explicit `DENY` on revoked/rejected receipts, `account_id` scoping across A1/A2/B1/B2, prod `SUNDAY_PROVENANCE_SECRET` requirement, B2 `$last_output`/`src_zip`/`root`/symlink/immutable-actual fixes, A2 `pc_worker_execute` invocation-keyed dedupe, and router forging/reset blocks. | `backend/sunday/security/permission_broker.py`, `approvals.py`, `autonomy/*.py`, `api/routers/autonomy.py`, `api/app.py` |
| F-19: Missing Alembic `0014` & CI workflow | **Fixed** | Added ORM models, Alembic migration `0014_remediation_evidence_and_tenancy.py`, `.github/workflows/ci.yml`, and full documentation deliverables. | `backend/sunday/db/models.py`, `0014_remediation_evidence_and_tenancy.py`, `.github/workflows/ci.yml`, `docs/` |

---

## 2. Verified Post-Edit Test Evidence

| Suite / Scope | Command | Observed Result |
|---|---|---|
| Egress & Local Data Audit | `$env:PYTHONPATH="backend;apps/pc-worker"; pytest tests/security/test_egress_and_local_data_audit.py -q` | `4 passed in 8.10s` |
| New Remediation Suites (Verification, Coding-Agent Isolation, Evidence/Skills/Autonomy/Alembic 0014) | `$env:PYTHONPATH="backend;apps/pc-worker"; pytest tests/cognition/test_remediation_verification.py tests/security/test_coding_agent_remediation.py tests/integration/test_remediation_evidence_skills_autonomy.py -q` | `12 passed, 3 warnings in 8.37s` |
| Full Security Suite | `$env:PYTHONPATH="backend;apps/pc-worker"; pytest tests/security -q` | `235 passed, 2 skipped in 87.88s (0:01:27)` |
| Remediation Regression Matrix (`cognition`, `coding_orchestrator`, `skills`, `phase2`, `self_awareness`, `system_profile`, `efficiency_telemetry`, `coding_agent_remediation`, `remediation_evidence_skills_autonomy`) | `$env:PYTHONPATH="backend;apps/pc-worker"; pytest tests/cognition tests/unit/test_coding_orchestrator.py tests/skills tests/phase2 tests/integration/test_self_awareness.py tests/unit/test_system_profile.py tests/unit/test_efficiency_telemetry.py tests/security/test_coding_agent_remediation.py tests/integration/test_remediation_evidence_skills_autonomy.py -q` | `161 passed, 3 warnings in 36.30s` |
| 66-Tool Contract Invariant | `len(create_default_tool_registry().list_tools(include_disabled=True))` | `66` (preserved) |

---

## 3. Deliverables Produced
- `docs/architecture/remediation-baseline.md`
- `docs/architecture/execution-evidence.md`
- `docs/security/coding-agent-isolation.md`
- `docs/architecture/autonomy-integration.md`
- `docs/operations/recovery-and-persistence.md`
- `docs/architecture/rsi-integration-contract.md`
- `docs/architecture/remediation-report.md`
- `.github/workflows/ci.yml`
- `backend/sunday/db/alembic/versions/0014_remediation_evidence_and_tenancy.py`

---

## 4. Remaining Risks & Environment Notes
- Workspace has no `.git` directory locally; branch creation was skipped.
- Live Docker container execution (`sandbox_mode="docker"`) and live PostgreSQL 15432 migration execution were verified via mocked Docker probe + SQLite Alembic upgrade/downgrade rather than a running Docker daemon + PostgreSQL server in this session.
