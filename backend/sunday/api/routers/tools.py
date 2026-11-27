"""Tool registry inspection API routes."""
from __future__ import annotations

import importlib
from typing import Any, Dict

from fastapi import APIRouter, Depends
from fastapi.responses import JSONResponse

from sunday.core.security import require_auth

router = APIRouter(tags=["tools"])


def _app_mod():
    return importlib.import_module("sunday.api.app")


@router.get("/tools")
async def list_registered_tools(
    include_disabled: bool = True,
    auth: Any = Depends(require_auth),
) -> Dict[str, Any]:
    rt = _app_mod().get_tool_executor()
    tools = [c.to_metadata_dict() for c in rt.registry.list_tools(include_disabled=include_disabled)]
    return {"tools": tools}


@router.get("/tools/{tool_id}")
async def get_registered_tool(tool_id: str, auth: Any = Depends(require_auth)) -> Dict[str, Any]:
    rt = _app_mod().get_tool_executor()
    contract = rt.registry.get(tool_id)
    if contract is None:
        return JSONResponse(status_code=404, content={"error": f"Tool '{tool_id}' not found"})
    return contract.to_metadata_dict()
