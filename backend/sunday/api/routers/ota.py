"""Self-hosted Mobile OTA bundle distribution router."""
from __future__ import annotations

import hashlib
import os
from pathlib import Path
import re
from typing import Any, Dict, Optional

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse

router = APIRouter(tags=["ota"])

_OTA_BUNDLE_RE = re.compile(r"^sunday-mobile-ota-([A-Za-z0-9._-]+)\.zip$")
_OTA_CHECKSUM_CACHE: Dict[tuple[str, int, int], str] = {}


def _get_ota_release_dir() -> Path:
    explicit = os.environ.get("SUNDAY_OTA_DIR", "").strip()
    if explicit:
        return Path(explicit).resolve()
    return (Path(__file__).resolve().parents[4] / "release-assets").resolve()


def _latest_ota_bundle() -> Optional[tuple[Path, str, str, int]]:
    ota_dir = _get_ota_release_dir()
    if not ota_dir.is_dir():
        return None
    candidates: list[tuple[int, Path, str]] = []
    for p in ota_dir.glob("sunday-mobile-ota-*.zip"):
        if not p.is_file():
            continue
        m = _OTA_BUNDLE_RE.match(p.name)
        if not m:
            continue
        try:
            st = p.stat()
            candidates.append((st.st_mtime_ns, p, m.group(1)))
        except OSError:
            continue
    if not candidates:
        return None
    candidates.sort(key=lambda item: item[0], reverse=True)
    _, bundle_path, version = candidates[0]
    st = bundle_path.stat()
    cache_key = (str(bundle_path), st.st_mtime_ns, st.st_size)
    checksum = _OTA_CHECKSUM_CACHE.get(cache_key)
    if not checksum:
        h = hashlib.sha256()
        with bundle_path.open("rb") as fh:
            for chunk in iter(lambda: fh.read(65536), b""):
                h.update(chunk)
        checksum = h.hexdigest()
        _OTA_CHECKSUM_CACHE.clear()
        _OTA_CHECKSUM_CACHE[cache_key] = checksum
    return bundle_path, version, checksum, st.st_size


@router.get("/ota/version.json")
async def get_ota_version(request: Request) -> Any:
    """Return latest self-hosted mobile OTA bundle manifest for @capgo/capacitor-updater."""
    found = _latest_ota_bundle()
    if found is None:
        return JSONResponse(status_code=404, content={"error": "no_ota_bundle"})
    bundle_path, version, checksum, size = found
    base = str(request.base_url).rstrip("/")
    return JSONResponse(
        content={
            "version": version,
            "url": f"{base}/ota/bundle/{bundle_path.name}",
            "checksum": checksum,
            "size": size,
        },
        headers={"Cache-Control": "no-store"},
    )


@router.get("/ota/bundle/{filename}")
async def download_ota_bundle(filename: str) -> Any:
    """Serve a validated self-hosted mobile OTA zip bundle from release-assets."""
    if not _OTA_BUNDLE_RE.match(filename):
        raise HTTPException(status_code=400, detail="invalid bundle filename")
    ota_dir = _get_ota_release_dir()
    target = (ota_dir / filename).resolve()
    try:
        target.relative_to(ota_dir)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail="invalid bundle path") from exc
    if not target.is_file():
        raise HTTPException(status_code=404, detail="bundle not found")
    return FileResponse(path=str(target), media_type="application/zip", filename=filename)
