# Canonical Execution Evidence & Outcome Flow

## 1. Authoritative Data Flow
```text
ToolExecutor / SkillService / Orchestrator
        │
        ▼
  OutcomeVerifier (PASSED | FAILED | NOT_VERIFIED)
        │
        ▼
  AuthoritativeOutcomePublisher.publish(ExecutionEvent)
        ├──► ExecutionEventRepository (durable SQLite WAL / SQL `execution_events`, idempotent)
        └──► Downstream Consumers (ONLY after durable commit succeeds)
                ├── SelfModelGenerator (empirical competence & Wilson 95% CI)
                ├── SkillLearningLoop (account + skill + version stats)
                ├── A1 EarnedAutonomyLedger (verified outcomes only)
                └── B1 CalibratedCompetenceModel (canonical_outcome_event only)
```

## 2. Canonical Schema (`backend/sunday/core/execution_events.py`)
- **`ExecutionEvent`** (`schema_version = "1.0"`):
  - Identity & Tenancy: `event_id`, `account_id`, `owner_id`, `task_id`, `correlation_id`, `invocation_id`, `experiment_id`
  - Target & Runtime: `capability_id`, `tool_id`, `tool_version`, `model_provider`, `model_name`, `execution_mode`
  - Timing: `started_at`, `completed_at`, `duration_ms`
  - Outcome & Verification: `execution_status` (`ExecutionStatus`), `verification_status` (`VerificationStatus`: `passed | failed | not_verified`), `failure_category` (`FailureCategory`), `retry_count`, `approval_outcome`
  - Evidence & Source: `evidence_references` (secret-redacted), `source_component`, `created_at`
- **`UserFeedbackEvent`**: Stored separately in `user_feedback_events` and `skill_user_feedback`. User feedback never spoofs verified execution outcomes.

## 3. Idempotency, Retention & Observability
- `ExecutionEventRepository.append_idempotent()` deduplicates on `event_id` and `(source_component, invocation_id)`.
- Default retention is `90` days (`prune_expired()`).
- `get_observability()` exposes `total_stored`, `written_count`, `duplicate_count`, `failed_count`, and `replayed_count`.
- If durable persistence raises, `AuthoritativeOutcomePublisher.publish()` does **not** notify downstream trust/calibration consumers.
