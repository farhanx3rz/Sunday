"""Convenience script to run Sunday Gauntlet v2 from repo root."""

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
for p in (str(ROOT), str(ROOT / "backend"), str(ROOT / "apps" / "pc-worker")):
    if p not in sys.path:
        sys.path.insert(0, p)

from tests.gauntlet.cli import main  # noqa: E402

if __name__ == "__main__":
    raise SystemExit(main())
