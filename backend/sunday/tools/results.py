"""Output normalization, secret redaction, and Cognitive Core observation adapters."""

from __future__ import annotations

from typing import Any, Dict, List, Optional
from uuid import UUID

from sunday.cognition.schemas import StepObservation
from sunday.core.audit import redact_secrets

from .contracts import ExecutionLocation, ToolErrorDetail, ToolResult


def _sanitize_value(val: Any) -> Any:
    if isinstance(val, str):
        return redact_secrets(val) or ""
    if isinstance(val, dict):
        return {k: _sanitize_value(v) for k, v in val.items()}
    if isinstance(val, list):
        return [_sanitize_value(v) for v in val]
    return val


def normalize_tool_result(
    *,
    invocation_id: UUID,
    task_id: UUID,
    step_id: str,
    tool_id: str,
    tool_version: str,
    execution_location: ExecutionLocation,
    success: bool,
    output: Optional[Dict[str, Any]] = None,
    summary: str = "",
    evidence_refs: Optional[List[str]] = None,
    changed_resources: Optional[List[str]] = None,
    exit_code: int = 0,
    duration_ms: float = 0.0,
    retryable: bool = False,
    verified: bool = False,
    dispatch_state: str = "completed",
    error: Optional[ToolErrorDetail] = None,
) -> ToolResult:
    """Construct a secret-redacted, schema-normalized ToolResult."""
    clean_summary = redact_secrets(summary) or ""
    clean_output = _sanitize_value(output or {})
    clean_error = None
    if error is not None:
        clean_error = ToolErrorDetail(
            code=error.code,
            message=redact_secrets(error.message) or "",
            retryable=error.retryable,
            details=_sanitize_value(error.details),
        )
    return ToolResult(
        invocation_id=invocation_id,
        task_id=task_id,
        step_id=step_id,
        tool_id=tool_id,
        tool_version=tool_version,
        execution_location=execution_location,
        success=success,
        output=clean_output,
        summary=clean_summary,
        evidence_refs=list(evidence_refs or [f"invocation:{invocation_id}"]),
        changed_resources=list(changed_resources or []),
        exit_code=exit_code,
        duration_ms=round(float(duration_ms), 3),
        retryable=retryable,
        verified=verified,
        dispatch_state=dispatch_state,
        error=clean_error,
    )


def to_step_observation(result: ToolResult) -> StepObservation:
    """Convert normalized ToolResult into a Cognitive Core StepObservation."""
    err_msg = result.error.message if result.error else None
    effective_success = bool(result.success)
    effective_exit = result.exit_code
    if effective_success and isinstance(result.output, dict) and "return_code" in result.output:
        rc = result.output.get("return_code")
        if isinstance(rc, int) and rc != 0 and effective_exit == 0:
            effective_success = False
            effective_exit = rc
            if not err_msg:
                stderr_hint = str(result.output.get("stderr") or "").strip()
                err_msg = stderr_hint[:300] if stderr_hint else f"Command exited with return_code {rc}"
    if effective_success:
        obs_output: Any = result.output
    elif isinstance(result.output, dict) and "return_code" in result.output:
        obs_output = result.output
    else:
        obs_output = {"summary": result.summary, "dispatch_state": result.dispatch_state}
    return StepObservation(
        step_id=result.step_id,
        success=effective_success,
        output=obs_output,
        error=err_msg,
        status="completed" if effective_success else "failed",
        exit_code=effective_exit,
        duration_seconds=round(result.duration_ms / 1000.0, 4),
        action=result.tool_id,
    )
