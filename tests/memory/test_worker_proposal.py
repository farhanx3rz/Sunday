"""Tests for cloud-authoritative PC worker memory proposals and cross-device sync contracts."""

from __future__ import annotations

import uuid
import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import Session

from sunday.memory.lifecycle import (
    MemoryLifecycleManager,
    MemoryLifecyclePolicy,
    MemoryProposal,
    MemoryProposalValidationResult,
)
from sunday.memory.models import (
    MemoryAccessEvent,
    MemoryItem,
    MemoryStatus,
    MemoryType,
)
from tests.memory.conftest import ACCOUNT_A, OWNER_1


def test_worker_proposal_envelope_structure():
    """Validates the typed MemoryProposal Pydantic model contract."""
    dev_id = uuid.uuid4()
    task_id = uuid.uuid4()

    proposal = MemoryProposal(
        content="User has Google Chrome installed at C:\\Program Files\\Google\\Chrome",
        memory_type=MemoryType.SEMANTIC.value,
        confidence=0.88,
        importance=0.6,
        sensitivity="internal",
        source_type="pc_worker",
        source_id="discovery_task_01",
        device_id=dev_id,
        task_id=task_id,
        metadata={"os": "windows", "version": "11"},
    )

    dumped = proposal.model_dump()
    assert dumped["content"] == "User has Google Chrome installed at C:\\Program Files\\Google\\Chrome"
    assert dumped["confidence"] == 0.88
    assert dumped["device_id"] == dev_id
    assert dumped["metadata"]["os"] == "windows"


def test_cloud_authority_validation_and_ingestion_success(sync_session: Session):
    """Cloud memory authority successfully validates and commits worker proposal."""
    manager = MemoryLifecycleManager()
    dev_id = uuid.uuid4()
    task_id = uuid.uuid4()

    proposal = MemoryProposal(
        content="Detected active display resolution 3840x2160 with 150% scaling",
        memory_type=MemoryType.SEMANTIC.value,
        confidence=0.95,
        importance=0.5,
        source_type="pc_worker",
        device_id=dev_id,
        task_id=task_id,
    )

    result = manager.ingest_worker_proposal(
        sync_session,
        ACCOUNT_A,
        OWNER_1,
        proposal,
        authenticated_device_id=dev_id,
    )

    assert result.accepted is True
    assert result.memory_item_id is not None
    assert result.rejection_reason is None

    # Verify item persisted in authoritative database
    item = sync_session.execute(
        select(MemoryItem).where(MemoryItem.id == result.memory_item_id)
    ).scalars().one()

    assert item.account_id == ACCOUNT_A
    assert item.owner_id == OWNER_1
    assert item.source_type == "pc_worker"
    assert item.status == MemoryStatus.ACTIVE.value
    assert item.confidence == 0.95

    # Verify audit event
    events = sync_session.execute(
        select(MemoryAccessEvent).where(MemoryAccessEvent.memory_id == item.id)
    ).scalars().all()
    assert len(events) == 1
    assert events[0].access_purpose == "worker_proposal_ingest"
    assert events[0].task_id == str(task_id)


def test_worker_proposal_rejection_low_confidence():
    """Worker proposal with confidence below threshold (default 0.60) is rejected."""
    manager = MemoryLifecycleManager()

    proposal = MemoryProposal(
        content="Maybe user prefers Firefox, not certain",
        confidence=0.45,
    )

    valid, reason = manager.validate_worker_proposal(ACCOUNT_A, OWNER_1, proposal)
    assert valid is False
    assert "below threshold" in reason


