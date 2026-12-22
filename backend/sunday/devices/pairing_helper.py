import asyncio, json, sqlite3, sys, os
from pathlib import Path
from uuid import uuid4, uuid5, UUID, NAMESPACE_URL
from sqlalchemy import select
from sqlalchemy.exc import SQLAlchemyError
from sunday.core.security import token_store
from sunday.db.connection import get_session_factory
from sunday.db.models import Device
from sunday.devices.repository import SqlDeviceRepository
from sunday_worker.security import get_device_credential, store_device_credential
import logging
logger = logging.getLogger(__name__)


def _emit_pairing_output(device_id: str, credential_epoch: int, account_id: str, as_json: bool) -> None:
    if as_json:
        sys.stdout.write(
            json.dumps(
                {
                    "device_id": device_id,
                    "credential_epoch": int(credential_epoch),
                    "account_id": account_id,
                }
            )
        )
    else:
        sys.stdout.write(device_id)


async def ensure_paired(as_json: bool = False):
    target_account = uuid5(NAMESPACE_URL, 'sunday-account:desktop')
    default_shared = "false" if os.environ.get("SUNDAY_PROFILE", "").lower() == "cloud" else "true"
    use_shared_desktop = (
        not os.environ.get("PYTEST_CURRENT_TEST")
        and os.environ.get("SUNDAY_SHARED_PERSONAL_ACCOUNT", default_shared).lower() in {"1", "true", "yes"}
    )
    if not use_shared_desktop:
        try:
            tokens = await token_store.list_tokens_async()
            desktop_tokens = [
                v for v in tokens.values()
                if not v.get('revoked') and v.get('scope', 'desktop') == 'desktop'
            ]
            if desktop_tokens:
                desktop_tokens.sort(
                    key=lambda v: (v.get('last_used_at') or 0.0, v.get('created_at') or 0.0),
                    reverse=True,
                )
                best = desktop_tokens[0]
                tok_id_or_name = best.get('id') or best.get('name') or 'desktop'
                target_account = uuid5(NAMESPACE_URL, f'sunday-account:{tok_id_or_name}')
        except (OSError, ValueError, TypeError, RuntimeError, ImportError, SQLAlchemyError, sqlite3.Error) as exc:
            logger.warning("Pairing token store lookup skipped in ensure_paired: %s", exc)

    factory = get_session_factory()
    repo = SqlDeviceRepository(factory)

    cred = None
    try:
        cred = get_device_credential()
    except (OSError, ValueError, TypeError, RuntimeError, ImportError) as exc:
        logger.warning("Device credential read failed in ensure_paired: %s", exc)
        cred = None

    valid_dev_id = None
    valid_epoch = 1
    async with factory() as session, session.begin():
        res = await session.execute(
            select(Device).where(Device.revoked == False).order_by(Device.created_at.desc())
        )
        devices = res.scalars().all()
        for dev in devices:
            authed = False
            if cred:
                try:
                    await repo.authenticate(UUID(str(dev.id)), cred, dev.credential_epoch)
                    authed = True
                except (OSError, ValueError, TypeError, RuntimeError, SQLAlchemyError, sqlite3.Error) as exc:
                    logger.warning("Existing device authentication check failed in ensure_paired: %s", exc)
                    authed = False
            if authed and valid_dev_id is None:
                dev.account_id = str(target_account)
                dev.name = 'Sunday-Local-Worker'
                valid_dev_id = str(UUID(str(dev.id)))
                valid_epoch = int(dev.credential_epoch)
            else:
                dev.revoked = True

    if valid_dev_id is not None:
        _emit_pairing_output(valid_dev_id, valid_epoch, str(target_account), as_json)
        return

    challenge_id, challenge_secret, _ = await repo.create_challenge(target_account)
    device, credential = await repo.enroll(target_account, challenge_id, challenge_secret, 'Sunday-Local-Worker')
    store_device_credential(credential)
    _emit_pairing_output(str(UUID(str(device.id))), int(device.credential_epoch), str(target_account), as_json)


if __name__ == '__main__':
    asyncio.run(ensure_paired(as_json="--json" in sys.argv[1:]))
