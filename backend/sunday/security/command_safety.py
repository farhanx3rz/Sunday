"""Static command & referenced-script deletion detector for terminal approval enforcement."""
from __future__ import annotations

import ast
import base64
import os
from pathlib import Path
import re
import shlex
from typing import Optional, Sequence

_SHELL_CMD_START = r"""(?:^|[;&|(\n"'`{]|\b(?:cmd(?:\.exe)?\s+/[ck]|(?:powershell|pwsh)(?:\.exe)?\s+(?:-[A-Za-z]+\s+)*-(?:c|command)|(?:ba|z)?sh\s+-c)\s*["']?)"""

_SHELL_DELETE_CMD_RE = re.compile(
    _SHELL_CMD_START
    + r"\s*(?:call\s+|@)?(?:del|erase|rmdir|rd|rm|unlink|shred|remove-item|ri|clear-content|clc|set-content|sc|out-file|add-content|ac)(?:\.exe)?(?=\s|$)",
    re.IGNORECASE,
)

_API_DELETE_RE = re.compile(
    r"(?:\[(?:System\.)?IO\.(?:File|Directory)\]::Delete\b"
    r"|\bSHFileOperation(?:W|A)?\b"
    r"|\bMicrosoft\.VisualBasic\.FileIO\.FileSystem\.Delete"
    r"|\bos\.(?:remove|unlink|rmdir|removedirs)\s*\("
    r"|\bshutil\.rmtree\s*\("
    r"|\.\s*(?:unlink|rmdir)\s*\("
    r"|\bsend2trash\s*\("
    r"|\b(?:fs\.unlink|fs\.rm|unlinkSync|rmSync|rimraf)\s*\()",
    re.IGNORECASE,
)
_DOT_DELETE_RE = re.compile(r"([A-Za-z0-9_)\]]+)\s*\.\s*Delete\s*\(", re.IGNORECASE)
_BENIGN_DELETE_RECEIVERS = frozenset({"requests", "httpx", "client", "session", "app", "router", "api", "http"})

_DESTRUCTIVE_TOOL_PATTERNS = (
    (
        "git clean (destructive workspace clean)",
        re.compile(r"\bgit(?:\.exe)?\s+clean\b(?!.*(?:\s-n\b|\s--dry-run\b))(?=.*\s(?:-[a-zA-Z]*[fdxX]|--force)\b)", re.IGNORECASE),
    ),
    (
        "git reset --hard",
        re.compile(r"\bgit(?:\.exe)?\s+reset\b[^\n]*\s--hard\b", re.IGNORECASE),
    ),
    (
        "robocopy /MIR or /PURGE",
        re.compile(r"\brobocopy(?:\.exe)?\b[^\n]*?(?:\s|^)[/-](?:mir|purge)\b", re.IGNORECASE),
    ),
    (
        "find -delete / -exec rm",
        re.compile(r"\bfind(?:\.exe)?\b[^\n]*?(?:\s-delete\b|\s-exec(?:dir)?\s+(?:rm|unlink|shred)\b)", re.IGNORECASE),
    ),
)

