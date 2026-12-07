# Future Recursive Self-Improvement (RSI) Integration Contract

> **Status:** Interface & Contract Specification Only. Autonomous self-modification, auto-deployment, and model-weight training are **not** enabled.

## 1. Governed Coordinator Lifecycle
A future RSI Coordinator may consume the remediated interfaces in this exact sequence:
1. Read empirical capability competence from `SelfModelGenerator` (`CapabilityStateSummary.competence`).
2. Query verified execution events and failure clusters from `ExecutionEventRepository.query(account_id=...)`.
3. Propose an improvement with an explicit, falsifiable hypothesis (`ExperimentRecord`).
4. Create an isolated Git worktree via `CodingWorkspaceOrchestrator.create_workspace(..., use_worktrees=True)`.
5. Dispatch a coding agent inside the container sandbox (`sandbox_mode="docker"`) through `CodingWorkspaceOrchestrator.dispatch(...)`.
6. Execute project tests AND held-out evaluation benchmarks independently (never evaluating only on tests generated alongside the patch).
7. Compare candidate metrics against the recorded baseline under identical model/mode/environment conditions.
8. Generate a tamper-evident evaluation report referencing canonical `ExecutionEvent` IDs.
9. Request explicit human approval (`ApprovalStore` / `PermissionBroker`) before any promotion.
10. Promote/deploy only via a separate governed release pipeline.
11. Monitor post-promotion `ExecutionEvent` streams and `SelfModel` competence.
12. Trigger automatic rollback / kill-switch (`EarnedAutonomyLedger.kill_switch`) if regression thresholds are crossed.

## 2. Canonical Experiment Record Contract
Every future RSI experiment must persist a durable record containing:
- `experiment_id`: Unique UUID/identifier.
- `account_id`, `repository_id`: Strict tenant and repository binding.
- `parent_task_id`, `proposal_id`: Provenance link to triggering failure cluster.
- `hypothesis`: Measurable expected improvement (e.g., latency, pass rate, failure category reduction).
- `target_capability_id`: Target `CapabilitySpec.id`.
- `baseline_commit_sha`, `benchmark_version`: Authoritative baseline reference.
- `candidate_commit_sha`: Resulting worktree commit SHA.
- `coding_agent_cli`, `model_provider`, `model_name`: Execution identifiers.
- `sandbox_config`: Exact container/isolation parameters used.
- `changed_files_manifest`: List of modified paths + SHA-256 digests.
- `test_results`, `held_out_benchmark_results`: Structured pass/fail counts and metrics.
- `security_scan_results`: Static/secret/policy scan outcome.
- `reviewer_verdict`: Independent review result.
- `approval_record_id`: Human approval receipt ID (required for promotion).
- `promotion_status`: `proposed | evaluated | approved | promoted | rejected | rolled_back`.
- `rollback_commit_sha`: Revert target.
- `started_at`, `completed_at`: UTC timestamps.
