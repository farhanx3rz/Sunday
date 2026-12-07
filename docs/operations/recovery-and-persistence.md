# Recovery, Persistence & Tenancy Runbook

## 1. Persistence Matrix

| Data Type | Authoritative Store | Tenant Scope | Durability | Transaction Boundary | Retention | Recovery Behavior | Safe to Reconstruct? |
|---|---|---|---|---|---|---|---|
| Tasks & Events | `SqlTaskStore` (`tasks`, `task_events`) in PostgreSQL/SQLite | `account_id`, `owner_id` | Durable SQL (`InMemoryTaskStore` forbidden in prod) | Optimistic `version` + atomic `save_with_event` | Indefinite | Interrupted `RUNNING`/`VERIFYING` tasks reconciled to `INTERRUPTED` on startup | No (authoritative) |
| Tool Invocations & Approvals | `ToolInvocation` & `tool_approvals` | `account_id`, `owner_id` | Durable SQL when SQL store enabled | DB transaction per reserve/finalize/consume | Indefinite | In-flight rows marked `reconciliation_required` on restart | No |
| Canonical Execution Events | `ExecutionEventRepository` (`sunday_execution_events.db` / `execution_events`) | `account_id`, `owner_id` | Durable SQLite WAL | Atomic per-event idempotent insert | 90 days (`prune_expired`) | Idempotent replay via `replay()` | Partially (from `ToolInvocation` if needed) |
| Skill Learning Stats | `SkillLearningLoop` (`sunday_skill_learning.db` / `skill_learning_stats`) | `(account_id, skill_id, skill_version)` | Durable SQLite WAL | `BEGIN IMMEDIATE` transaction | Indefinite | Loaded directly on startup | Yes (reconstructible from `execution_events`) |
| Coding Workspaces & Receipts | `CodingWorkspaceStore` (`sunday_coding_workspaces.db`) | `account_id` | Durable SQLite WAL | Atomic upsert per workspace/receipt | Until deleted | `reconcile_on_startup()` marks dead-PID `running` panes as `interrupted` | No (preserves `request_id` idempotency) |
| Autonomy A1/A2/B1/B2 | `autonomy_trust.db` (SQLite WAL) | `account_id` | Durable SQLite WAL | Per-operation SQLite commit + lock | Indefinite | Hash-chained ledgers verified on read | No (tamper-evident chain) |
| Security Lock State | `SecurityStateStore` (`sunday_security_state.json`) | Global host policy | Atomic file write | File replace | Persistent | Fail-closed `LOCKED` if corrupted | No |

## 2. Backup, Migrations & Startup Validation
- **Migrations**: Run `python -m alembic -c backend/sunday/db/alembic/alembic.ini upgrade head` (current head: `0014_remediation_evidence_and_tenancy`).
- **SQLite WAL Backups**: Use SQLite online backup (`sqlite3 .backup`) or checkpoint (`PRAGMA wal_checkpoint(TRUNCATE)`) before copying `.db` files so `-wal` and `-shm` frames are flushed.
- **Production Secrets**: `SUNDAY_ENV=production` requires `SUNDAY_SECRET_KEY`, `SUNDAY_DATABASE_URL`, `SUNDAY_TASK_STORE=sql`, and `SUNDAY_PROVENANCE_SECRET`.
- **Restart Recovery**: Interrupted coding panes are marked `interrupted` without blind relaunch; dirty Git worktrees are preserved unless `force_dirty=True` is explicitly approved.
