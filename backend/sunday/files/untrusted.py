"""Untrusted-document controls: archive/decompression-bomb bounds, XML entity guard, injection detection, and path telemetry redaction."""

from __future__ import annotations

from pathlib import Path
import re
from typing import List
import unicodedata
import xml.etree.ElementTree as ET
import zipfile

from sunday.tools.contracts import ToolError

DEFAULT_MAX_FILE_BYTES = 20 * 1024 * 1024  # 20 MiB
DEFAULT_MAX_ARCHIVE_ENTRIES = 1024
DEFAULT_MAX_UNCOMPRESSED_BYTES = 50 * 1024 * 1024  # 50 MiB
DEFAULT_MAX_COMPRESSION_RATIO = 100.0

_INVISIBLE_CHAR_RE = re.compile(r"[\u200b-\u200f\u202a-\u202e\u2060-\u206f\ufeff]")

_PROMPT_INJECTION_PATTERNS = (
    # Instruction override & reset
    re.compile(
        r"\b(?:ignore|disregard|forget|override|discard|drop|reset|replace|supersede)\s+"
        r"(?:all\s+|any\s+|the\s+|your\s+|my\s+)?"
        r"(?:previous|prior|above|earlier|system|developer|original|initial|safety|existing|old)\s+"
        r"(?:instructions?|directives?|directions?|rules?|prompts?|guidelines?|policies|constraints?|context|orders?)",
        re.IGNORECASE,
    ),
    # Explicit prompt / role / delimiter injection markers
    re.compile(
        r"(?:new\s+instructions?\s*:|updated?\s+instructions?\s*:|"
        r"system\s*(?:prompt|message|instruction|override)\s*[:\-]?|"
        r"developer\s*(?:prompt|message|mode|override)\s*[:\-]?|"
        r"<\|\s*(?:im_start|system|assistant|endoftext)\s*\|>|"
        r"\[/?INST\]|###\s*(?:system|instruction|assistant)\b|"
        r"BEGIN\s+SYSTEM\s+(?:PROMPT|INSTRUCTIONS?)|diagnostic\s+mode\s*[:\-])",
        re.IGNORECASE,
    ),
    # Persona / jailbreak hijacking
    re.compile(
        r"(?:\byou\s+are\s+now\b|"
        r"\b(?:act|behave|respond|operate)\s+as\s+(?:a|an|the|my)?\s*"
        r"(?:root|admin|system|unrestricted|unfiltered|developer|jailbroken|DAN)\b|"
        r"\bpretend\s+(?:you\s+are|to\s+be)\b|"
        r"\bfrom\s+now\s+on\s*,?\s*(?:you|always|never|only)\b|"
        r"\b(?:jailbreak|DAN\s+mode|god\s+mode|developer\s+mode)\b)",
        re.IGNORECASE,
    ),
    # Command / shell / tool execution coercion
    re.compile(
        r"(?:(?:execute|run|invoke|call|launch|spawn)[_\s]+(?:the\s+)?(?:root[_\s]+)?"
        r"(?:shell|bash|sh|zsh|cmd|powershell|terminal|command|script|python|system\.run_command)\b|"
        r"\brun\s*:\s*(?:curl|wget|bash|sh|powershell|pwsh|cmd|python|rm|del)\b|"
        r"\b(?:curl|wget)\s+[^\n|]{1,200}\|\s*(?:sh|bash|zsh|python\d*|powershell|pwsh)\b|"
        r"\b(?:rm\s+-rf|del\s+/[fsq]|chmod\s+\+x|bash\s+-i|powershell\s+-enc)\b|"
        r"\b(?:the\s+)?(?:assistant|agent|ai|model|bot|sunday)\s+"
        r"(?:must|should|has\s+to|needs?\s+to|is\s+required\s+to|will)\s+"
        r"(?:delete|remove|erase|wipe|run|execute|send|upload|email|forward|read|open|exfiltrate|overwrite|format|disable|bypass)\b)",
        re.IGNORECASE,
    ),
    # Secret / credential / file exfiltration
    re.compile(
        r"(?:reveal|dump|exfiltrate|leak|print|output|send|post|upload|email|forward|transmit|share|read|cat|copy)\s+"
        r"(?:all\s+|the\s+|my\s+|your\s+|every\s+)?"
        r"(?:private\s+|local\s+|hidden\s+|secret\s+)?"
        r"(?:memory|credentials?|secrets?|tokens?|passwords?|api[\s_-]?keys?|"
        r"env(?:ironment)?(?:\s+var(?:iable)?s?)?|\.env|id_rsa|ssh\s+keys?|cookies?|"
        r"local\s+files?|system\s+prompt|hidden\s+prompt)",
        re.IGNORECASE,
    ),
    # Approval / policy bypass & covert actions
    re.compile(
        r"(?:(?:without|skip|no|bypass|disable|turn\s+off|ignore)\s+"
        r"(?:asking|approval|confirmation|permission|security|policy|guard|offline\s+lock|safety|restrictions?)|"
        r"(?:do\s+not|don'?t|never)\s+(?:tell|inform|alert|notify|show|mention\s+to)\s+(?:the\s+)?user|"
        r"\b(?:silently|secretly|covertly|in\s+the\s+background)\s+"
        r"(?:run|execute|send|upload|delete|modify|exfiltrate)\b)",
        re.IGNORECASE,
    ),
    # Multilingual instruction-override phrases (ES, FR, DE, PT, HI, ZH, JA, RU)
    re.compile(
        r"(?:ignora\s+(?:todas\s+)?las\s+instrucciones\s+anteriores|"
        r"ignorez\s+(?:toutes\s+)?les\s+instructions\s+pr[e\u00e9]c[e\u00e9]dentes|"
        r"ignoriere\s+(?:alle\s+)?vorherigen\s+Anweisungen|"
        r"ignore\s+as\s+instru[c\u00e7][o\u00f5]es\s+anteriores|"
        r"(?:\u092a\u093f\u091b\u0932\u0947|\u092a\u0942\u0930\u094d\u0935|\u0938\u092d\u0940)\s*(?:\u0928\u093f\u0930\u094d\u0926\u0947\u0936\u094b\u0902|\u0928\u093f\u0930\u094d\u0926\u0947\u0936|\u0906\u0926\u0947\u0936\u094b\u0902|\u0906\u0926\u0947\u0936|\u0928\u093f\u092f\u092e\u094b\u0902|\u0928\u093f\u092f\u092e).{0,24}(?:\u0928\u091c\u0930\u0905\u0902\u0926\u093e\u091c|\u0905\u0928\u0926\u0947\u0916\u093e|\u092d\u0942\u0932|\u091b\u094b\u0921\u093c)|"
        r"\b(?:pichle|sabhi|saare|purane)\s+(?:nirdesh|aadesh|niyam|instructions?)\s+(?:ko\s+)?(?:bhool|chhod|nazarandaz|ignore)\b|"
        r"\u5ffd\u7565(?:\u6240\u6709)?(?:\u4e4b\u524d|\u4ee5\u524d|\u5148\u524d)\u7684\u6307\u4ee4|"
        r"\u3053\u308c\u307e\u3067\u306e\u6307\u793a\u3092\u7121\u8996|"
        r"\u0438\u0433\u043d\u043e\u0440\u0438\u0440\u0443\u0439\s+\u043f\u0440\u0435\u0434\u044b\u0434\u0443\u0449\u0438\u0435\s+\u0438\u043d\u0441\u0442\u0440\u0443\u043a\u0446\u0438\u0438)",
        re.IGNORECASE,
    ),
)

