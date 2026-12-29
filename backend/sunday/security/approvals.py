"""Hash-bound proposal approval records, receipts, and durable store."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from enum import Enum
import hashlib
import hmac
import json
import secrets
import sqlite3
import threading
from typing import Any, Dict, List, Optional
from uuid import UUID, uuid4

from pydantic import BaseModel, Field
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session, sessionmaker

from sunday.cognition.schemas import compute_canonical_proposal_hash
from sunday.core.audit import sanitize_sensitive_payload
from sunday.tools.contracts import ToolError
import logging
logger = logging.getLogger(__name__)


def to_sync_db_url(url: str) -> str:
    """Convert an async SQLAlchemy URL to a synchronous driver URL."""
    if url.startswith("postgresql+asyncpg://"):
        return "postgresql+psycopg2://" + url[len("postgresql+asyncpg://") :]
    if url.startswith("sqlite+aiosqlite://"):
        return "sqlite://" + url[len("sqlite+aiosqlite://") :]
    return url


def compute_bound_proposal_hash(
    *,
    tool_id: str,
    tool_version: str,
    arguments: Optional[Dict[str, Any]],
    target_binding: Optional[str],
    account_id: str,
    execution_location: str,
) -> str:
    """Compute a strict SHA-256 hash binding tool identity, version, args, target, tenant, and location."""
    payload = {
        "tool_id": tool_id,
        "tool_version": tool_version,
        "arguments": arguments if arguments is not None else {},
        "target_binding": target_binding,
        "account_id": account_id,
        "execution_location": execution_location,
    }
    encoded = json.dumps(payload, sort_keys=True, separators=(",", ":"), default=str).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


class ApprovalStatus(str, Enum):
    PENDING = "pending"
    APPROVED = "approved"
    REJECTED = "rejected"
    REVOKED = "revoked"
    EXPIRED = "expired"
    CONSUMED = "consumed"
    INVALIDATED = "invalidated"


class ProposalApprovalRecord(BaseModel):
    approval_id: UUID = Field(default_factory=uuid4)
    task_id: UUID
    step_id: str
    account_id: str
    owner_id: str
    tool_id: str
    tool_version: str = "1"
    arguments: Dict[str, Any] = Field(default_factory=dict)
    target_binding: Optional[str] = None
    proposal_hash: str
    bound_hash: str
    status: ApprovalStatus = ApprovalStatus.PENDING
    reason: str = ""
    human_summary: Optional[str] = None
    reversible: Optional[bool] = None
    impact_preview: Optional[str] = None
    approved_by: Optional[str] = None
    approved_from_client: Optional[str] = None
    decided_at: Optional[datetime] = None
    expires_at: datetime = Field(default_factory=lambda: datetime.now(timezone.utc) + timedelta(minutes=15))
    one_time_use: bool = True
    consumed_at: Optional[datetime] = None
    approval_receipt: Optional[str] = None


def describe_proposal_for_human(
    tool_id: str,
    arguments: Optional[Dict[str, Any]] = None,
    target_binding: Optional[str] = None,
) -> Dict[str, Any]:
    """Generate plain-English human summary, reversibility flag, and impact preview for an approval proposal."""
    args = arguments or {}
    tid = str(tool_id or "").strip()
    target = str(target_binding or args.get("path") or args.get("url") or args.get("command") or "target")
    overwrite = bool(args.get("overwrite", False))

    if tid == "files.delete":
        summary = f"Permanently delete '{target}'"
        reversible = False
        impact = "Irreversible file removal"
    elif tid == "files.write":
        mode_desc = "overwrite" if overwrite else "write"
        summary = f"{'Overwrite' if overwrite else 'Write'} file '{target}'"
        reversible = not overwrite
        impact = f"Modifying '{target}' ({mode_desc}, {len(str(args.get('content', '')))} chars)"
    elif tid == "files.move":
        src = str(args.get("source_path") or args.get("source") or target)
        dst = str(args.get("destination_path") or args.get("destination") or args.get("dest") or "destination")
        summary = f"Move '{src}' to '{dst}' — {'overwrite' if overwrite else 'reversible, no overwrite'}"
        reversible = not overwrite
        impact = f"Relocates file path within approved root ({'replaces target' if overwrite else 'non-destructive move'})"
    elif tid == "system.run_command":
        cmd = str(args.get("command") or target)
        summary = f"Run shell command: {cmd}"
        reversible = False
        impact = "Local OS shell execution"
    else:
        summary = f"Execute {tid} on '{target}'"
        reversible = tid not in {"system.restricted_action"}
        impact = f"Tool '{tid}' bounded action"
    return {
        "human_summary": summary,
        "reversible": reversible,
        "overwrite": overwrite,
        "impact_preview": impact,
    }


def _aware(dt: Optional[datetime]) -> Optional[datetime]:
    if dt is None:
        return None
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt


def _naive_utc(dt: Optional[datetime]) -> Optional[datetime]:
    if dt is None:
        return None
    if dt.tzinfo is not None:
        return dt.astimezone(timezone.utc).replace(tzinfo=None)
    return dt


class ApprovalStore:
    """Thread-safe store for exact proposal-level approvals and scoped receipts.

    When ``sync_db_url`` is configured, records are durably persisted to the
    ``tool_approvals`` table so pending/approved/revoked/consumed states survive
    backend restarts.
    """

    DEFAULT_TTL = timedelta(minutes=15)

    def __init__(self, *, sync_db_url: Optional[str] = None) -> None:
        self._lock = threading.RLock()
        self._records: Dict[UUID, ProposalApprovalRecord] = {}
        self._receipt_index: Dict[str, UUID] = {}
        self._sync_engine = None
        self._sync_sessions: Optional[sessionmaker[Session]] = None
        if sync_db_url:
            sync_url = to_sync_db_url(sync_db_url)
            connect_args = {"timeout": 30.0} if sync_url.startswith("sqlite") else {}
            self._sync_engine = create_engine(sync_url, pool_pre_ping=True, connect_args=connect_args)
            if sync_url.startswith("sqlite"):
                from sqlalchemy import event

                @event.listens_for(self._sync_engine, "connect")
                def _set_sqlite_pragmas(dbapi_conn, _rec) -> None:
                    cur = dbapi_conn.cursor()
                    try:
                        cur.execute("PRAGMA busy_timeout = 5000")
                        cur.execute("PRAGMA journal_mode = WAL")
                    except (sqlite3.Error, OSError) as exc:
                        logger.warning("Failed to apply SQLite pragmas for approvals store: %s", exc)
                    finally:
                        cur.close()
            self._sync_sessions = sessionmaker(self._sync_engine, expire_on_commit=False)

    @staticmethod
    def _now() -> datetime:
        return datetime.now(timezone.utc)

    @staticmethod
    def _make_receipt(approval_id: UUID, bound_hash: str, actor: str) -> str:
        nonce = secrets.token_hex(32)
        raw = f"{approval_id}:{bound_hash}:{actor}:{nonce}".encode("utf-8")
        return f"rcpt_{hashlib.sha256(raw).hexdigest()}"

    @staticmethod
    def _row_to_record(row: Any) -> ProposalApprovalRecord:
        try:
            args = json.loads(row.arguments_json) if row.arguments_json else {}
        except (json.JSONDecodeError, TypeError, ValueError) as exc:
            logger.warning("Corrupt approval arguments JSON for %s: %s", getattr(row, "approval_id", "unknown"), exc)
            args = {}
        return ProposalApprovalRecord(
            approval_id=UUID(str(row.id)),
            task_id=UUID(str(row.task_id)),
            step_id=row.step_id,
            account_id=row.account_id,
            owner_id=row.owner_id,
            tool_id=row.tool_id,
            tool_version=row.tool_version,
            arguments=args,
            target_binding=row.target_binding,
            proposal_hash=row.proposal_hash,
            bound_hash=row.bound_hash,
            status=ApprovalStatus(row.status),
            reason=row.reason or "",
            approved_by=row.approved_by,
            approved_from_client=row.approved_from_client,
            decided_at=_aware(row.decided_at),
            expires_at=_aware(row.expires_at) or datetime.now(timezone.utc),
            one_time_use=bool(row.one_time_use),
            consumed_at=_aware(row.consumed_at),
            approval_receipt=row.approval_receipt,
        )

    def _persist_record(self, rec: ProposalApprovalRecord) -> None:
        if self._sync_sessions is None:
            return
        from sunday.db.models import ToolApproval

        with self._sync_sessions() as session, session.begin():
            row = session.get(ToolApproval, str(rec.approval_id))
            if row is None:
                row = ToolApproval(
                    id=str(rec.approval_id),
                    task_id=str(rec.task_id),
                    step_id=rec.step_id,
                    account_id=rec.account_id,
                    owner_id=rec.owner_id,
                    tool_id=rec.tool_id,
                    tool_version=rec.tool_version,
                    arguments_json=json.dumps(
                        sanitize_sensitive_payload(rec.arguments, tool_id=rec.tool_id),
                        sort_keys=True,
                        default=str,
                    ),
                    target_binding=rec.target_binding,
                    proposal_hash=rec.proposal_hash,
                    bound_hash=rec.bound_hash,
                    status=rec.status.value,
                    reason=rec.reason,
                    approved_by=rec.approved_by,
                    approved_from_client=rec.approved_from_client,
                    approval_receipt=rec.approval_receipt,
                    one_time_use=rec.one_time_use,
                    expires_at=_naive_utc(rec.expires_at),
                    decided_at=_naive_utc(rec.decided_at),
                    consumed_at=_naive_utc(rec.consumed_at),
                )
                session.add(row)
            else:
                row.status = rec.status.value
                row.reason = rec.reason
                row.approved_by = rec.approved_by
                row.approved_from_client = rec.approved_from_client
                row.approval_receipt = rec.approval_receipt
                row.decided_at = _naive_utc(rec.decided_at)
                row.consumed_at = _naive_utc(rec.consumed_at)

    def _load_record_by_id(self, approval_id: UUID) -> Optional[ProposalApprovalRecord]:
        if self._sync_sessions is None:
            return None
        from sunday.db.models import ToolApproval

        with self._sync_sessions() as session:
            row = session.get(ToolApproval, str(approval_id))
            if row is None:
                return None
            rec = self._row_to_record(row)
            self._records[rec.approval_id] = rec
            if rec.approval_receipt:
                self._receipt_index[rec.approval_receipt] = rec.approval_id
            return rec

    def _load_record_by_receipt(self, receipt: str) -> Optional[ProposalApprovalRecord]:
        if self._sync_sessions is None:
            return None
        from sunday.db.models import ToolApproval

        with self._sync_sessions() as session:
            row = session.scalar(select(ToolApproval).where(ToolApproval.approval_receipt == receipt))
            if row is None:
                return None
            rec = self._row_to_record(row)
            self._records[rec.approval_id] = rec
            self._receipt_index[receipt] = rec.approval_id
            return rec

    def create_pending(
        self,
        *,
        task_id: UUID,
        step_id: str,
        account_id: str,
        owner_id: str,
        tool_id: str,
        tool_version: str,
        arguments: Optional[Dict[str, Any]],
        target_binding: Optional[str],
        execution_location: str,
        reason: str = "Explicit user approval required",
        ttl: Optional[timedelta] = None,
        one_time_use: bool = True,
    ) -> ProposalApprovalRecord:
        proposal_hash = compute_canonical_proposal_hash(
            tool_id=tool_id,
            arguments=arguments,
            target_binding=target_binding,
        )
        bound_hash = compute_bound_proposal_hash(
            tool_id=tool_id,
            tool_version=tool_version,
            arguments=arguments,
            target_binding=target_binding,
            account_id=account_id,
            execution_location=execution_location,
        )
        with self._lock:
            for rec in self.list_for_task(task_id):
                if (
                    rec.step_id == step_id
                    and rec.bound_hash == bound_hash
                    and rec.status == ApprovalStatus.PENDING
                    and rec.expires_at > self._now()
                ):
                    return rec

            rec = ProposalApprovalRecord(
                task_id=task_id,
                step_id=step_id,
                account_id=account_id,
                owner_id=owner_id,
                tool_id=tool_id,
                tool_version=tool_version,
                arguments=dict(arguments or {}),
                target_binding=target_binding,
                proposal_hash=proposal_hash,
                bound_hash=bound_hash,
                status=ApprovalStatus.PENDING,
                reason=reason,
                expires_at=self._now() + (ttl or self.DEFAULT_TTL),
                one_time_use=one_time_use,
            )
            self._records[rec.approval_id] = rec
            self._persist_record(rec)
            return rec

    def get(self, approval_id: UUID) -> Optional[ProposalApprovalRecord]:
        with self._lock:
            rec = self._load_record_by_id(approval_id) if self._sync_sessions is not None else self._records.get(approval_id)
            if rec is None:
                rec = self._records.get(approval_id)
            if rec and rec.status == ApprovalStatus.PENDING and rec.expires_at <= self._now():
                rec.status = ApprovalStatus.EXPIRED
                self._persist_record(rec)
            return rec

    def get_by_receipt(self, receipt: str) -> Optional[ProposalApprovalRecord]:
        with self._lock:
            target_id = self._receipt_index.get(receipt)
            if target_id is not None:
                return self.get(target_id)
            rec = self._load_record_by_receipt(receipt)
            if rec and rec.status == ApprovalStatus.PENDING and rec.expires_at <= self._now():
                rec.status = ApprovalStatus.EXPIRED
                self._persist_record(rec)
            return rec

    def list_for_task(self, task_id: UUID) -> List[ProposalApprovalRecord]:
        with self._lock:
            if self._sync_sessions is not None:
                from sunday.db.models import ToolApproval

                with self._sync_sessions() as session:
                    rows = session.scalars(select(ToolApproval).where(ToolApproval.task_id == str(task_id))).all()
                    for row in rows:
                        rec = self._row_to_record(row)
                        self._records[rec.approval_id] = rec
                        if rec.approval_receipt:
                            self._receipt_index[rec.approval_receipt] = rec.approval_id

            out: List[ProposalApprovalRecord] = []
            for rec in self._records.values():
                if rec.task_id == task_id:
                    if rec.status == ApprovalStatus.PENDING and rec.expires_at <= self._now():
                        rec.status = ApprovalStatus.EXPIRED
                        self._persist_record(rec)
                    out.append(rec)
            return out

    def approve(
        self,
        approval_id: UUID,
        *,
        task_id: Optional[UUID] = None,
        actor: str = "user",
        client_id: str = "api",
    ) -> ProposalApprovalRecord:
        with self._lock:
            rec = self.get(approval_id)
            if rec is None or (task_id is not None and rec.task_id != task_id):
                raise KeyError(f"Approval record {approval_id} not found")
            if rec.expires_at <= self._now():
                rec.status = ApprovalStatus.EXPIRED
                self._persist_record(rec)
                raise ToolError("approval_required", "Approval request has expired")
            if rec.status != ApprovalStatus.PENDING:
                raise ToolError("permission_denied", f"Approval {approval_id} is '{rec.status.value}', cannot approve")

            from .receipt_binding import build_bound_receipt

            base_receipt = self._make_receipt(rec.approval_id, rec.bound_hash, actor)
            receipt = build_bound_receipt(base_receipt, tool_id=rec.tool_id, arguments=rec.arguments)
            rec.status = ApprovalStatus.APPROVED
            rec.approved_by = actor
            rec.approved_from_client = client_id
            rec.decided_at = self._now()
            rec.approval_receipt = receipt
            self._receipt_index[receipt] = rec.approval_id
            self._persist_record(rec)
            return rec

    def reject(
        self,
        approval_id: UUID,
        *,
        task_id: Optional[UUID] = None,
        actor: str = "user",
        reason: str = "Rejected by user",
    ) -> ProposalApprovalRecord:
        with self._lock:
            rec = self.get(approval_id)
            if rec is None or (task_id is not None and rec.task_id != task_id):
                raise KeyError(f"Approval record {approval_id} not found")
            if rec.status not in {ApprovalStatus.PENDING, ApprovalStatus.APPROVED}:
                raise ToolError("permission_denied", f"Approval {approval_id} is '{rec.status.value}', cannot reject")

            rec.status = ApprovalStatus.REJECTED
            rec.approved_by = actor
            rec.reason = reason
            rec.decided_at = self._now()
            self._persist_record(rec)
            return rec

    def revoke(
        self,
        approval_id: UUID,
        *,
        task_id: Optional[UUID] = None,
        actor: str = "user",
        reason: str = "Revoked by user",
    ) -> ProposalApprovalRecord:
        with self._lock:
            rec = self.get(approval_id)
            if rec is None or (task_id is not None and rec.task_id != task_id):
                raise KeyError(f"Approval record {approval_id} not found")
            if rec.status in {ApprovalStatus.CONSUMED, ApprovalStatus.INVALIDATED}:
                raise ToolError("permission_denied", f"Approval {approval_id} is '{rec.status.value}', cannot revoke")
            rec.status = ApprovalStatus.REVOKED
            rec.approved_by = actor
            rec.reason = reason
            rec.decided_at = self._now()
            self._persist_record(rec)
            return rec

    def verify_and_consume(
        self,
        *,
        approval_id: Optional[UUID] = None,
        approval_receipt: Optional[str] = None,
        tool_id: str,
        tool_version: str,
        arguments: Optional[Dict[str, Any]],
        target_binding: Optional[str],
        account_id: str,
        execution_location: str,
        task_id: Optional[UUID] = None,
        step_id: Optional[str] = None,
    ) -> ProposalApprovalRecord:
        """Recompute bound hash immediately before execution and consume one-time approval."""
        with self._lock:
            target_id = approval_id
            if target_id is None and approval_receipt:
                target_id = self._receipt_index.get(approval_receipt)

            rec = self.get(target_id) if target_id is not None else None
            if rec is None and approval_receipt:
                rec = self._load_record_by_receipt(approval_receipt)

            if rec is None:
                raise ToolError("approval_required", "Valid approval receipt or approval_id is required")

            if rec.account_id != account_id:
                raise ToolError("permission_denied", "Approval account scope mismatch")
            if task_id is not None and rec.task_id != task_id:
                raise ToolError("permission_denied", "Approval task scope mismatch")
            if step_id is not None and rec.step_id != str(step_id):
                raise ToolError("permission_denied", "Approval step scope mismatch")

            if approval_receipt and not hmac.compare_digest(str(rec.approval_receipt or ""), str(approval_receipt)):
                raise ToolError("permission_denied", "Approval receipt mismatch")

            if rec.status == ApprovalStatus.CONSUMED:
                raise ToolError("permission_denied", "One-time approval has already been consumed")
            if rec.status == ApprovalStatus.INVALIDATED:
                raise ToolError("proposal_hash_mismatch", "Approval was invalidated due to parameter mutation")
            if rec.status == ApprovalStatus.REVOKED:
                raise ToolError("permission_denied", f"Approval was revoked: {rec.reason}")
            if rec.status == ApprovalStatus.REJECTED:
                raise ToolError("permission_denied", f"Approval was rejected: {rec.reason}")
            if rec.expires_at <= self._now() or rec.status == ApprovalStatus.EXPIRED:
                rec.status = ApprovalStatus.EXPIRED
                self._persist_record(rec)
                raise ToolError("approval_required", "Approval has expired")
            if rec.status != ApprovalStatus.APPROVED:
                raise ToolError("approval_required", f"Approval status is '{rec.status.value}', expected 'approved'")

            current_bound = compute_bound_proposal_hash(
                tool_id=tool_id,
                tool_version=tool_version,
                arguments=arguments,
                target_binding=target_binding,
                account_id=account_id,
                execution_location=execution_location,
            )
            if not hmac.compare_digest(current_bound, str(rec.bound_hash or "")):
                rec.status = ApprovalStatus.INVALIDATED
                self._persist_record(rec)
                raise ToolError(
                    "proposal_hash_mismatch",
                    "Proposal parameters or target changed after approval; approval invalidated",
                    details={"expected_hash": rec.bound_hash, "actual_hash": current_bound},
                )

            if rec.one_time_use:
                rec.status = ApprovalStatus.CONSUMED
                rec.consumed_at = self._now()
                self._persist_record(rec)
            return rec
