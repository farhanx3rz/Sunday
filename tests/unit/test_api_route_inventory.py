"""Verify FastAPI route inventory uniqueness and OpenAPI schema generation."""
from __future__ import annotations

from collections import Counter
import warnings

from sunday.api.app import app


def test_no_duplicate_api_routes() -> None:
    routes: list[tuple[str, str]] = []
    for route in app.routes:
        path = getattr(route, "path", None)
        if not path:
            continue
        methods = getattr(route, "methods", None)
        if methods:
            for method in methods:
                if method not in {"HEAD", "OPTIONS"}:
                    routes.append((method, path))
        else:
            routes.append(("WS", path))

    counts = Counter(routes)
    duplicates = {k: v for k, v in counts.items() if v > 1}
    assert duplicates == {}, f"Duplicate API routes found: {duplicates}"


def test_openapi_schema_generates_without_duplicate_operation_id_warnings() -> None:
    app.openapi_schema = None
    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        schema = app.openapi()

    dup_warnings = [
        str(w.message)
        for w in caught
        if "Duplicate Operation ID" in str(w.message)
    ]
    assert dup_warnings == [], f"OpenAPI duplicate operation ID warnings: {dup_warnings}"
    paths = schema.get("paths", {})
    for required_path in (
        "/health",
        "/tasks",
        "/tasks/{task_id}",
        "/tasks/{task_id}/plan",
        "/tasks/{task_id}/steps",
        "/tasks/{task_id}/approvals",
        "/tasks/{task_id}/approvals/{approval_id}/approve",
        "/tasks/{task_id}/approvals/{approval_id}/reject",
        "/tools",
        "/tools/{tool_id}",
    ):
        assert required_path in paths, f"Missing expected route {required_path}"
