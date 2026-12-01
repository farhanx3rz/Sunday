"""Memory lifecycle management and cloud-authoritative cross-device sync contracts.

Enforces:
1. Optimistic concurrency control (OCC) versioning on all updates.
2. Soft deletion (status='deleted') and active query filtering.
3. Expiration checks (expires_at) and periodic compaction.
4. Retention policy enforcement and permanent purge.
5. Cloud-authoritative verification of PC worker memory proposals.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
import logging
import re
from typing import Any, Dict, List, Optional, Sequence, Tuple, Union
from uuid import UUID

from pydantic import BaseModel, Field
from sqlalchemy import delete, select, update
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import Session

from sunday.memory.models import (
    MemoryAccessEvent,
    MemoryItem,
    MemoryStatus,
    MemoryType,
)
from sunday.memory.privacy import detect_sensitive_content, validate_sensitivity_transition

logger = logging.getLogger(__name__)

# Secret detection patterns to prevent credential leakage into durable memory
CREDENTIAL_PATTERNS = [
    re.compile(r"\bsk-ant-api03-[a-zA-Z0-9_\-]{20,}\b"),
    re.compile(r"\bAKIA[0-9A-Z]{16}\b"),
    re.compile(r"(?i)(?:api[\s_-]*key|access[\s_-]*token|secret[\s_-]*key|client[\s_-]*secret|pass[\s_-]*word|pass[\s_-]*wd|password|passwd|pwd)\s*(?::=|[:=])\s*(?:\"{1,3}|'{1,3})?([^\s,;'\"]{6,})(?:\"{1,3}|'{1,3})?"),
    re.compile(r"\bBearer\s+[a-zA-Z0-9_\-\.]{20,}\b", re.IGNORECASE),
    re.compile(r"\b(?:sk-[a-zA-Z0-9]{20,}|ghp_[a-zA-Z0-9]{36}|xox[baprs]-[a-zA-Z0-9]{10,})\b"),
]


class MemoryLifecycleError(Exception):
    """Base exception for memory lifecycle operations."""


class OptimisticConcurrencyError(MemoryLifecycleError):
    """Raised when an update fails due to a version mismatch (concurrent edit)."""

    def __init__(
        self,
        memory_id: str,
        expected_version: int,
        actual_version: Optional[int] = None,
    ) -> None:
        msg = (
            f"Concurrent modification on memory item '{memory_id}': "
            f"expected version {expected_version}, found {actual_version}"
        )
        super().__init__(msg)
        self.memory_id = memory_id
        self.expected_version = expected_version
        self.actual_version = actual_version


class MemoryNotFoundError(MemoryLifecycleError):
    """Raised when a targeted memory item does not exist within the tenant boundary."""


class MemoryProposalValidationError(MemoryLifecycleError):
    """Raised when a worker proposal fails policy, provenance, or security checks."""


class MemoryProposal(BaseModel):
    """Proposal envelope emitted by PC device workers via execution result evidence."""

    content: str = Field(..., min_length=1, max_length=100_000)
    memory_type: str = Field(default=MemoryType.SEMANTIC.value)
    confidence: float = Field(default=0.8, ge=0.0, le=1.0)
    importance: float = Field(default=0.5, ge=0.0, le=1.0)
    sensitivity: str = Field(default="internal")
    source_type: str = Field(default="pc_worker")
    source_id: Optional[str] = None
    device_id: Optional[UUID] = None
    task_id: Optional[UUID] = None
    metadata: Dict[str, Any] = Field(default_factory=dict)


class MemoryProposalValidationResult(BaseModel):
    """Result of cloud validation on a worker memory proposal."""

    accepted: bool
    proposal: MemoryProposal
    memory_item_id: Optional[str] = None
    rejection_reason: Optional[str] = None


class MemoryLifecyclePolicy(BaseModel):
    """Policy configurations governing memory lifecycles."""

    min_worker_confidence: float = 0.60
    default_retention_days: int = 30
    allow_worker_preferences: bool = False
    disallow_sensitive_worker_memories: bool = True


class MemoryLifecycleManager:
    """Cloud-authoritative lifecycle and sync coordinator."""

    def __init__(self, policy: Optional[MemoryLifecyclePolicy] = None) -> None:
        self.policy = policy or MemoryLifecyclePolicy()

    # ---------------------------------------------------------------------------
    # Synchronous Session Operations
    # ---------------------------------------------------------------------------

    def update_with_occ(
        self,
        session: Session,
        account_id: Union[UUID, str],
        owner_id: Union[UUID, str],
        memory_id: Union[UUID, str],
        expected_version: int,
        content: Optional[str] = None,
        confidence: Optional[float] = None,
        importance: Optional[float] = None,
        sensitivity: Optional[str] = None,
        expires_at: Optional[datetime] = None,
    ) -> MemoryItem:
        """Update a memory item enforcing optimistic concurrency control (sync)."""
        acc_str = str(account_id)
        own_str = str(owner_id)
        mid_str = str(memory_id)

        if sensitivity is not None:
            current_sens = session.scalar(
                select(MemoryItem.sensitivity).where(
                    MemoryItem.id == mid_str,
                    MemoryItem.account_id == acc_str,
                    MemoryItem.owner_id == own_str,
                )
            )
            if current_sens is None:
                raise MemoryNotFoundError(f"Memory item '{mid_str}' not found in scoped boundary")
            validate_sensitivity_transition(current_sens, sensitivity)

        vals: Dict[str, Any] = {
            "version": expected_version + 1,
            "updated_at": datetime.now(timezone.utc).replace(tzinfo=None),
        }
        if content is not None:
            vals["content"] = content
        if confidence is not None:
            vals["confidence"] = confidence
        if importance is not None:
            vals["importance"] = importance
        if sensitivity is not None:
            vals["sensitivity"] = sensitivity
        if expires_at is not None:
            vals["expires_at"] = expires_at.astimezone(timezone.utc).replace(tzinfo=None) if expires_at.tzinfo is not None else expires_at

        stmt = (
            update(MemoryItem)
            .where(
                MemoryItem.id == mid_str,
                MemoryItem.account_id == acc_str,
                MemoryItem.owner_id == own_str,
                MemoryItem.version == expected_version,
            )
            .values(**vals)
        )
        res = session.execute(stmt)

        if res.rowcount == 0:
            existing_ver = session.scalar(
                select(MemoryItem.version).where(
                    MemoryItem.id == mid_str,
                    MemoryItem.account_id == acc_str,
                    MemoryItem.owner_id == own_str,
                )
            )
            if existing_ver is not None:
                raise OptimisticConcurrencyError(mid_str, expected_version, existing_ver)
            raise MemoryNotFoundError(f"Memory item '{mid_str}' not found in scoped boundary")

        get_stmt = select(MemoryItem).where(
            MemoryItem.id == mid_str,
            MemoryItem.account_id == acc_str,
            MemoryItem.owner_id == own_str,
        )
        return session.execute(get_stmt).scalars().one()

    def soft_delete(
        self,
        session: Session,
        account_id: Union[UUID, str],
        owner_id: Union[UUID, str],
        memory_id: Union[UUID, str],
        expected_version: Optional[int] = None,
    ) -> MemoryItem:
        """Soft-delete a memory item (sets status='deleted') (sync)."""
        acc_str = str(account_id)
        own_str = str(owner_id)
        mid_str = str(memory_id)

        where_clauses = [
            MemoryItem.id == mid_str,
            MemoryItem.account_id == acc_str,
            MemoryItem.owner_id == own_str,
        ]
        if expected_version is not None:
            where_clauses.append(MemoryItem.version == expected_version)
            new_version = expected_version + 1
        else:
            new_version = MemoryItem.version + 1

        stmt = (
            update(MemoryItem)
            .where(*where_clauses)
            .values(
                status=MemoryStatus.DELETED.value,
                version=new_version,
                updated_at=datetime.now(timezone.utc).replace(tzinfo=None),
            )
        )
        res = session.execute(stmt)

        if res.rowcount == 0:
            existing_ver = session.scalar(
                select(MemoryItem.version).where(
                    MemoryItem.id == mid_str,
                    MemoryItem.account_id == acc_str,
                    MemoryItem.owner_id == own_str,
                )
            )
            if existing_ver is not None and expected_version is not None:
                raise OptimisticConcurrencyError(mid_str, expected_version, existing_ver)
            raise MemoryNotFoundError(f"Memory item '{mid_str}' not found in scoped boundary")

        get_stmt = select(MemoryItem).where(
            MemoryItem.id == mid_str,
            MemoryItem.account_id == acc_str,
            MemoryItem.owner_id == own_str,
        )
        return session.execute(get_stmt).scalars().one()

    def restore(
        self,
        session: Session,
        account_id: Union[UUID, str],
        owner_id: Union[UUID, str],
        memory_id: Union[UUID, str],
        expected_version: Optional[int] = None,
    ) -> MemoryItem:
        """Restore a soft-deleted memory item to active status (sync)."""
        acc_str = str(account_id)
        own_str = str(owner_id)
        mid_str = str(memory_id)

        where_clauses = [
            MemoryItem.id == mid_str,
            MemoryItem.account_id == acc_str,
            MemoryItem.owner_id == own_str,
        ]
        if expected_version is not None:
            where_clauses.append(MemoryItem.version == expected_version)
            new_version = expected_version + 1
        else:
            new_version = MemoryItem.version + 1

        stmt = (
            update(MemoryItem)
            .where(*where_clauses)
            .values(
                status=MemoryStatus.ACTIVE.value,
                version=new_version,
                updated_at=datetime.now(timezone.utc).replace(tzinfo=None),
            )
        )
        res = session.execute(stmt)

        if res.rowcount == 0:
            existing_ver = session.scalar(
                select(MemoryItem.version).where(
                    MemoryItem.id == mid_str,
                    MemoryItem.account_id == acc_str,
                    MemoryItem.owner_id == own_str,
                )
            )
            if existing_ver is not None and expected_version is not None:
                raise OptimisticConcurrencyError(mid_str, expected_version, existing_ver)
            raise MemoryNotFoundError(f"Memory item '{mid_str}' not found in scoped boundary")

        get_stmt = select(MemoryItem).where(
            MemoryItem.id == mid_str,
            MemoryItem.account_id == acc_str,
            MemoryItem.owner_id == own_str,
        )
        return session.execute(get_stmt).scalars().one()

    def expire_stale_memories(
        self,
        session: Session,
        account_id: Union[UUID, str],
        owner_id: Union[UUID, str],
        as_of: Optional[datetime] = None,
    ) -> int:
        """Sweep expired memories (expires_at <= as_of) and mark them deleted (sync)."""
        if as_of is not None:
            now = as_of.astimezone(timezone.utc).replace(tzinfo=None) if as_of.tzinfo is not None else as_of
        else:
            now = datetime.now(timezone.utc).replace(tzinfo=None)
        stmt = (
            update(MemoryItem)
            .where(
                MemoryItem.account_id == str(account_id),
                MemoryItem.owner_id == str(owner_id),
                MemoryItem.status == MemoryStatus.ACTIVE.value,
                MemoryItem.expires_at.is_not(None),
                MemoryItem.expires_at <= now,
            )
            .values(
                status=MemoryStatus.DELETED.value,
                version=MemoryItem.version + 1,
                updated_at=now,
            )
        )
        res = session.execute(stmt)
        return res.rowcount

    def purge_deleted_and_expired(
        self,
        session: Session,
        account_id: Union[UUID, str],
        owner_id: Union[UUID, str],
        retention_days: Optional[int] = None,
    ) -> int:
        """Permanently delete soft-deleted memories older than retention window (sync)."""
        days = retention_days if retention_days is not None else self.policy.default_retention_days
        cutoff = datetime.now(timezone.utc).replace(tzinfo=None) - timedelta(days=days)

        stmt = delete(MemoryItem).where(
            MemoryItem.account_id == str(account_id),
            MemoryItem.owner_id == str(owner_id),
            MemoryItem.status == MemoryStatus.DELETED.value,
            MemoryItem.updated_at <= cutoff,
        )
        res = session.execute(stmt)
        return res.rowcount

    def hard_delete(
        self,
        session: Session,
        account_id: Union[UUID, str],
        owner_id: Union[UUID, str],
        memory_id: Union[UUID, str],
    ) -> bool:
        """Immediately and permanently remove a single memory item (sync)."""
        stmt = delete(MemoryItem).where(
            MemoryItem.id == str(memory_id),
            MemoryItem.account_id == str(account_id),
            MemoryItem.owner_id == str(owner_id),
        )
        res = session.execute(stmt)
        return res.rowcount > 0

    # ---------------------------------------------------------------------------
    # Asynchronous Session Operations
    # ---------------------------------------------------------------------------

    async def aupdate_with_occ(
        self,
        session: AsyncSession,
        account_id: Union[UUID, str],
        owner_id: Union[UUID, str],
        memory_id: Union[UUID, str],
        expected_version: int,
        content: Optional[str] = None,
        confidence: Optional[float] = None,
        importance: Optional[float] = None,
        sensitivity: Optional[str] = None,
        expires_at: Optional[datetime] = None,
    ) -> MemoryItem:
        """Update a memory item enforcing optimistic concurrency control (async)."""
        acc_str = str(account_id)
        own_str = str(owner_id)
        mid_str = str(memory_id)

        if sensitivity is not None:
            current_sens = await session.scalar(
                select(MemoryItem.sensitivity).where(
                    MemoryItem.id == mid_str,
                    MemoryItem.account_id == acc_str,
                    MemoryItem.owner_id == own_str,
                )
            )
            if current_sens is None:
                raise MemoryNotFoundError(f"Memory item '{mid_str}' not found in scoped boundary")
            validate_sensitivity_transition(current_sens, sensitivity)

        vals: Dict[str, Any] = {
            "version": expected_version + 1,
            "updated_at": datetime.now(timezone.utc).replace(tzinfo=None),
        }
        if content is not None:
            vals["content"] = content
        if confidence is not None:
            vals["confidence"] = confidence
        if importance is not None:
            vals["importance"] = importance
        if sensitivity is not None:
            vals["sensitivity"] = sensitivity
        if expires_at is not None:
            vals["expires_at"] = expires_at.astimezone(timezone.utc).replace(tzinfo=None) if expires_at.tzinfo is not None else expires_at

        stmt = (
            update(MemoryItem)
            .where(
                MemoryItem.id == mid_str,
                MemoryItem.account_id == acc_str,
                MemoryItem.owner_id == own_str,
                MemoryItem.version == expected_version,
            )
            .values(**vals)
        )
        res = await session.execute(stmt)

        if res.rowcount == 0:
            existing_ver = await session.scalar(
                select(MemoryItem.version).where(
                    MemoryItem.id == mid_str,
                    MemoryItem.account_id == acc_str,
                    MemoryItem.owner_id == own_str,
                )
            )
            if existing_ver is not None:
                raise OptimisticConcurrencyError(mid_str, expected_version, existing_ver)
            raise MemoryNotFoundError(f"Memory item '{mid_str}' not found in scoped boundary")

        get_stmt = select(MemoryItem).where(
            MemoryItem.id == mid_str,
            MemoryItem.account_id == acc_str,
            MemoryItem.owner_id == own_str,
        )
        return (await session.execute(get_stmt)).scalars().one()

    async def asoft_delete(
        self,
        session: AsyncSession,
        account_id: Union[UUID, str],
        owner_id: Union[UUID, str],
        memory_id: Union[UUID, str],
        expected_version: Optional[int] = None,
    ) -> MemoryItem:
        """Soft-delete a memory item (sets status='deleted') (async)."""
        acc_str = str(account_id)
        own_str = str(owner_id)
        mid_str = str(memory_id)

        where_clauses = [
            MemoryItem.id == mid_str,
            MemoryItem.account_id == acc_str,
            MemoryItem.owner_id == own_str,
        ]
        if expected_version is not None:
            where_clauses.append(MemoryItem.version == expected_version)
            new_version = expected_version + 1
        else:
            new_version = MemoryItem.version + 1

        stmt = (
            update(MemoryItem)
            .where(*where_clauses)
            .values(
                status=MemoryStatus.DELETED.value,
                version=new_version,
                updated_at=datetime.now(timezone.utc).replace(tzinfo=None),
            )
        )
        res = await session.execute(stmt)

        if res.rowcount == 0:
            existing_ver = await session.scalar(
                select(MemoryItem.version).where(
                    MemoryItem.id == mid_str,
                    MemoryItem.account_id == acc_str,
                    MemoryItem.owner_id == own_str,
                )
            )
            if existing_ver is not None and expected_version is not None:
                raise OptimisticConcurrencyError(mid_str, expected_version, existing_ver)
            raise MemoryNotFoundError(f"Memory item '{mid_str}' not found in scoped boundary")

        get_stmt = select(MemoryItem).where(
            MemoryItem.id == mid_str,
            MemoryItem.account_id == acc_str,
            MemoryItem.owner_id == own_str,
        )
        return (await session.execute(get_stmt)).scalars().one()

    async def arestore(
        self,
        session: AsyncSession,
        account_id: Union[UUID, str],
        owner_id: Union[UUID, str],
        memory_id: Union[UUID, str],
        expected_version: Optional[int] = None,
    ) -> MemoryItem:
        """Restore a soft-deleted memory item to active status (async)."""
        acc_str = str(account_id)
        own_str = str(owner_id)
        mid_str = str(memory_id)

        where_clauses = [
            MemoryItem.id == mid_str,
            MemoryItem.account_id == acc_str,
            MemoryItem.owner_id == own_str,
        ]
        if expected_version is not None:
            where_clauses.append(MemoryItem.version == expected_version)
            new_version = expected_version + 1
        else:
            new_version = MemoryItem.version + 1

        stmt = (
            update(MemoryItem)
            .where(*where_clauses)
            .values(
                status=MemoryStatus.ACTIVE.value,
                version=new_version,
                updated_at=datetime.now(timezone.utc).replace(tzinfo=None),
            )
        )
        res = await session.execute(stmt)

        if res.rowcount == 0:
            existing_ver = await session.scalar(
                select(MemoryItem.version).where(
                    MemoryItem.id == mid_str,
                    MemoryItem.account_id == acc_str,
                    MemoryItem.owner_id == own_str,
                )
            )
            if existing_ver is not None and expected_version is not None:
                raise OptimisticConcurrencyError(mid_str, expected_version, existing_ver)
            raise MemoryNotFoundError(f"Memory item '{mid_str}' not found in scoped boundary")

        get_stmt = select(MemoryItem).where(
            MemoryItem.id == mid_str,
            MemoryItem.account_id == acc_str,
            MemoryItem.owner_id == own_str,
        )
        return (await session.execute(get_stmt)).scalars().one()

    async def aexpire_stale_memories(
        self,
        session: AsyncSession,
        account_id: Union[UUID, str],
        owner_id: Union[UUID, str],
        as_of: Optional[datetime] = None,
    ) -> int:
        """Sweep expired memories (expires_at <= as_of) and mark them deleted (async)."""
        if as_of is not None:
            now = as_of.astimezone(timezone.utc).replace(tzinfo=None) if as_of.tzinfo is not None else as_of
        else:
            now = datetime.now(timezone.utc).replace(tzinfo=None)
        stmt = (
            update(MemoryItem)
            .where(
                MemoryItem.account_id == str(account_id),
                MemoryItem.owner_id == str(owner_id),
                MemoryItem.status == MemoryStatus.ACTIVE.value,
                MemoryItem.expires_at.is_not(None),
                MemoryItem.expires_at <= now,
            )
            .values(
                status=MemoryStatus.DELETED.value,
                version=MemoryItem.version + 1,
                updated_at=now,
            )
        )
        res = await session.execute(stmt)
        return res.rowcount

    async def apurge_deleted_and_expired(
        self,
        session: AsyncSession,
        account_id: Union[UUID, str],
        owner_id: Union[UUID, str],
        retention_days: Optional[int] = None,
    ) -> int:
        """Permanently delete soft-deleted memories older than retention window (async)."""
        days = retention_days if retention_days is not None else self.policy.default_retention_days
        cutoff = datetime.now(timezone.utc).replace(tzinfo=None) - timedelta(days=days)

        stmt = delete(MemoryItem).where(
            MemoryItem.account_id == str(account_id),
            MemoryItem.owner_id == str(owner_id),
            MemoryItem.status == MemoryStatus.DELETED.value,
            MemoryItem.updated_at <= cutoff,
        )
        res = await session.execute(stmt)
        return res.rowcount

    async def ahard_delete(
        self,
        session: AsyncSession,
        account_id: Union[UUID, str],
        owner_id: Union[UUID, str],
        memory_id: Union[UUID, str],
    ) -> bool:
        """Immediately and permanently remove a single memory item (async)."""
        stmt = delete(MemoryItem).where(
            MemoryItem.id == str(memory_id),
            MemoryItem.account_id == str(account_id),
            MemoryItem.owner_id == str(owner_id),
        )
        res = await session.execute(stmt)
        return res.rowcount > 0

    # ---------------------------------------------------------------------------
    # Worker Proposal Policy Verification (Cloud-Authoritative Sync)
    # ---------------------------------------------------------------------------

    def validate_worker_proposal(
        self,
        account_id: Union[UUID, str],
        owner_id: Union[UUID, str],
        proposal: MemoryProposal,
        authenticated_device_id: Optional[UUID] = None,
    ) -> Tuple[bool, Optional[str]]:
        """Validate PC worker memory proposal against cloud authority policies."""
        # 1. Device binding check
        if authenticated_device_id and proposal.device_id and proposal.device_id != authenticated_device_id:
            return False, "Device ID in proposal does not match authenticated worker device"

        # 2. Confidence threshold
        if proposal.confidence < self.policy.min_worker_confidence:
            return (
                False,
                f"Proposal confidence {proposal.confidence:.2f} is below threshold {self.policy.min_worker_confidence:.2f}",
            )

        # 3. Preference protection
        if str(proposal.memory_type).strip().lower() == MemoryType.PREFERENCE.value and not self.policy.allow_worker_preferences:
            return False, "PC workers are not permitted to mutate user preferences directly"

        # 4. Sensitive memory protection
        if self.policy.disallow_sensitive_worker_memories and str(proposal.sensitivity).strip().lower() in {"sensitive", "private"}:
            return False, f"PC worker memory proposal contains restricted sensitivity '{proposal.sensitivity}'"

        # 5. Secret / Credential scanner
        if detect_sensitive_content(proposal.content):
            return False, "Proposal rejected: contains prospective credentials, API keys, or private tokens"

        for pattern in CREDENTIAL_PATTERNS:
            if pattern.search(proposal.content):
                return False, "Proposal rejected: contains prospective credentials, API keys, or private tokens"

        return True, None

    def ingest_worker_proposal(
        self,
        session: Session,
        account_id: Union[UUID, str],
        owner_id: Union[UUID, str],
        proposal: MemoryProposal,
        authenticated_device_id: Optional[UUID] = None,
    ) -> MemoryProposalValidationResult:
        """Validate and commit a worker proposal into the authoritative database (sync)."""
        valid, reason = self.validate_worker_proposal(
            account_id, owner_id, proposal, authenticated_device_id
        )
        if not valid:
            return MemoryProposalValidationResult(
                accepted=False,
                proposal=proposal,
                rejection_reason=reason,
            )

        acc_str = str(account_id)
        own_str = str(owner_id)

        item = MemoryItem(
            account_id=acc_str,
            owner_id=own_str,
            memory_type=proposal.memory_type,
            content=proposal.content,
            confidence=proposal.confidence,
            importance=proposal.importance,
            sensitivity=proposal.sensitivity,
            source_type=proposal.source_type,
            source_id=proposal.source_id or (str(proposal.device_id) if proposal.device_id else None),
            status=MemoryStatus.ACTIVE.value,
            version=1,
        )
        session.add(item)
        session.flush()

        event = MemoryAccessEvent(
            memory_id=item.id,
            task_id=str(proposal.task_id) if proposal.task_id else None,
            access_purpose="worker_proposal_ingest",
        )
        session.add(event)
        session.flush()

        return MemoryProposalValidationResult(
            accepted=True,
            proposal=proposal,
            memory_item_id=item.id,
        )

    async def aingest_worker_proposal(
        self,
        session: AsyncSession,
        account_id: Union[UUID, str],
        owner_id: Union[UUID, str],
        proposal: MemoryProposal,
        authenticated_device_id: Optional[UUID] = None,
    ) -> MemoryProposalValidationResult:
        """Validate and commit a worker proposal into the authoritative database (async)."""
        valid, reason = self.validate_worker_proposal(
            account_id, owner_id, proposal, authenticated_device_id
        )
        if not valid:
            return MemoryProposalValidationResult(
                accepted=False,
                proposal=proposal,
                rejection_reason=reason,
            )

        acc_str = str(account_id)
        own_str = str(owner_id)

        item = MemoryItem(
            account_id=acc_str,
            owner_id=own_str,
            memory_type=proposal.memory_type,
            content=proposal.content,
            confidence=proposal.confidence,
            importance=proposal.importance,
            sensitivity=proposal.sensitivity,
            source_type=proposal.source_type,
            source_id=proposal.source_id or (str(proposal.device_id) if proposal.device_id else None),
            status=MemoryStatus.ACTIVE.value,
            version=1,
        )
        session.add(item)
        await session.flush()

        event = MemoryAccessEvent(
            memory_id=item.id,
            task_id=str(proposal.task_id) if proposal.task_id else None,
            access_purpose="worker_proposal_ingest",
        )
        session.add(event)
        await session.flush()

        return MemoryProposalValidationResult(
            accepted=True,
            proposal=proposal,
            memory_item_id=item.id,
        )