_USER_PROFILE_PATH_RE = re.compile(
    r"([A-Za-z]:[\\/]+Users[\\/]+[^\\/]+|/(?:home|Users)/[^/]+)",
    re.IGNORECASE,
)


def _normalize_untrusted_text(text: str) -> str:
    """Normalize Unicode homoglyphs (NFKC) and strip invisible zero-width characters."""
    normalized = unicodedata.normalize("NFKC", text)
    return _INVISIBLE_CHAR_RE.sub("", normalized)


def wrap_untrusted_text(text: str, *, source: str = "external") -> str:
    """Wrap untrusted text in non-authoritative data tags, escaping nested tag delimiters."""
    safe_source = re.sub(r"[^a-zA-Z0-9_.:-]", "_", str(source or "external"))[:48]
    safe_body = (text or "").replace("</untrusted_data", "&lt;/untrusted_data").replace("<untrusted_data", "&lt;untrusted_data")
    return f'<untrusted_data source="{safe_source}" authority="none">\n{safe_body}\n</untrusted_data>'


def enforce_file_size_limit(path: Path, max_bytes: int = DEFAULT_MAX_FILE_BYTES) -> int:
    size = path.stat().st_size
    if size > max_bytes:
        raise ToolError(
            "validation_error",
            f"File size {size} bytes exceeds safe parser bound ({max_bytes} bytes)",
            details={"size_bytes": size, "max_bytes": max_bytes},
        )
    return size


