"""PostgreSQL-only checks for canonical Phase 0.5 device state."""
import os
from uuid import UUID, uuid4

import pytest

from sunday.db.connection import get_session_factory
from sunday.devices.repository import SqlDeviceRepository


@pytest.mark.asyncio
async def test_device_pairing_revocation_is_durable_postgresql():
    if not os.environ.get("SUNDAY_DATABASE_URL", "").startswith("postgresql"):
        pytest.skip("requires real PostgreSQL SUNDAY_DATABASE_URL")
    repository = SqlDeviceRepository(get_session_factory())
    account = uuid4()
    challenge, secret, _ = await repository.create_challenge(account)
    device, credential = await repository.enroll(account, challenge, secret, "postgres-device")
    device_id = UUID(str(device.id))
    authenticated = await repository.authenticate(device_id, credential, 1)
    assert authenticated.account_id == str(account)
    await repository.revoke(account, device_id)
    with pytest.raises(ValueError, match="credential rejected"):
        await repository.authenticate(device_id, credential, 1)