_SHELL_OVERWRITE_REDIR_RE = re.compile(
    r"(?<![<>21=-])>(?![>=&])\s*(?!(?:nul|/dev/null|\$null)\b)([^\s;&|<>]+)",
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


def _strip_quoted_strings(line: str) -> str:
    """Replace single/double-quoted string contents with spaces so comparisons inside quotes don't look like redirects."""
    out: list[str] = []
    quote: Optional[str] = None
    i = 0
    while i < len(line):
        ch = line[i]
        if quote is None:
            if ch in {"'", '"'}:
                quote = ch
                out.append(" ")
            else:
                out.append(ch)
        else:
            if ch == "\\" and i + 1 < len(line):
                i += 1
                out.append(" ")
            elif ch == quote:
                quote = None
                out.append(" ")
            else:
                out.append(" ")
        i += 1
    return "".join(out)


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

    # Check overwrite redirection BEFORE stripping echo lines (only skip comment/set /p lines)
    for ln in text.splitlines():
        if re.match(r"^\s*(?:rem\b|::|#|set\s+/p\b)", ln, re.IGNORECASE):
            continue
        unquoted = _strip_quoted_strings(ln)
        m_redir = _SHELL_OVERWRITE_REDIR_RE.search(unquoted)
        if m_redir:
            return f"Shell overwrite redirection '>' targets '{m_redir.group(1)}'"

    # Strip benign 'set /p ...' and 'echo ...' (without redirect/chaining) before shell-verb matching
    filtered_lines = [
        ln
        for ln in text.splitlines()
        if not (
            _SAFE_LINE_PREFIX_RE.match(ln)
            and not re.search(r"[>&;|]", ln)
        )
    ]
    filtered_text = "\n".join(filtered_lines)
    if not filtered_text.strip():
        return None

    for label, pat in _DESTRUCTIVE_TOOL_PATTERNS:
        if pat.search(filtered_text):
            return f"Shell command uses destructive '{label}'"

    m_cmd = _SHELL_DELETE_CMD_RE.search(filtered_text)
    if m_cmd:
        verb = m_cmd.group(0).strip(" ;&|(\n").split()[-1]
        return f"Shell command uses destructive delete verb '{verb}'"

    m_api = _API_DELETE_RE.search(filtered_text)
    if m_api:
        return f"Command invokes filesystem deletion API '{m_api.group(0).strip()}'"

    for m_dot in _DOT_DELETE_RE.finditer(filtered_text):
        recv = m_dot.group(1).strip().lower()
        if recv not in _BENIGN_DELETE_RECEIVERS:
            return f"Command invokes filesystem deletion method '{m_dot.group(0).strip()}'"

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


_STRICT_READONLY_OS_BINS = frozenset({
    "ls", "dir", "pwd", "tree", "cat", "type", "head", "tail", "wc", "stat",
    "file", "grep", "rg", "findstr", "where", "which", "whoami", "hostname",
    "ver", "uname", "id", "echo", "printenv", "env", "tasklist", "netstat",
    "ipconfig", "systeminfo",
})
_READONLY_GIT_SUBCOMMANDS = frozenset({
    "status", "log", "diff", "show", "rev-parse", "describe", "ls-files",
    "ls-tree", "shortlog", "blame", "grep", "cat-file", "merge-base",
    "rev-list", "name-rev", "count-objects", "version",
})
_FORBIDDEN_SCRIPT_EXTS = (".py", ".ps1", ".bat", ".cmd", ".sh", ".vbs", ".js", ".rb", ".pl")
_FORBIDDEN_INTERPRETERS = frozenset({
    "powershell", "pwsh", "cmd", "bash", "sh", "zsh", "fish", "python",
    "python3", "py", "node", "ruby", "perl", "wscript", "cscript", "mshta",
    "robocopy", "xcopy", "cp", "mv", "rm", "del", "erase", "rmdir", "rd",
    "mkdir", "md", "touch", "unlink", "shred", "chmod", "chown", "icacls",
    "takeown", "reg", "sc", "net", "taskkill", "kill", "pkill", "curl",
    "wget", "invoke-webrequest", "iwr", "invoke-restmethod", "irm",
})
_MUTATING_PWSH_RE = re.compile(
    r"(?:::|\.\s*Delete\s*\(|\b(?:Set-Content|Out-File|Add-Content|Clear-Content|Remove-Item|Move-Item|Copy-Item|Rename-Item|New-Item)\b)",
    re.IGNORECASE,
)


def is_strict_readonly_command(
    command: str,
    *,
    argv: Optional[Sequence[str]] = None,
) -> tuple[bool, Optional[str]]:
    """Return (True, None) ONLY when command/argv is on the strict read-only allowlist."""
    cmd_text = (command or "").strip()
    if argv:
        tokens = [str(a) for a in argv if str(a)]
        if not cmd_text:
            cmd_text = " ".join(tokens)
    else:
        tokens = []

    if not cmd_text:
        return False, "Empty command is not allowed without approval"
    if "\x00" in cmd_text or "\n" in cmd_text or "\r" in cmd_text:
        return False, "Multi-line or NUL-byte commands require explicit approval"

    # Reject any unquoted redirection, chaining, piping, or subshell expansion
    unquoted = _strip_quoted_strings(cmd_text)
    if re.search(r"[><|&;`$]", unquoted) or "$(" in cmd_text or "`" in cmd_text:
        return False, "Shell redirection, piping, chaining, or subshell operators require explicit approval"

    if _MUTATING_PWSH_RE.search(cmd_text):
        return False, "PowerShell/.NET file-mutation API requires explicit approval"

    if not tokens:
        try:
            tokens = shlex.split(cmd_text, posix=(os.name != "nt"))
            if os.name == "nt":
                tokens = [
                    t[1:-1] if len(t) >= 2 and t[0] == t[-1] and t[0] in {"'", '"'} else t
                    for t in tokens
                ]
        except ValueError:
            return False, "Unparseable command quoting requires explicit approval"

    if not tokens:
        return False, "Empty command tokens"

    raw_bin = tokens[0].strip()
    base = Path(raw_bin).name.lower()
    if base.endswith(".exe"):
        base = base[:-4]

    if base in _FORBIDDEN_INTERPRETERS or base.endswith(_FORBIDDEN_SCRIPT_EXTS):
        return False, f"Interpreter or script '{base}' requires explicit approval"

    for tok in tokens[1:]:
        low_tok = tok.lower().strip("\"'")
        if low_tok.endswith(_FORBIDDEN_SCRIPT_EXTS):
            return False, f"Script execution '{tok}' requires explicit approval"

    if base == "git":
        args_tail = [t for t in tokens[1:] if t.strip()]
        if not args_tail:
            return True, None
        idx = 0
        while idx < len(args_tail) and args_tail[idx].startswith("-"):
            opt = args_tail[idx].lower()
            if opt == "-c" or opt.startswith("-c=") or opt in {"--git-dir", "--work-tree"}:
                if opt == "-c":
                    return False, "git -c override requires explicit approval"
                idx += 1
            elif opt in {"-C", "--no-pager", "--bare"}:
                if opt == "-C":
                    idx += 2
                else:
                    idx += 1
            else:
                idx += 1
        if idx >= len(args_tail):
            return True, None
        sub = args_tail[idx].lower()
        rest = [t.lower() for t in args_tail[idx + 1 :]]
        if any(r == "-o" or r.startswith("--output") for r in rest):
            return False, "git output redirection requires explicit approval"
        if sub in _READONLY_GIT_SUBCOMMANDS:
            return True, None
        if sub == "branch" and all(r.startswith("-") and r in {"-a", "--all", "-r", "--remotes", "-v", "-vv", "--list", "-l", "--show-current"} for r in rest):
            return True, None
        if sub == "tag" and all(r in {"-l", "--list"} for r in rest):
            return True, None
        if sub == "remote" and (not rest or rest[0] in {"-v", "show", "get-url"}):
            return True, None
        if sub == "config" and any(r in {"--get", "--get-all", "--list", "-l"} for r in rest):
            return True, None
        if sub == "reflog" and (not rest or rest[0] == "show"):
            return True, None
        return False, f"git subcommand '{sub}' is not on the strict read-only allowlist"

    if base == "find":
        forbidden_find = {"-delete", "-exec", "-execdir", "-ok", "-okdir", "-fls", "-fprint", "-fprint0", "-fprintf"}
        for tok in tokens[1:]:
            if tok.lower() in forbidden_find:
                return False, f"find flag '{tok}' requires explicit approval"
        return True, None

    if base == "certutil":
        if len(tokens) >= 2 and tokens[1].lower() == "-hashfile":
            return True, None
        return False, "certutil outside -hashfile requires explicit approval"

    if base in _STRICT_READONLY_OS_BINS:
        return True, None

    return False, f"Command '{base}' is not on the strict read-only allowlist and requires explicit approval"
