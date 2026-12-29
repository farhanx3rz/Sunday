"""Static command & referenced-script deletion detector for terminal approval enforcement."""
from __future__ import annotations

import ast
import base64
from pathlib import Path
import re
from typing import Optional, Sequence

_SHELL_CMD_START = r"""(?:^|[;&|(\n"'`{]|\b(?:cmd(?:\.exe)?\s+/[ck]|(?:powershell|pwsh)(?:\.exe)?\s+(?:-[A-Za-z]+\s+)*-(?:c|command)|(?:ba|z)?sh\s+-c)\s*["']?)"""

_SHELL_DELETE_CMD_RE = re.compile(
    _SHELL_CMD_START
    + r"\s*(?:call\s+|@)?(?:del|erase|rmdir|rd|rm|unlink|shred|remove-item|ri|clear-content|clc)(?:\.exe)?(?=\s|$)",
    re.IGNORECASE,
)

_API_DELETE_RE = re.compile(
    r"(?:\[System\.IO\.(?:File|Directory)\]::Delete\b"
    r"|\bSHFileOperation(?:W|A)?\b"
    r"|\bMicrosoft\.VisualBasic\.FileIO\.FileSystem\.Delete"
    r"|\bos\.(?:remove|unlink|rmdir|removedirs)\s*\("
    r"|\bshutil\.rmtree\s*\("
    r"|\.\s*(?:unlink|rmdir)\s*\("
    r"|\bsend2trash\s*\("
    r"|\b(?:fs\.unlink|fs\.rm|unlinkSync|rmSync|rimraf)\s*\()",
    re.IGNORECASE,
)

_PS_ENCODED_RE = re.compile(
    r"(?:^|\s)-(?:e|en|enc|enco|encod|encode|encoded|encodedcommand)\s+([A-Za-z0-9+/=]{8,})",
    re.IGNORECASE,
)

_SCRIPT_PATH_RE = re.compile(
    r"""(["']?)([^\s"'|;&<>]+\.(?:py|ps1|bat|cmd|sh))\1""",
    re.IGNORECASE,
)

_SAFE_LINE_PREFIX_RE = re.compile(
    r"^\s*(?:@?echo\b|rem\b|::|#|set\s+/p\b)",
    re.IGNORECASE,
)

_PY_DELETE_ATTRS = frozenset({
    "unlink",
    "rmdir",
    "removedirs",
    "rmtree",
    "send2trash",
    "DeleteFileW",
    "RemoveDirectoryW",
    "SHFileOperationW",
})


def _scan_command_text(text: str) -> Optional[str]:
    """Return a reason string if raw command/inline text performs file or directory deletion."""
    if not text or not text.strip():
        return None

    enc_match = _PS_ENCODED_RE.search(text)
    if enc_match:
        b64_payload = enc_match.group(1)
        try:
            decoded = base64.b64decode(b64_payload, validate=True).decode("utf-16le", errors="strict")
        except Exception:
            return "Encoded PowerShell command requires destructive approval"
        nested = _scan_command_text(decoded)
        if nested:
            return f"Encoded PowerShell command deletes files ({nested})"

    # Strip benign 'set /p ...' and 'echo ...' segments before shell-verb matching
    filtered_lines = [
        ln for ln in text.splitlines() if not _SAFE_LINE_PREFIX_RE.match(ln)
    ]
    filtered_text = "\n".join(filtered_lines)
    if not filtered_text.strip():
        return None

    m_cmd = _SHELL_DELETE_CMD_RE.search(filtered_text)
    if m_cmd:
        verb = m_cmd.group(0).strip(" ;&|(\n").split()[-1]
        return f"Shell command uses destructive delete verb '{verb}'"

    m_api = _API_DELETE_RE.search(filtered_text)
    if m_api:
        return f"Command invokes filesystem deletion API '{m_api.group(0).strip()}'"

    return None


def _scan_python_file(path: Path) -> Optional[str]:
    try:
        src = path.read_text(encoding="utf-8", errors="replace")[:262144]
    except OSError:
        return None
    try:
        tree = ast.parse(src, filename=str(path))
    except SyntaxError:
        return _scan_command_text(src)

    imported_delete_names: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and node.module in {"os", "shutil", "send2trash", "pathlib"}:
            for alias in node.names:
                orig = alias.name
                bound = alias.asname or orig
                if orig in _PY_DELETE_ATTRS or (node.module == "os" and orig == "remove"):
                    imported_delete_names.add(bound)

    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        func = node.func
        if isinstance(func, ast.Attribute):
            if func.attr in _PY_DELETE_ATTRS:
                return f"Python script '{path.name}' calls '.{func.attr}()'"
            if func.attr == "remove" and isinstance(func.value, ast.Name) and func.value.id == "os":
                return f"Python script '{path.name}' calls 'os.remove()'"
            if (
                func.attr in {"run", "Popen", "call", "check_call", "check_output", "system", "popen"}
                and isinstance(func.value, ast.Name)
                and func.value.id in {"subprocess", "os"}
            ):
                for arg in node.args[:2]:
                    if isinstance(arg, ast.Constant) and isinstance(arg.value, str):
                        sub_reason = _scan_command_text(arg.value)
                        if sub_reason:
                            return f"Python script '{path.name}' spawns shell delete ({sub_reason})"
        elif isinstance(func, ast.Name) and func.id in imported_delete_names:
            return f"Python script '{path.name}' calls imported '{func.id}()'"
    return None


def _scan_shell_script_file(path: Path) -> Optional[str]:
    try:
        src = path.read_text(encoding="utf-8", errors="replace")[:262144]
    except OSError:
        return None
    return _scan_command_text(src)


def detect_shell_or_script_deletion(
    command: str,
    *,
    cwd: Optional[str] = None,
    argv: Optional[Sequence[str]] = None,
) -> Optional[str]:
    """Detect file/directory deletion in a terminal command or any script it executes."""
    cmd_text = command or ""
    if argv:
        cmd_text = " ".join(str(a) for a in argv) + (" " + cmd_text if cmd_text else "")

    direct = _scan_command_text(cmd_text)
    if direct:
        return direct

    base_dir = Path(cwd) if cwd else Path.cwd()
    seen_paths: set[str] = set()
    for match in _SCRIPT_PATH_RE.finditer(cmd_text):
        raw_ref = match.group(2).strip()
        if not raw_ref:
            continue
        cand = Path(raw_ref)
        if not cand.is_absolute():
            cand = base_dir / cand
        key = str(cand)
        if key in seen_paths or not cand.is_file():
            continue
        seen_paths.add(key)
        if cand.suffix.lower() == ".py":
            py_hit = _scan_python_file(cand)
            if py_hit:
                return py_hit
        else:
            sh_hit = _scan_shell_script_file(cand)
            if sh_hit:
                return f"Script '{cand.name}' performs deletion ({sh_hit})"
    return None
