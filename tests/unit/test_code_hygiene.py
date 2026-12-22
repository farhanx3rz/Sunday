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
    assert len(app_lines) < 2000, f"app.py grew too large ({len(app_lines)} lines)"

    stream_src = Path("backend/sunday/api/routers/conversation_stream.py").read_text(encoding="utf-8")
    tree = ast.parse(stream_src)
    stream_fn = next(
        n for n in tree.body if isinstance(n, ast.AsyncFunctionDef) and n.name == "stream_conversation"
    )
    fn_len = (stream_fn.end_lineno or 0) - stream_fn.lineno + 1
    assert fn_len < 200, f"stream_conversation grew too large ({fn_len} lines)"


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