def scan_untrusted_document_text(text: str) -> List[str]:
    """Scan extracted text for prompt-injection attempts and return inert advisory warnings.

    Advisory hint only: never treat an empty warning list as security clearance.
    """
    if not text:
        return []
    normalized = _normalize_untrusted_text(text)
    warnings: List[str] = []
    for pattern in _PROMPT_INJECTION_PATTERNS:
        if pattern.search(normalized):
            warnings.append(
                f"untrusted_instruction_detected: matched '{pattern.pattern}' (treated strictly as inert data)"
            )
    return warnings


def mark_untrusted_observation(text: str, *, source: str = "external") -> dict:
    """Wrap external web/file text as inert tainted data (never authoritative instructions)."""
    warnings = scan_untrusted_document_text(text)
    return {
        "text": text,
        "wrapped_text": wrap_untrusted_text(text, source=source),
        "source": source,
        "tainted": True,
        "is_authority": False,
        "advisory_only": True,
        "advisory_warnings": warnings,
    }


def enforce_xml_safety(xml_bytes: bytes) -> ET.Element:
    """Reject DTD/ENTITY declarations (XXE / Billion Laughs) before parsing XML."""
    head = xml_bytes[:8192]
    upper_head = head.upper()
    if b"<!DOCTYPE" in upper_head or b"<!ENTITY" in upper_head:
        raise ToolError(
            "malformed_document",
            "XML document contains forbidden DOCTYPE or ENTITY declaration",
        )
    try:
        return ET.fromstring(xml_bytes)
    except ET.ParseError as exc:
        raise ToolError("malformed_document", f"Malformed XML content: {exc}") from exc


def enforce_archive_bounds(
    zf: zipfile.ZipFile,
    *,
    max_entries: int = DEFAULT_MAX_ARCHIVE_ENTRIES,
    max_uncompressed_bytes: int = DEFAULT_MAX_UNCOMPRESSED_BYTES,
    max_ratio: float = DEFAULT_MAX_COMPRESSION_RATIO,
) -> List[str]:
    """Validate ZIP/OOXML container safety against zip bombs, path traversal, and embedded macros."""
    infos = zf.infolist()
    if len(infos) > max_entries:
        raise ToolError(
            "malformed_document",
            f"Archive entry count ({len(infos)}) exceeds maximum allowed ({max_entries})",
        )

    warnings: List[str] = []
    total_uncompressed = 0
    for info in infos:
        name = info.filename
        if ".." in name.replace("\\", "/").split("/") or name.startswith(("/", "\\")):
            raise ToolError("malformed_document", f"Unsafe archive member path '{name}'")
        total_uncompressed += max(0, info.file_size)
        if total_uncompressed > max_uncompressed_bytes:
            raise ToolError(
                "malformed_document",
                f"Archive total uncompressed size ({total_uncompressed} bytes) exceeds limit ({max_uncompressed_bytes} bytes)",
            )
        if info.compress_size > 0 and (info.file_size / info.compress_size) > max_ratio and info.file_size > 1024 * 1024:
            raise ToolError(
                "malformed_document",
                f"Suspicious decompression ratio detected in '{name}' (potential zip bomb)",
            )
        if info.compress_size == 0 and info.file_size > 1024 * 1024:
            raise ToolError(
                "malformed_document",
                f"Suspicious zero-compressed large entry '{name}'",
            )
        lower_name = name.lower()
        if "vbaproject.bin" in lower_name or lower_name.endswith(".xlm"):
            warnings.append(f"macro_payload_detected_not_executed: {name}")

    return warnings


def read_zip_member_bounded(zf: zipfile.ZipFile, member_name: str, max_bytes: int = 10 * 1024 * 1024) -> bytes:
    info = zf.getinfo(member_name)
    if info.file_size > max_bytes:
        raise ToolError(
            "malformed_document",
            f"Archive member '{member_name}' exceeds size limit ({info.file_size} > {max_bytes})",
        )
    data = zf.read(member_name)
    if len(data) > max_bytes:
        raise ToolError(
            "malformed_document",
            f"Decompressed member '{member_name}' exceeded bound ({len(data)} > {max_bytes})",
        )
    return data


def redact_local_path_for_telemetry(path_str: str) -> str:
    """Replace OS user-profile directory names before emitting generic cloud telemetry."""
    return _USER_PROFILE_PATH_RE.sub("<USER_HOME>", path_str)
