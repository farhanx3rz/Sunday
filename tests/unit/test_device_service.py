from uuid import uuid4
import pytest

from sunday.devices.service import DeviceService
from sunday.device_protocol.contracts import DeviceTaskResult


def enrolled():
    service, account = DeviceService(), uuid4()
    challenge, secret = service.create_challenge(account)
    device, credential = service.enroll(account, challenge.id, secret, "PC")
    return service, account, device, credential


def test_device_credential_is_account_bound_and_revoke_is_immediate():
    service, account, device, credential = enrolled()
    assert service.authenticate(device.id, credential, 1) is device
    with pytest.raises(ValueError): service.enroll(uuid4(), uuid4(), "bad", "other")
    service.revoke(account, device.id)
    with pytest.raises(ValueError): service.authenticate(device.id, credential, 1)


def test_fixture_dispatch_is_idempotent_and_result_bound():
    service, account, device, credential = enrolled()
    key, task_id = uuid4(), uuid4()
    first = service.create_fixture_dispatch(account, device.id, task_id, "b" * 64, key)
    second = service.create_fixture_dispatch(account, device.id, task_id, "b" * 64, key)
    assert first.dispatch_id == second.dispatch_id
    worker = service.authenticate(device.id, credential, 1)
    result = DeviceTaskResult(correlation_id=first.dispatch_id, device_id=device.id, dispatch_id=first.dispatch_id, lease_id=first.lease_id, invocation_id=first.invocation_id, success=True, summary="fixture")
    assert service.accept_result(worker, result).state == "returned"


def test_acknowledgement_is_bound_to_active_lease():
    service, account, device, credential = enrolled()
    envelope = service.create_fixture_dispatch(account, device.id, uuid4(), "a" * 64, uuid4())
    worker = service.authenticate(device.id, credential, 1)
    assert service.accept_ack(worker, envelope.dispatch_id, envelope.lease_id, envelope.invocation_id).state == "acknowledged"
    with pytest.raises(ValueError, match="ack lease"):
        service.accept_ack(worker, envelope.dispatch_id, uuid4(), envelope.invocation_id)
