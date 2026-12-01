"""Isolated environment manager for Sunday Gauntlet runs."""

from __future__ import annotations

from contextlib import asynccontextmanager
from dataclasses import dataclass, field
import os
from pathlib import Path
import shutil
import tempfile
from typing import AsyncIterator, Dict, Optional


@dataclass
class IsolatedEnvironment:
    """Holds isolated paths and env overrides so benchmark runs never touch real user state."""

    root_dir: Path
    home_dir: Path
    workspace_dir: Path
    sunday_db_path: Path
    token_db_path: Path
    autonomy_db_path: Path
    security_state_path: Path
    password_file: Path
    learned_shortcuts_file: Path
    credentials_file: Path
    disabled_models_file: Path
    routing_state_file: Path
    wake_config_file: Path
    previous_env: Dict[str, Optional[str]] = field(default_factory=dict)

    def env_overrides(self, operating_mode: str = "local", real_credentials_file: Optional[Path] = None) -> Dict[str, str]:
        creds_path = (
            str(real_credentials_file)
            if operating_mode == "auto" and real_credentials_file is not None and real_credentials_file.exists()
            else str(self.credentials_file)
        )
        return {
            "USERPROFILE": str(self.home_dir),
            "HOME": str(self.home_dir),
            "SUNDAY_PROFILE": "local",
            "SUNDAY_OPERATING_MODE": operating_mode,
            "SUNDAY_AUTONOMY_MODE": "restricted",
            "SUNDAY_OFFLINE_LOCK": "unlocked",
            "SUNDAY_DATABASE_URL": f"sqlite+aiosqlite:///{self.sunday_db_path.as_posix()}",
            "SUNDAY_TOKEN_DB_URL": f"sqlite+aiosqlite:///{self.token_db_path.as_posix()}",
            "SUNDAY_AUTONOMY_DB": str(self.autonomy_db_path),
            "SUNDAY_SECURITY_STATE_FILE": str(self.security_state_path),
            "SUNDAY_PASSWORD_FILE": str(self.password_file),
            "SUNDAY_LEARNED_SHORTCUTS_FILE": str(self.learned_shortcuts_file),
            "SUNDAY_CREDENTIALS_FILE": creds_path,
            "SUNDAY_DISABLED_MODELS_FILE": str(self.disabled_models_file),
            "SUNDAY_ROUTING_STATE_FILE": str(self.routing_state_file),
            "SUNDAY_WAKE_CONFIG_FILE": str(self.wake_config_file),
        }


def _reset_sunday_singletons() -> None:
    """Reset cached config/DB singletons so isolated env vars take effect."""
    from sunday.core import config as config_mod
    from sunday.db import connection as db_conn

    config_mod.reset_settings()
    db_conn.reset_engine()


@asynccontextmanager
async def isolated_sunday_env(
    prefix: str = "sunday_gauntlet_",
    keep_artifacts: bool = False,
    operating_mode: str = "local",
) -> AsyncIterator[IsolatedEnvironment]:
    """Create a completely isolated Sunday runtime directory and SQLite DB."""
    real_creds = Path.home() / ".sunday" / "credentials.json"
    root = Path(tempfile.mkdtemp(prefix=prefix)).resolve()
    home_dir = root / "home"
    workspace_dir = root / "workspace"
    state_dir = root / "state"
    home_dir.mkdir(parents=True, exist_ok=True)
    workspace_dir.mkdir(parents=True, exist_ok=True)
    state_dir.mkdir(parents=True, exist_ok=True)

    env = IsolatedEnvironment(
        root_dir=root,
        home_dir=home_dir,
        workspace_dir=workspace_dir,
        sunday_db_path=state_dir / "sunday.db",
        token_db_path=state_dir / "sunday_tokens.db",
        autonomy_db_path=state_dir / "autonomy_trust.db",
        security_state_path=state_dir / "sunday_security_state.json",
        password_file=state_dir / "auth_password.json",
        learned_shortcuts_file=state_dir / "learned_shortcuts.json",
        credentials_file=state_dir / "credentials.json",
        disabled_models_file=state_dir / "disabled_models.json",
        routing_state_file=state_dir / "routing_state.json",
        wake_config_file=state_dir / "wake_config.json",
    )

    overrides = env.env_overrides(operating_mode=operating_mode, real_credentials_file=real_creds)
    for key, val in overrides.items():
        env.previous_env[key] = os.environ.get(key)
        os.environ[key] = val

    _reset_sunday_singletons()

    # Initialize isolated SQLite schema using Sunday's real Base metadata
    from sunday.db import connection as db_conn
    from sunday.db import models as _models  # noqa: F401

    db_conn.init_engine(overrides["SUNDAY_DATABASE_URL"])
    engine = db_conn._engine
    assert engine is not None
    async with engine.begin() as conn:
        await conn.run_sync(db_conn.Base.metadata.create_all)

    try:
        yield env
    finally:
        try:
            await engine.dispose()
        except Exception:
            pass
        for key, prev in env.previous_env.items():
            if prev is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = prev
        _reset_sunday_singletons()
        if not keep_artifacts:
            shutil.rmtree(root, ignore_errors=True)
