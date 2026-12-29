"""Pydantic/JSON Schema input and output validation helpers for Phase 2 tools."""

from __future__ import annotations

from typing import Any, Dict, Optional

from pydantic import BaseModel, ValidationError

from .contracts import ToolContract, ToolError


def validate_tool_input(contract: ToolContract, raw_args: Optional[Dict[str, Any]]) -> BaseModel:
    """Validate raw tool arguments against the contract's Pydantic input schema."""
    payload = raw_args if raw_args is not None else {}
    if not isinstance(payload, dict):
        raise ToolError(
            "validation_error",
            f"Arguments for '{contract.tool_id}' must be a JSON object",
            retryable=False,
        )
    try:
        return contract.input_model.model_validate(payload)
    except ValidationError as exc:
        err_items = []
        for e in exc.errors()[:3]:
            loc = ".".join(str(p) for p in (e.get("loc") or ())) or "input"
            msg = str(e.get("msg") or "invalid")
            err_items.append(f"{loc}: {msg}")
        detail_str = "; ".join(err_items)
        suffix = f" ({detail_str})" if detail_str else ""
        raise ToolError(
            "validation_error",
            f"Input validation failed for '{contract.tool_id}': {exc.error_count()} error(s){suffix}",
            retryable=False,
            details={"errors": exc.errors()},
        ) from exc


def validate_tool_output(contract: ToolContract, raw_output: Any) -> Dict[str, Any]:
    """Validate tool handler output against the contract's Pydantic output schema."""
    try:
        if isinstance(raw_output, contract.output_model):
            return raw_output.model_dump(mode="json")
        if isinstance(raw_output, BaseModel):
            return contract.output_model.model_validate(raw_output.model_dump(mode="python")).model_dump(mode="json")
        if isinstance(raw_output, dict):
            return contract.output_model.model_validate(raw_output).model_dump(mode="json")
        raise ToolError(
            "execution_error",
            f"Tool '{contract.tool_id}' returned unsupported output type: {type(raw_output).__name__}",
            retryable=False,
        )
    except ToolError:
        raise
    except ValidationError as exc:
        raise ToolError(
            "execution_error",
            f"Output schema validation failed for '{contract.tool_id}'",
            retryable=False,
            details={"errors": exc.errors()},
        ) from exc
