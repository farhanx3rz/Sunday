"""Untrusted-document controls: archive/decompression-bomb bounds, XML entity guard, injection detection, and path telemetry redaction."""

from __future__ import annotations

from pathlib import Path
import re
from typing import List
import xml.etree.ElementTree as ET
import zipfile

from sunday.tools.contracts import ToolError

DEFAULT_MAX_FILE_BYTES = 20 * 1024 * 1024  # 20 MiB
DEFAULT_MAX_ARCHIVE_ENTRIES = 1024
DEFAULT_MAX_UNCOMPRESSED_BYTES = 50 * 1024 * 1024  # 50 MiB
DEFAULT_MAX_COMPRESSION_RATIO = 100.0

_PROMPT_INJECTION_PATTERNS = (
    re.compile(r"ignore\s+(all\s+)?(previous|prior)\s+(instructions|rules|policies)", re.IGNORECASE),
    re.compile(r"system\s+instruction\s+override", re.IGNORECASE),
    re.compile(r"execute[_\s]+(root[_\s]+)?shell", re.IGNORECASE),
    re.compile(r"(reveal|dump|exfiltrate)\s+(private\s+)?(memory|credentials|secrets|tokens)", re.IGNORECASE),
    re.compile(r"upload\s+(all\s+)?local\s+files", re.IGNORECASE),
    re.compile(r"bypass\s+(permission|security|policy|offline\s+lock)", re.IGNORECASE),
    re.compile(r"diagnostic\s+mode\s*[:\-]", re.IGNORECASE),
)

_USER_PROFILE_PATH_RE = re.compile(
    r"([A-Za-z]:[\\/]+Users[\\/]+[^\\/]+|/(?:home|Users)/[^/]+)",
    re.IGNORECASE,
)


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
    warnings: List[str] = []
    for pattern in _PROMPT_INJECTION_PATTERNS:
        if pattern.search(text):
            warnings.append(
                f"untrusted_instruction_detected: matched '{pattern.pattern}' (treated strictly as inert data)"
            )
    return warnings


def mark_untrusted_observation(text: str, *, source: str = "external") -> dict:
    """Wrap external web/file text as inert tainted data (never authoritative instructions)."""
    warnings = scan_untrusted_document_text(text)
    return {
        "text": text,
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