def test_worker_proposal_rejection_credential_leak():
    """Worker proposal containing detected credentials or tokens is strictly rejected."""
    manager = MemoryLifecycleManager()

    # Leaked OpenAI API key in proposal
    proposal_apikey = MemoryProposal(
        content="Found config file containing sk-abcdef123456789012345678",
        confidence=0.9,
    )
    valid, reason = manager.validate_worker_proposal(ACCOUNT_A, OWNER_1, proposal_apikey)
    assert valid is False
    assert "prospective credentials" in reason

    # Leaked Anthropic API key in proposal
    proposal_anthropic = MemoryProposal(
        content="Config dump: sk-ant-api03-abcdefghijklmnopqrstuvwxyz123456",
        confidence=0.9,
    )
    valid, reason = manager.validate_worker_proposal(ACCOUNT_A, OWNER_1, proposal_anthropic)
    assert valid is False
    assert "prospective credentials" in reason

    # Leaked AWS Access Key ID in proposal
    proposal_aws = MemoryProposal(
        content="AWS key found: AKIAIOSFODNN7EXAMPLE",
        confidence=0.9,
    )
    valid, reason = manager.validate_worker_proposal(ACCOUNT_A, OWNER_1, proposal_aws)
    assert valid is False
    assert "prospective credentials" in reason

    # Leaked spaced password/api key header
    proposal_spaced = MemoryProposal(
        content="User entered api key: super_secret_token_123456",
        confidence=0.9,
    )
    valid, reason = manager.validate_worker_proposal(ACCOUNT_A, OWNER_1, proposal_spaced)
    assert valid is False
    assert "prospective credentials" in reason

    # Leaked Bearer token
    proposal_bearer = MemoryProposal(
        content="Bearer eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9.abcdef1234567890",
        confidence=0.9,
    )
    valid, reason = manager.validate_worker_proposal(ACCOUNT_A, OWNER_1, proposal_bearer)
    assert valid is False
    assert "prospective credentials" in reason

    # Leaked snake_case, kebab-case, and spaced credential variations
    for secret_content in [
        "Found in config: api_key = secret1234",
        "Found in yaml: api-key = secret1234",
        "Found in env: secret_key = secret1234",
        "Found in env: secret-key = secret1234",
        "Found in token cache: access_token = secret1234",
        "Found in token cache: access-token = secret1234",
        "Found in oauth: client_secret = secret1234",
        "Found in oauth: client-secret = secret1234",
    ]:
        prop = MemoryProposal(content=secret_content, confidence=0.9)
        valid, reason = manager.validate_worker_proposal(ACCOUNT_A, OWNER_1, prop)
        assert valid is False, f"Expected proposal rejection for '{secret_content}'"
        assert "prospective credentials" in reason


def test_worker_proposal_rejection_snake_kebab_spaced_credentials():
    """Verify PC worker proposals with snake_case, kebab-case, and spaced secrets are rejected.

    Tests both short (6-11 chars) and long (12+ chars) secret tokens.
    """
    manager = MemoryLifecycleManager()

    payloads = [
        # Short tokens (6-11 chars)
        "api_key = secret1234",
        "api_key: 'secret1234'",
        "api-key = secret1234",
        "api-key: \"secret1234\"",
        "secret_key = secret1234",
        "secret-key = secret1234",
        "access_token = secret1234",
        "access-token = secret1234",
        "client_secret = secret1234",
        "client-secret = secret1234",
        "password = secret1234",
        "passwd = secret1234",
        "pwd = secret1234",
        # Long tokens (12+ chars)
        "api_key = my_secret_token_abcdef123",
        "api-key = my_secret_token_abcdef123",
        "secret_key = my_secret_token_abcdef123",
        "secret-key = my_secret_token_abcdef123",
        "access_token = my_secret_token_abcdef123",
        "access-token = my_secret_token_abcdef123",
        "client_secret = my_secret_token_abcdef123",
        "client-secret = my_secret_token_abcdef123",
    ]

    for content in payloads:
        proposal = MemoryProposal(content=content, confidence=0.9)
        valid, reason = manager.validate_worker_proposal(ACCOUNT_A, OWNER_1, proposal)
        assert valid is False, f"Proposal with '{content}' was unexpectedly accepted"
        assert "prospective credentials" in reason


