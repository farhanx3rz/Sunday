"""Code hygiene and structural guardrails for Sunday backend."""
from __future__ import annotations

import ast
from pathlib import Path


def test_no_bare_broad_except_pass_in_backend() -> None:
    backend_root = Path("backend/sunday")
    assert backend_root.exists()

    offenders: list[str] = []
    for py_file in backend_root.rglob("*.py"):
        if "__pycache__" in py_file.parts:
            continue
        tree = ast.parse(py_file.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.ExceptHandler):
                is_broad = node.type is None or (
                    isinstance(node.type, ast.Name) and node.type.id in {"Exception", "BaseException"}
                )
                if is_broad and len(node.body) == 1 and isinstance(node.body[0], ast.Pass):
                    offenders.append(f"{py_file}:{node.lineno}")

    assert offenders == [], f"Bare broad except: pass blocks found: {offenders}"


def test_app_py_and_stream_conversation_stay_modular() -> None:
    app_lines = Path("backend/sunday/api/app.py").read_text(encoding="utf-8").splitlines()
    assert len(app_lines) < 650, f"app.py grew too large ({len(app_lines)} lines)"

    stream_src = Path("backend/sunday/api/routers/conversation_stream.py").read_text(encoding="utf-8")
    stream_tree = ast.parse(stream_src)
    stream_fn = next(
        n for n in stream_tree.body if isinstance(n, ast.AsyncFunctionDef) and n.name == "stream_conversation"
    )
    stream_len = (stream_fn.end_lineno or 0) - stream_fn.lineno + 1
    assert stream_len < 200, f"stream_conversation grew too large ({stream_len} lines)"

    intel_src = Path("backend/sunday/api/routers/intelligence.py").read_text(encoding="utf-8")
    intel_tree = ast.parse(intel_src)
    vfa_fn = next(
        n for n in intel_tree.body if isinstance(n, ast.AsyncFunctionDef) and n.name == "voice_fast_assist"
    )
    vfa_len = (vfa_fn.end_lineno or 0) - vfa_fn.lineno + 1
    assert vfa_len < 200, f"voice_fast_assist grew too large ({vfa_len} lines)"


def test_no_app_mod_backreference_coupling() -> None:
    backend_root = Path("backend/sunday")
    offenders: list[str] = []
    for py_file in backend_root.rglob("*.py"):
        if "__pycache__" in py_file.parts:
            continue
        content = py_file.read_text(encoding="utf-8")
        if (
            "def _app_mod" in content
            or 'import_module("sunday.api.app")' in content
            or "import_module('sunday.api.app')" in content
        ):
            offenders.append(str(py_file))
    assert offenders == [], f"Back-reference _app_mod coupling found in: {offenders}"


def test_critical_paths_avoid_broad_except_exception() -> None:
    critical_files = [
        Path("backend/sunday/core/security.py"),
        Path("backend/sunday/api/routers/auth.py"),
        Path("backend/sunday/security/approvals.py"),
        Path("backend/sunday/security/permission_broker.py"),
        Path("backend/sunday/devices/repository.py"),
        Path("backend/sunday/devices/pairing_helper.py"),
        Path("backend/sunday/api/routers/devices.py"),
    ]
    too_broad: dict[str, int] = {}
    for py_file in critical_files:
        tree = ast.parse(py_file.read_text(encoding="utf-8"))
        count = 0
        for node in ast.walk(tree):
            if isinstance(node, ast.ExceptHandler):
                if node.type is None or (
                    isinstance(node.type, ast.Name) and node.type.id in {"Exception", "BaseException"}
                ):
                    count += 1
        if count > 2:
            too_broad[str(py_file)] = count
    assert too_broad == {}, f"Critical-path files with >2 broad except Exception blocks: {too_broad}"


def test_no_stale_6_digit_pin_text_in_api() -> None:
    api_root = Path("backend/sunday/api")
    for py_file in api_root.rglob("*.py"):
        if "__pycache__" in py_file.parts:
            continue
        content = py_file.read_text(encoding="utf-8")
        assert "6-digit" not in content.lower(), f"Stale '6-digit' text found in {py_file}"


def test_unused_third_party_gui_actor_removed() -> None:
    assert not Path("third_party/GUI-Actor").exists()
    assert Path("third_party/manifests/sources.yaml").exists()
    assert Path("third_party/licenses").is_dir()
