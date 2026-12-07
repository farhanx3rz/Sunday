# Autonomy Integration (A1, A2, B1, B2 & PermissionBroker)

## 1. Decision Flow
```text
ActionProposal + Context
        │
        ▼
  PermissionBroker.check_tool()
   ├── 1. Registry allowlist & enabled flag
   ├── 2. User deny list & strict read_only guard
   ├── 3. PathSafetyGuard / BrowserNetworkGuard / Desktop & Vision guards
   ├── 4. Durable OfflineLock & operating_mode check
   ├── 5. A1 EarnedAutonomyLedger._evaluate_earned_autonomy(contract, ctx, account_id)
   │       ├── Kill switch (L0) -> blocks relaxation, requires approval
   │       └── L2/L3 -> may relax ONLY eligible non-destructive REVERSIBLE category tools
   └── 6. Hash-bound ApprovalStore verification (hmac.compare_digest + task_id/step_id scope)
```

## 2. Authoritative Invariants
- **Earned Autonomy Never Overrides Core Safety**: A1 `L2`/`L3` never bypasses `read_only`, `offline_lock`, disabled tools, `SideEffectClass.DESTRUCTIVE`, `SideEffectClass.EXTERNAL_MUTATING`, or `contract.requires_explicit_approval`.
- **Server-Derived Evidence Only**:
  - **A1 (`trust_ledger.py`)**: `NOT_VERIFIED` or skipped outcomes never increment streaks or graduate tiers. `POST /system/autonomy/reset` cannot elevate above `L1` (`403`), and `POST /system/autonomy/outcomes` rejects untrusted client submissions by default (`403`).
  - **B1 (`calibration.py`)**: `SUNDAY_PROVENANCE_SECRET` is required in production (no hardcoded fallback). Client `POST /system/calibration/observations` is rejected (`403`); only `canonical_outcome_event` observations train routing calibration.
  - **B2 (`shadow_mode.py`)**: Restricted to `files_mutation`, `directory_ops`, `code_patch`. Validates `base_dir` via `PathSafetyGuard`, blocks symlinks on copy and snapshot, re-validates `$last_output`/`$last_path` substitutions post-substitution, and enforces immutable actuals + `account_id` ownership.
  - **A2 (`execution_chain.py`)**: Scoped by `account_id` with indexed `correlation_id` and per-`(task_id, invocation_id, surface)` dedupe so multi-step PC worker calls are not mislabeled as retries.