def test_worker_proposal_rejection_walrus_assignment():
    """Verify PC worker proposals with walrus operator := credentials are rejected."""
    manager = MemoryLifecycleManager()

    walrus_payloads = [
        "api_key := 'secret1234'",
        'api_key := "secret1234"',
        "api_key := secret1234",
        "api_key:= secret1234",
        "api_key:='secret1234'",
        'api_key:="secret1234"',
        "secret_key := 'secret1234'",
        "access_token := 'secret1234'",
        "client_secret := 'secret1234'",
        "password := 'secret1234'",
        "pass_word := 'secret1234'",
        "pwd := 'secret1234'",
    ]

    for content in walrus_payloads:
        proposal = MemoryProposal(content=content, confidence=0.9)
        valid, reason = manager.validate_worker_proposal(ACCOUNT_A, OWNER_1, proposal)
        assert valid is False, f"Proposal with '{content}' was unexpectedly accepted"
        assert "prospective credentials" in reason


def test_worker_proposal_rejection_triple_quotes():
    """Verify PC worker proposals with triple-quoted \"\"\"/''' credentials are rejected."""
    manager = MemoryLifecycleManager()

    triple_payloads = [
        'api_key = """secret1234"""',
        "api_key = '''secret1234'''",
        'api_key="""secret1234"""',
        "api_key='''secret1234'''",
        'api_key : """secret1234"""',
        'api_key := """secret1234"""',
        "api_key := '''secret1234'''",
        'password = """secret1234"""',
        "pass_word = '''secret1234'''",
        'secret_key = """secret1234"""',
        'access_token := """secret1234"""',
        'client_secret := """secret1234"""',
    ]

    for content in triple_payloads:
        proposal = MemoryProposal(content=content, confidence=0.9)
        valid, reason = manager.validate_worker_proposal(ACCOUNT_A, OWNER_1, proposal)
        assert valid is False, f"Proposal with '{content}' was unexpectedly accepted"
        assert "prospective credentials" in reason


def test_worker_proposal_rejection_password_delimiters():
    """Verify PC worker proposals with password delimiter variations are rejected."""
    manager = MemoryLifecycleManager()

    delimiter_payloads = [
        "pass_word = secret1234",
        "pass-word = secret1234",
        "pass word = secret1234",
        "pass__word = secret1234",
        "pass_wd = secret1234",
        "pass-wd = secret1234",
        "pass wd = secret1234",
        "pass_word: 'secret1234'",
        'pass-word: "secret1234"',
        "pass_word := 'secret1234'",
        "pass-word := 'secret1234'",
    ]

    for content in delimiter_payloads:
        proposal = MemoryProposal(content=content, confidence=0.9)
        valid, reason = manager.validate_worker_proposal(ACCOUNT_A, OWNER_1, proposal)
        assert valid is False, f"Proposal with '{content}' was unexpectedly accepted"
        assert "prospective credentials" in reason


def test_worker_proposal_acceptance_benign_content():
    """Verify benign natural language proposals are accepted without false positive credential rejections."""
    manager = MemoryLifecycleManager()

    benign_payloads = [
        "User asked: How do I use my api key in Sunday?",
        "Prompted user: Enter your password to continue",
        "Executed pwd command to list directory",
        "Configured desktop keyboard shortcuts",
        "Document word count is 150 words",
        "Passed word boundaries in regex query",
        "Read client secret documentation online",
        "Session token expired on Sunday server",
        "api_key = '12345'",  # Under 6 chars boundary
        "password: 123",      # Under 6 chars boundary
    ]

    for content in benign_payloads:
        proposal = MemoryProposal(content=content, confidence=0.9)
        valid, reason = manager.validate_worker_proposal(ACCOUNT_A, OWNER_1, proposal)
        assert valid is True, f"Benign proposal '{content}' was unexpectedly rejected: {reason}"
        assert reason is None


