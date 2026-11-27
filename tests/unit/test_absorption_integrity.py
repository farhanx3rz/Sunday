"""Automated absorption boundary and third-party import integrity check.

Ensures Sunday does not depend on direct runtime imports of external agent frameworks
(OpenJarvis, Nanobot, BrowserUse, OpenHands, Letta, Mem0, etc.). Sunday Core must
remain self-contained and sovereign.
"""

import os
import re
from pathlib import Path
import pytest
import yaml

FORBIDDEN_UPSTREAM_MODULES = [
    "openjarvis",
    "nanobot",
    "browser_use",
    "stagehand",
    "windows_mcp",
    "mem0",
    "letta",
    "openhands",
    "goose",
    "openclaw",
    "hindsight",
    "hermes_agent",
    "hermes",
    "cognee",
    "graphiti",
]


def test_sources_yaml_manifest_valid():
    """Verify third_party/manifests/sources.yaml is present and valid."""
    manifest_path = Path("third_party/manifests/sources.yaml")
    assert manifest_path.exists(), "third_party/manifests/sources.yaml must exist"

    with open(manifest_path, "r", encoding="utf-8") as f:
        data = yaml.safe_load(f)

    assert "sources" in data
    sources = data["sources"]
    assert len(sources) >= 5

    for src in sources:
        assert "id" in src
        assert "name" in src
        assert "pinned_commit" in src
        assert "license" in src
        assert "decision" in src


def test_no_unintended_upstream_runtime_imports():
    """Scan all Python files in backend/sunday to ensure no forbidden external agent imports exist."""
    backend_root = Path("backend/sunday")
    assert backend_root.exists()

    violations = []

    import_regex = re.compile(
        r"^\s*(?:import|from)\s+([a-zA-Z0-9_\.]+)",
        re.MULTILINE,
    )

    for py_file in backend_root.rglob("*.py"):
        content = py_file.read_text(encoding="utf-8")
        matches = import_regex.findall(content)

        for mod in matches:
            top_level = mod.split(".")[0].lower()
            if top_level in FORBIDDEN_UPSTREAM_MODULES:
                violations.append(f"{py_file}: imports prohibited upstream module '{mod}'")

    assert len(violations) == 0, f"Unintended upstream imports detected: {violations}"

