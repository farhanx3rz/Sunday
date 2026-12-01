"""Account-scoped SQL repository for Phase 9 declarative skills."""

from __future__ import annotations

from datetime import datetime, timezone
import json
from typing import Any, Dict, List, Optional
import uuid

from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from sunday.db.models import Skill
from sunday.skills.models import (
    SkillDefinition,
    SkillLifecycleState,
    SkillRecord,
    SkillSource,
    SkillSummary,
    SkillTrustState,
)


def _utcnow_naive() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


def _to_record(row: Skill) -> SkillRecord:
    definition = SkillDefinition.model_validate_json(row.definition_json)
    return SkillRecord(
        id=str(row.id),
        account_id=str(row.account_id),
        owner_id=str(row.owner_id),
        skill_id=row.skill_id,
        version=row.version,
        name=row.name,
        description=row.description,
        source=SkillSource(row.source),
        trust_state=SkillTrustState(row.trust_state),
        lifecycle_state=SkillLifecycleState(row.lifecycle_state),
        definition=definition,
        integrity_hash=row.integrity_hash,
        enabled=bool(row.enabled),
        execution_count=int(row.execution_count or 0),
        last_executed_at=row.last_executed_at,
        last_reviewed_at=row.last_reviewed_at,
        last_error=row.last_error,
        created_at=row.created_at,
        updated_at=row.updated_at,
    )


def _to_summary(row: Skill) -> SkillSummary:
    try:
        raw_def = json.loads(row.definition_json or "{}")
    except Exception:
        raw_def = {}
    return SkillSummary(
        id=str(row.id),
        skill_id=row.skill_id,
        version=row.version,
        name=row.name,
        description=row.description,
        source=SkillSource(row.source),
        trust_state=SkillTrustState(row.trust_state),
        lifecycle_state=SkillLifecycleState(row.lifecycle_state),
        enabled=bool(row.enabled),
        required_tool_ids=[str(t) for t in (raw_def.get("required_tool_ids") or [])],
        supported_modes=[str(m) for m in (raw_def.get("supported_modes") or [])],
        execution_count=int(row.execution_count or 0),
    )


class SqlSkillRepository:
    """Canonical SQL store for versioned declarative skills scoped by account_id."""

    def __init__(self, sessions: async_sessionmaker[AsyncSession]) -> None:
        self.sessions = sessions

    async def create_skill(
        self,
        *,
        account_id: str,
        owner_id: str,
        definition: SkillDefinition,
        integrity_hash: str,
        trust_state: SkillTrustState = SkillTrustState.UNTRUSTED,
        lifecycle_state: SkillLifecycleState = SkillLifecycleState.DISCOVERED,
        enabled: bool = False,
    ) -> SkillRecord:
        row = Skill(
            id=str(uuid.uuid4()),
            account_id=str(account_id),
            owner_id=str(owner_id),
            skill_id=definition.skill_id,
            version=definition.version,
            name=definition.name,
            description=definition.description,
            source=definition.source.value,
            trust_state=trust_state.value,
            lifecycle_state=lifecycle_state.value,
            definition_json=definition.model_dump_json(),
            integrity_hash=integrity_hash,
            enabled=bool(enabled),
            execution_count=0,
        )
        async with self.sessions() as session, session.begin():
            session.add(row)
            await session.flush()
            await session.refresh(row)
            return _to_record(row)

    async def get_skill(
        self,
        account_id: str,
        skill_id: str,
        *,
        version: Optional[str] = None,
    ) -> Optional[SkillRecord]:
        async with self.sessions() as session:
            stmt = select(Skill).where(
                Skill.account_id == str(account_id),
                Skill.skill_id == skill_id,
            )
            if version is not None:
                stmt = stmt.where(Skill.version == version)
            stmt = stmt.order_by(Skill.created_at.desc(), Skill.version.desc(), Skill.id.desc())
            row = (await session.scalars(stmt)).first()
            return _to_record(row) if row is not None else None

    async def list_summaries(
        self,
        account_id: str,
        *,
        enabled_only: bool = False,
        lifecycle_state: Optional[str] = None,
    ) -> List[SkillSummary]:
        """Progressive disclosure: return compact metadata without loading step bodies into callers."""
        async with self.sessions() as session:
            stmt = select(Skill).where(Skill.account_id == str(account_id))
            if enabled_only:
                stmt = stmt.where(Skill.enabled.is_(True))
            if lifecycle_state is not None:
                stmt = stmt.where(Skill.lifecycle_state == lifecycle_state)
            stmt = stmt.order_by(Skill.created_at.desc(), Skill.version.desc(), Skill.id.desc())
            rows = (await session.scalars(stmt)).all()
            return [_to_summary(r) for r in rows]

    async def update_fields(
        self,
        account_id: str,
        skill_id: str,
        *,
        version: Optional[str] = None,
        fields: Dict[str, Any],
    ) -> Optional[SkillRecord]:
        async with self.sessions() as session, session.begin():
            stmt = select(Skill).where(
                Skill.account_id == str(account_id),
                Skill.skill_id == skill_id,
            )
            if version is not None:
                stmt = stmt.where(Skill.version == version)
            stmt = stmt.order_by(Skill.created_at.desc(), Skill.version.desc(), Skill.id.desc())
            row = (await session.scalars(stmt)).first()
            if row is None:
                return None
            for k, v in fields.items():
                setattr(row, k, v)
            row.updated_at = _utcnow_naive()
            await session.flush()
            await session.refresh(row)
            return _to_record(row)

    async def delete_skill(
        self,
        account_id: str,
        skill_id: str,
        *,
        version: Optional[str] = None,
    ) -> bool:
        async with self.sessions() as session, session.begin():
            stmt = delete(Skill).where(
                Skill.account_id == str(account_id),
                Skill.skill_id == skill_id,
            )
            if version is not None:
                stmt = stmt.where(Skill.version == version)
            res = await session.execute(stmt)
            return bool(res.rowcount and res.rowcount > 0)