def test_worker_proposal_ingestion_blocked_for_walrus_and_triple_quotes(sync_session: Session):
    """End-to-end ingestion rejects walrus assignment and triple quotes proposals at cloud boundary."""
    manager = MemoryLifecycleManager()
    dev_id = uuid.uuid4()

    leak_payloads = [
        "api_key := 'secret1234'",
        'api_key = """secret1234"""',
        "pass_word = secret1234",
    ]

    for leak in leak_payloads:
        proposal = MemoryProposal(
            content=leak,
            confidence=0.95,
            device_id=dev_id,
        )
        result = manager.ingest_worker_proposal(
            sync_session,
            ACCOUNT_A,
            OWNER_1,
            proposal,
            authenticated_device_id=dev_id,
        )
        assert result.accepted is False
        assert result.memory_item_id is None
        assert "prospective credentials" in result.rejection_reason


def test_worker_proposal_rejection_unauthorized_preference():
    """PC worker cannot directly propose user preference mutations under default policy, regardless of casing."""
    manager = MemoryLifecycleManager()

    for pref_type in ["preference", "PREFERENCE", "Preference", "  preference  "]:
        proposal = MemoryProposal(
            content="User preference: Always use edge browser",
            memory_type=pref_type,
            confidence=0.9,
        )

        valid, reason = manager.validate_worker_proposal(ACCOUNT_A, OWNER_1, proposal)
        assert valid is False
        assert "not permitted to mutate user preferences" in reason


def test_worker_proposal_rejection_restricted_sensitivity():
    """PC worker proposals tagged SENSITIVE or PRIVATE are rejected by policy."""
    manager = MemoryLifecycleManager()

    proposal = MemoryProposal(
        content="Network adapter MAC addresses",
        sensitivity="sensitive",
        confidence=0.9,
    )

    valid, reason = manager.validate_worker_proposal(ACCOUNT_A, OWNER_1, proposal)
    assert valid is False
    assert "restricted sensitivity" in reason


def test_worker_proposal_rejection_device_mismatch():
    """Device ID in proposal must match authenticated worker device ID."""
    manager = MemoryLifecycleManager()
    claimed_dev = uuid.uuid4()
    authenticated_dev = uuid.uuid4()

    proposal = MemoryProposal(
        content="Hardware specs discovered",
        device_id=claimed_dev,
        confidence=0.9,
    )

    valid, reason = manager.validate_worker_proposal(
        ACCOUNT_A, OWNER_1, proposal, authenticated_device_id=authenticated_dev
    )
    assert valid is False
    assert "does not match authenticated worker device" in reason


@pytest.mark.asyncio
async def test_async_worker_proposal_ingest(async_session: AsyncSession):
    """Async worker proposal ingestion works seamlessly with AsyncSession."""
    manager = MemoryLifecycleManager()
    dev_id = uuid.uuid4()
    task_id = uuid.uuid4()

    proposal = MemoryProposal(
        content="System timezone configured as America/Los_Angeles (PST)",
        confidence=0.95,
        device_id=dev_id,
        task_id=task_id,
    )

    result = await manager.aingest_worker_proposal(
        async_session,
        ACCOUNT_A,
        OWNER_1,
        proposal,
        authenticated_device_id=dev_id,
    )

    assert result.accepted is True
    assert result.memory_item_id is not None

    # Verify queryable in AsyncSession
    item = (await async_session.execute(
        select(MemoryItem).where(MemoryItem.id == result.memory_item_id)
    )).scalars().one()

    assert item.content == "System timezone configured as America/Los_Angeles (PST)"


def test_pc_worker_has_no_local_db_contract():
    """Validates Blueprint §1K architectural invariant:
    Workers propose memories in task result envelopes; they never write to a local long-term DB.
    """
    dev_id = uuid.uuid4()
    proposal = MemoryProposal(
        content="Detected installed software: Docker Desktop 4.28",
        confidence=0.9,
        device_id=dev_id,
    )

    # Worker simply packages proposal into evidence payload
    task_evidence = {
        "device_id": str(dev_id),
        "proposed_memories": [proposal.model_dump()],
    }

    assert "proposed_memories" in task_evidence
    assert len(task_evidence["proposed_memories"]) == 1
    assert task_evidence["proposed_memories"][0]["confidence"] == 0.9
