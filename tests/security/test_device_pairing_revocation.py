"""Windows Credential Manager lifecycle checks for a device credential."""
import sys
from uuid import uuid4

import pytest

sys.path.insert(0, str(__import__("pathlib").Path(__file__).parents[2] / "apps" / "pc-worker"))
from sunday_worker.security import PairingRequired, delete_device_credential, get_device_credential, store_device_credential


@pytest.mark.skipif(sys.platform != "win32", reason="Windows Credential Manager required")
def test_temporary_credential_manager_lifecycle():
    target = f"Sunday/Test/{uuid4()}"
    credential = f"test-{uuid4()}"
    try:
        store_device_credential(credential, target)
        assert get_device_credential(target) == credential
        delete_device_credential(target)
        with pytest.raises(PairingRequired):
            get_device_credential(target)
    finally:
        delete_device_credential(target)
