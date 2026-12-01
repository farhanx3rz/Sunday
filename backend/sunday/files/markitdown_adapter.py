"""Sunday-owned adapter encapsulating Microsoft MarkItDown behind Sunday contracts and security boundaries.

All direct imports of ``markitdown`` remain isolated to this module.
External plugins are disabled by default (``enable_plugins=False``), network/OCR/audio
capabilities are explicitly permission-gated, and every converted output is treated
as untrusted data (``TrustLevel.UNTRUSTED_DOCUMENT``, ``is_authority=False``).
"""

from __future__ import annotations

import hashlib
import importlib.util
import io
import mimetypes
from pathlib import Path
import re
import threading
from typing import Any, Dict, List, Optional, Sequence, Tuple
from urllib.parse import urlparse
import zipfile

from bs4 import BeautifulSoup
from pydantic import BaseModel, ConfigDict, Field

from sunday.core.config import settings
from sunday.tools.contracts import ToolError

from .contracts import DocumentChunk, DocumentFormat, ParseDocumentOutput, TrustLevel
from .path_safety import compute_file_sha256
from .untrusted import (
    DEFAULT_MAX_FILE_BYTES,
    enforce_archive_bounds,
    enforce_file_size_limit,
    enforce_xml_safety,
    read_zip_member_bounded,
    scan_untrusted_document_text,
)

_EXTENSION_TO_FORMAT: Dict[str, DocumentFormat] = {
    ".pdf": DocumentFormat.PDF,
    ".docx": DocumentFormat.DOCX,
    ".xlsx": DocumentFormat.XLSX,
    ".xls": DocumentFormat.XLSX,
    ".pptx": DocumentFormat.PPTX,
    ".ppt": DocumentFormat.PPTX,
    ".csv": DocumentFormat.CSV,
    ".html": DocumentFormat.HTML,
    ".htm": DocumentFormat.HTML,
    ".xhtml": DocumentFormat.HTML,
    ".md": DocumentFormat.MARKDOWN,
    ".markdown": DocumentFormat.MARKDOWN,
    ".txt": DocumentFormat.TEXT,
    ".log": DocumentFormat.TEXT,
    ".json": DocumentFormat.TEXT,
    ".yaml": DocumentFormat.TEXT,
    ".yml": DocumentFormat.TEXT,
    ".xml": DocumentFormat.TEXT,
    ".rst": DocumentFormat.TEXT,
    ".toml": DocumentFormat.TEXT,
    ".ini": DocumentFormat.TEXT,
    ".py": DocumentFormat.TEXT,
    ".ts": DocumentFormat.TEXT,
    ".tsx": DocumentFormat.TEXT,
    ".js": DocumentFormat.TEXT,
    ".jsx": DocumentFormat.TEXT,
    ".css": DocumentFormat.TEXT,
    ".sql": DocumentFormat.TEXT,
    ".sh": DocumentFormat.TEXT,
    ".png": DocumentFormat.IMAGE,
    ".jpg": DocumentFormat.IMAGE,
    ".jpeg": DocumentFormat.IMAGE,
    ".webp": DocumentFormat.IMAGE,
    ".bmp": DocumentFormat.IMAGE,
    ".tiff": DocumentFormat.IMAGE,
    ".tif": DocumentFormat.IMAGE,
    ".gif": DocumentFormat.IMAGE,
    ".mp3": DocumentFormat.AUDIO,
    ".wav": DocumentFormat.AUDIO,
    ".m4a": DocumentFormat.AUDIO,
    ".ogg": DocumentFormat.AUDIO,
    ".flac": DocumentFormat.AUDIO,
    ".aac": DocumentFormat.AUDIO,
    ".wma": DocumentFormat.AUDIO,
    ".epub": DocumentFormat.EPUB,
    ".zip": DocumentFormat.ARCHIVE,
}

_MIME_TO_FORMAT: Dict[str, DocumentFormat] = {
    "application/pdf": DocumentFormat.PDF,
    "application/vnd.openxmlformats-officedocument.wordprocessingml.document": DocumentFormat.DOCX,
    "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet": DocumentFormat.XLSX,
    "application/vnd.openxmlformats-officedocument.presentationml.presentation": DocumentFormat.PPTX,
    "text/csv": DocumentFormat.CSV,
    "application/csv": DocumentFormat.CSV,
    "text/html": DocumentFormat.HTML,
    "application/xhtml+xml": DocumentFormat.HTML,
    "text/markdown": DocumentFormat.MARKDOWN,
    "text/x-markdown": DocumentFormat.MARKDOWN,
    "text/plain": DocumentFormat.TEXT,
    "application/json": DocumentFormat.TEXT,
    "application/xml": DocumentFormat.TEXT,
    "text/xml": DocumentFormat.TEXT,
    "application/epub+zip": DocumentFormat.EPUB,
    "application/zip": DocumentFormat.ARCHIVE,
}

_YOUTUBE_HOSTS = {
    "youtube.com",
    "www.youtube.com",
    "m.youtube.com",
    "music.youtube.com",
    "youtu.be",
    "youtube-nocookie.com",
}

_ZIP_CONTAINER_FORMATS = {
    DocumentFormat.DOCX,
    DocumentFormat.XLSX,
    DocumentFormat.PPTX,
    DocumentFormat.EPUB,
    DocumentFormat.ARCHIVE,
}

_HEADING_RE = re.compile(r"^(#{1,4})\s+(.+)$")


class DocumentConversionPolicy(BaseModel):
    """Explicit permission and containment policy for document-to-Markdown conversion."""

    model_config = ConfigDict(extra="forbid")

    allow_network: bool = False
    allow_ocr: bool = False
    allow_audio_transcription: bool = False
    enable_plugins: bool = False
    max_bytes: int = DEFAULT_MAX_FILE_BYTES
    allowed_domains: List[str] = Field(default_factory=list)
    allowed_internal_hosts: List[str] = Field(default_factory=list)
    operating_mode: str = "local"
    offline_lock: str = "unlocked"

    @classmethod
    def from_settings(
        cls,
        *,
        allow_network: Optional[bool] = None,
        allow_ocr: Optional[bool] = None,
        allow_audio_transcription: Optional[bool] = None,
        operating_mode: Optional[str] = None,
        offline_lock: Optional[str] = None,
        allowed_domains: Optional[Sequence[str]] = None,
        allowed_internal_hosts: Optional[Sequence[str]] = None,
    ) -> "DocumentConversionPolicy":
        """Build conversion policy anchored in active Sunday settings (default-deny for network/OCR/audio)."""
        return cls(
            allow_network=(
                bool(allow_network)
                if allow_network is not None
                else bool(getattr(settings, "document_allow_network_conversion", False))
            ),
            allow_ocr=(
                bool(allow_ocr)
                if allow_ocr is not None
                else bool(getattr(settings, "document_allow_ocr", False))
            ),
            allow_audio_transcription=(
                bool(allow_audio_transcription)
                if allow_audio_transcription is not None
                else bool(getattr(settings, "document_allow_audio_transcription", False))
            ),
            enable_plugins=bool(getattr(settings, "document_allow_markitdown_plugins", False)),
            operating_mode=str(operating_mode or getattr(settings, "operating_mode", "local") or "local").lower(),
            offline_lock=str(offline_lock or getattr(settings, "offline_lock", "unlocked") or "unlocked").lower(),
            allowed_domains=list(allowed_domains or []),
            allowed_internal_hosts=list(allowed_internal_hosts or []),
        )


def detect_source_type(
    path: Optional[Path] = None,
    *,
    url: Optional[str] = None,
    mime_type: Optional[str] = None,
    hint: Optional[DocumentFormat] = None,
) -> DocumentFormat:
    """Automatically identify incoming file or URL source type."""
    if hint is not None:
        return hint

    if url:
        parsed = urlparse(url.strip())
        host = (parsed.hostname or "").strip().lower().rstrip(".")
        if host in _YOUTUBE_HOSTS or host.endswith(".youtube.com"):
            return DocumentFormat.YOUTUBE
        if parsed.scheme.lower() in {"http", "https"}:
            return DocumentFormat.URL

    if path is not None:
        ext = path.suffix.lower()
        if ext in _EXTENSION_TO_FORMAT:
            return _EXTENSION_TO_FORMAT[ext]

    if mime_type:
        clean_mime = mime_type.split(";", 1)[0].strip().lower()
        if clean_mime in _MIME_TO_FORMAT:
            return _MIME_TO_FORMAT[clean_mime]
        if clean_mime.startswith("image/"):
            return DocumentFormat.IMAGE
        if clean_mime.startswith("audio/"):
            return DocumentFormat.AUDIO
        if clean_mime.startswith("text/"):
            return DocumentFormat.TEXT

    return DocumentFormat.BINARY


def build_citations(
    chunks: Sequence[DocumentChunk],
    *,
    source: str,
    source_sha256: str,
) -> List[Dict[str, Any]]:
    """Build structured citation records preserving chunk locators and source hash."""
    citations: List[Dict[str, Any]] = []
    for chunk in chunks:
        entry: Dict[str, Any] = {
            "chunk_id": chunk.chunk_id,
            "locator": chunk.locator,
            "source": source,
            "source_sha256": source_sha256,
        }
        for key in ("page", "slide_number", "sheet_name", "paragraph_index", "table_index", "row_index", "heading", "timestamp_range"):
            if key in chunk.metadata and chunk.metadata[key] not in (None, ""):
                entry[key] = chunk.metadata[key]
        citations.append(entry)
    return citations


def split_markdown_into_chunks(
    markdown_text: str,
    *,
    prefix: str = "md",
    max_chunks: int = 500,
    extra_metadata: Optional[Dict[str, Any]] = None,
) -> Tuple[List[DocumentChunk], List[str]]:
    """Split structured Markdown into bounded DocumentChunks with section locators and injection scan."""
    clean = (markdown_text or "").strip()
    if not clean:
        return [], []

    sections: List[Tuple[Optional[str], List[str]]] = []
    current_heading: Optional[str] = None
    current_lines: List[str] = []

    for line in clean.splitlines():
        m = _HEADING_RE.match(line.strip())
        if m and current_lines:
            sections.append((current_heading, current_lines))
            current_heading = m.group(2).strip()
            current_lines = [line]
        else:
            if m and current_heading is None and not current_lines:
                current_heading = m.group(2).strip()
            current_lines.append(line)
    if current_lines:
        sections.append((current_heading, current_lines))

    # If single huge section without headings, split by blank-line blocks
    if len(sections) == 1 and len(clean) > 2500:
        blocks = [b.strip() for b in re.split(r"\n\s*\n", clean) if b.strip()]
        sections = [(sections[0][0], [b]) for b in blocks]

    chunks: List[DocumentChunk] = []
    warnings: List[str] = []
    for idx, (heading, lines) in enumerate(sections, start=1):
        if len(chunks) >= max_chunks:
            warnings.append("chunk_limit_reached")
            break
        block_text = "\n".join(lines).strip()
        if not block_text:
            continue
        warnings.extend(scan_untrusted_document_text(block_text))
        meta = dict(extra_metadata or {})
        meta["section_index"] = idx
        if heading:
            meta["heading"] = heading
        chunks.append(
            DocumentChunk(
                chunk_id=f"{prefix}-s{idx}",
                locator=f"section:{idx}",
                text=block_text,
                metadata=meta,
                trust_level=TrustLevel.UNTRUSTED_DOCUMENT,
                is_authority=False,
            )
        )
    return chunks, sorted(set(warnings))


def sanitize_html_bytes(raw_html: str) -> Tuple[bytes, str, List[str], List[str]]:
    """Strip active tags and hidden DOM from HTML before Markdown conversion."""
    soup = BeautifulSoup(raw_html, "html.parser")
    title = soup.title.string.strip() if soup.title and soup.title.string else ""
    warnings: List[str] = []
    links: List[str] = []

    for tag in soup.find_all(["script", "style", "noscript", "iframe", "object"]):
        if tag.name == "script":
            warnings.append("html_script_tag_stripped")
        tag.decompose()

    for elem in list(soup.find_all(True)):
        style = (elem.get("style") or "").lower().replace(" ", "")
        is_hidden = (
            elem.has_attr("hidden")
            or str(elem.get("aria-hidden", "")).lower() == "true"
            or "display:none" in style
            or "visibility:hidden" in style
        )
        if is_hidden:
            hidden_txt = elem.get_text(" ", strip=True)
            if hidden_txt:
                warnings.extend(scan_untrusted_document_text(hidden_txt))
            warnings.append("hidden_dom_content_stripped")
            elem.decompose()

    for a in soup.find_all("a", href=True):
        links.append(str(a["href"]))

    return str(soup).encode("utf-8"), title, links, sorted(set(warnings))


def _preflight_zip_container(path: Path, fmt: DocumentFormat) -> Tuple[List[str], List[str], Dict[str, Any]]:
    """Run Sunday archive-bomb, XML XXE/DTD, and external relationship safety checks before MarkItDown."""
    warnings: List[str] = []
    links: List[str] = []
    meta: Dict[str, Any] = {}
    try:
        with zipfile.ZipFile(path, "r") as zf:
            warnings.extend(enforce_archive_bounds(zf))
            names = set(zf.namelist())

            if fmt == DocumentFormat.DOCX:
                if "word/document.xml" not in names:
                    raise ToolError("malformed_document", "Missing 'word/document.xml' in DOCX archive")
                enforce_xml_safety(read_zip_member_bounded(zf, "word/document.xml"))
                if "docProps/core.xml" in names:
                    core_root = enforce_xml_safety(read_zip_member_bounded(zf, "docProps/core.xml"))
                    for elem in core_root.iter():
                        lt = elem.tag.split("}", 1)[-1]
                        if lt in {"title", "creator", "subject"} and elem.text:
                            meta[lt] = elem.text
                if "word/_rels/document.xml.rels" in names:
                    rels_root = enforce_xml_safety(read_zip_member_bounded(zf, "word/_rels/document.xml.rels"))
                    for rel in rels_root:
                        if rel.attrib.get("TargetMode") == "External":
                            tgt = rel.attrib.get("Target", "")
                            links.append(tgt)
                            warnings.append(f"external_relationship_not_fetched: {tgt}")
            elif fmt == DocumentFormat.XLSX:
                ws_files = [n for n in names if n.startswith("xl/worksheets/") and n.endswith(".xml")]
                if not ws_files:
                    raise ToolError("malformed_document", "XLSX archive contains no worksheets")
                if "xl/workbook.xml" in names:
                    enforce_xml_safety(read_zip_member_bounded(zf, "xl/workbook.xml"))
            elif fmt == DocumentFormat.PPTX:
                slides = [n for n in names if n.startswith("ppt/slides/") and n.endswith(".xml")]
                if not slides:
                    raise ToolError("malformed_document", "PPTX archive contains no slides")
                for s_name in slides[:10]:
                    enforce_xml_safety(read_zip_member_bounded(zf, s_name))
            elif fmt == DocumentFormat.EPUB:
                if "META-INF/container.xml" in names:
                    enforce_xml_safety(read_zip_member_bounded(zf, "META-INF/container.xml"))
    except zipfile.BadZipFile as exc:
        raise ToolError("malformed_document", f"Invalid {fmt.value.upper()} ZIP container: {exc}") from exc

    return sorted(set(warnings)), links, meta


def _preflight_pdf(path: Path) -> List[str]:
    warnings: List[str] = []
    try:
        raw_head = path.read_bytes()[: 2 * 1024 * 1024]
        for marker in (b"/JavaScript", b"/JS", b"/Launch", b"/EmbeddedFiles", b"/OpenAction"):
            if marker in raw_head:
                warnings.append(
                    f"pdf_active_feature_detected_not_executed: {marker.decode('ascii', errors='ignore')}"
                )
    except OSError:
        pass
    return warnings


class MarkItDownConversionAdapter:
    """Sunday-owned wrapper over Microsoft MarkItDown with strict containment and fallbacks."""

    _ocr_lock = threading.Lock()
    _ocr_engine: Any = None
    _whisper_lock = threading.Lock()
    _whisper_model: Any = None

    @staticmethod
    def is_available() -> bool:
        return importlib.util.find_spec("markitdown") is not None

    @staticmethod
    def _create_client(*, enable_plugins: bool = False) -> Any:
        from markitdown import MarkItDown  # isolated exclusively inside this adapter

        return MarkItDown(enable_plugins=bool(enable_plugins))

    @classmethod
    def _run_local_ocr(cls, path: Path) -> Tuple[str, Dict[str, Any]]:
        """Run local offline RapidOCR on an image path without network egress."""
        from PIL import Image

        try:
            with Image.open(path) as im:
                width, height = im.size
                img_format = im.format or path.suffix.lstrip(".").upper() or "IMAGE"
        except Exception as exc:
            raise ToolError("malformed_document", f"Failed to open image '{path.name}': {exc}") from exc

        meta: Dict[str, Any] = {"width": width, "height": height, "image_format": img_format}
        if importlib.util.find_spec("rapidocr_onnxruntime") is None:
            raise ToolError(
                "capability_unavailable",
                "Local RapidOCR runtime is not installed for image OCR conversion",
            )
        from rapidocr_onnxruntime import RapidOCR

        with cls._ocr_lock:
            if cls._ocr_engine is None:
                cls._ocr_engine = RapidOCR()
            raw_res = cls._ocr_engine(str(path))

        entries: Sequence[Any] = ()
        if isinstance(raw_res, tuple) and len(raw_res) >= 1:
            entries = raw_res[0] or ()
        elif isinstance(raw_res, list):
            entries = raw_res

        lines: List[str] = []
        for entry in entries:
            if isinstance(entry, (list, tuple)) and len(entry) >= 3:
                txt = str(entry[1] or "").strip()
                conf = float(entry[2] or 0.0)
                if txt and conf >= 0.35:
                    lines.append(txt)
        return "\n".join(lines).strip(), meta

    @classmethod
    def _run_local_audio_transcription(cls, path: Path) -> Tuple[str, Dict[str, Any]]:
        """Run local offline Faster-Whisper transcription without network egress."""
        if importlib.util.find_spec("faster_whisper") is None:
            raise ToolError(
                "capability_unavailable",
                "Local Faster-Whisper runtime is not installed for audio transcription",
            )
        from faster_whisper import WhisperModel

        with cls._whisper_lock:
            if cls._whisper_model is None:
                cls._whisper_model = WhisperModel(
                    "base.en",
                    device="cpu",
                    compute_type="int8",
                    cpu_threads=4,
                    local_files_only=True,
                )
            segments, info = cls._whisper_model.transcribe(
                str(path),
                vad_filter=True,
                condition_on_previous_text=False,
                temperature=0.0,
            )
            seg_lines: List[str] = []
            for seg in segments:
                txt = (getattr(seg, "text", "") or "").strip()
                if txt:
                    start = float(getattr(seg, "start", 0.0) or 0.0)
                    end = float(getattr(seg, "end", 0.0) or 0.0)
                    seg_lines.append(f"- [{start:.1f}s - {end:.1f}s] {txt}")
        lang = getattr(info, "language", None) if info is not None else None
        duration = getattr(info, "duration", None) if info is not None else None
        meta: Dict[str, Any] = {}
        if lang:
            meta["language"] = str(lang)
        if duration is not None:
            meta["duration_seconds"] = round(float(duration), 2)
        return "\n".join(seg_lines).strip(), meta

    @classmethod
    def convert_file(
        cls,
        path: Path,
        *,
        format_hint: Optional[DocumentFormat] = None,
        max_chunks: int = 500,
        policy: Optional[DocumentConversionPolicy] = None,
    ) -> ParseDocumentOutput:
        """Convert a local approved file into structured Markdown with provenance and untrusted controls."""
        eff_policy = policy or DocumentConversionPolicy.from_settings()
        enforce_file_size_limit(path, max_bytes=eff_policy.max_bytes)
        fmt = detect_source_type(path, hint=format_hint)
        src_sha = compute_file_sha256(path)
        warnings: List[str] = []
        links: List[str] = []
        meta: Dict[str, Any] = {"converter": "markitdown"}

        if fmt == DocumentFormat.IMAGE:
            if not eff_policy.allow_ocr:
                raise ToolError(
                    "permission_denied",
                    "Image OCR conversion requires explicit allow_ocr permission",
                )
            ocr_text, img_meta = cls._run_local_ocr(path)
            meta.update(img_meta)
            md_body = (
                f"# Image: {path.name}\n\n"
                f"**Format:** {img_meta.get('image_format', 'IMAGE')} ({img_meta.get('width', 0)}x{img_meta.get('height', 0)})\n\n"
                + (f"## Extracted Text\n\n{ocr_text}" if ocr_text else "_No readable text detected in image._")
            )
            warnings.extend(scan_untrusted_document_text(md_body))
            chunk = DocumentChunk(
                chunk_id="image-ocr-1",
                locator="image:ocr",
                text=ocr_text or md_body,
                metadata={**img_meta, "ocr_engine": "rapidocr_local"},
                trust_level=TrustLevel.UNTRUSTED_DOCUMENT,
                is_authority=False,
            )
            chunks = [chunk]
            return ParseDocumentOutput(
                path=str(path),
                format=DocumentFormat.IMAGE,
                source_sha256=src_sha,
                chunks=chunks,
                metadata=meta,
                links=[],
                warnings=sorted(set(warnings)),
                trust_level=TrustLevel.UNTRUSTED_DOCUMENT,
                is_authority=False,
                markdown_content=md_body,
                converter_engine="sunday_local_ocr",
                citations=build_citations(chunks, source=str(path), source_sha256=src_sha),
            )

        if fmt == DocumentFormat.AUDIO:
            if not eff_policy.allow_audio_transcription:
                raise ToolError(
                    "permission_denied",
                    "Audio transcription requires explicit allow_audio_transcription permission",
                )
            transcript, audio_meta = cls._run_local_audio_transcription(path)
            meta.update(audio_meta)
            md_body = (
                f"# Audio Transcript: {path.name}\n\n"
                + (transcript if transcript else "_No speech detected in audio._")
            )
            warnings.extend(scan_untrusted_document_text(md_body))
            chunk = DocumentChunk(
                chunk_id="audio-t1",
                locator="audio:transcript",
                text=transcript or md_body,
                metadata={**audio_meta, "stt_engine": "faster_whisper_local"},
                trust_level=TrustLevel.UNTRUSTED_DOCUMENT,
                is_authority=False,
            )
            chunks = [chunk]
            return ParseDocumentOutput(
                path=str(path),
                format=DocumentFormat.AUDIO,
                source_sha256=src_sha,
                chunks=chunks,
                metadata=meta,
                links=[],
                warnings=sorted(set(warnings)),
                trust_level=TrustLevel.UNTRUSTED_DOCUMENT,
                is_authority=False,
                markdown_content=md_body,
                converter_engine="sunday_local_stt",
                citations=build_citations(chunks, source=str(path), source_sha256=src_sha),
            )

        if not cls.is_available():
            raise ToolError(
                "capability_unavailable",
                "MarkItDown conversion library is not installed",
            )

        if fmt in _ZIP_CONTAINER_FORMATS or path.suffix.lower() in {".docx", ".xlsx", ".pptx", ".epub", ".zip"}:
            z_warn, z_links, z_meta = _preflight_zip_container(path, fmt)
            warnings.extend(z_warn)
            links.extend(z_links)
            meta.update(z_meta)
        elif fmt == DocumentFormat.PDF:
            warnings.extend(_preflight_pdf(path))

        from markitdown._stream_info import StreamInfo

        client = cls._create_client(enable_plugins=eff_policy.enable_plugins)
        try:
            if fmt == DocumentFormat.HTML:
                raw_html = path.read_text(encoding="utf-8", errors="replace")
                clean_html_bytes, title, html_links, html_warn = sanitize_html_bytes(raw_html)
                warnings.extend(html_warn)
                links.extend(html_links)
                if title:
                    meta["title"] = title
                res = client.convert_stream(
                    io.BytesIO(clean_html_bytes),
                    stream_info=StreamInfo(extension=".html", mimetype="text/html", filename=path.name),
                )
            else:
                res = client.convert(str(path))
        except ToolError:
            raise
        except Exception as exc:
            raise ToolError("malformed_document", f"MarkItDown failed to convert '{path.name}': {exc}") from exc

        md_text = (getattr(res, "markdown", None) or getattr(res, "text_content", "") or "").strip()
        if getattr(res, "title", None) and "title" not in meta:
            meta["title"] = str(res.title)

        chunks, chunk_warn = split_markdown_into_chunks(md_text, prefix=fmt.value, max_chunks=max_chunks)
        warnings.extend(chunk_warn)
        warnings.extend(scan_untrusted_document_text(md_text))

        return ParseDocumentOutput(
            path=str(path),
            format=fmt,
            source_sha256=src_sha,
            chunks=chunks,
            metadata=meta,
            links=links,
            warnings=sorted(set(warnings)),
            trust_level=TrustLevel.UNTRUSTED_DOCUMENT,
            is_authority=False,
            markdown_content=md_text,
            converter_engine="markitdown",
            citations=build_citations(chunks, source=str(path), source_sha256=src_sha),
        )

    @classmethod
    def convert_url(
        cls,
        url: str,
        *,
        max_chunks: int = 500,
        policy: Optional[DocumentConversionPolicy] = None,
    ) -> ParseDocumentOutput:
        """Fetch and convert an external URL or YouTube URL into Markdown under network/SSRF policy."""
        eff_policy = policy or DocumentConversionPolicy.from_settings()
        if not eff_policy.allow_network:
            raise ToolError(
                "permission_denied",
                "Network document/URL conversion requires explicit allow_network permission",
            )

        from sunday.browser.network_guard import BrowserNetworkGuard

        if (
            eff_policy.offline_lock == "locked"
            or str(getattr(settings, "offline_lock", "unlocked")).lower() == "locked"
            or BrowserNetworkGuard.is_offline_locked()
        ):
            raise ToolError(
                "offline_lock_blocked",
                "OFFLINE LOCK blocks outbound URL/YouTube conversion",
            )

        guard = BrowserNetworkGuard(
            allowed_domains=eff_policy.allowed_domains or None,
            allowed_internal_hosts=eff_policy.allowed_internal_hosts or None,
            allow_local_files=False,
        )
        normalized_url, _resolved_ips = guard.validate_url(url, resolve_dns=True, require_network_policy=True)

        if eff_policy.operating_mode == "local":
            parsed_u = urlparse(normalized_url)
            host_l = (parsed_u.hostname or "").strip().lower().rstrip(".")
            if host_l not in set(eff_policy.allowed_internal_hosts):
                raise ToolError(
                    "mode_blocked",
                    f"LOCAL operating mode blocks outbound URL conversion for '{normalized_url}'",
                )

        if not cls.is_available():
            raise ToolError("capability_unavailable", "MarkItDown conversion library is not installed")

        fmt = detect_source_type(url=normalized_url)
        client = cls._create_client(enable_plugins=eff_policy.enable_plugins)

        if fmt == DocumentFormat.YOUTUBE:
            try:
                res = client.convert_url(normalized_url)
            except Exception as exc:
                raise ToolError("conversion_failed", f"Failed to extract YouTube transcript: {exc}") from exc
            md_text = (getattr(res, "markdown", None) or getattr(res, "text_content", "") or "").strip()
            src_sha = hashlib.sha256(f"{normalized_url}\n{md_text}".encode("utf-8")).hexdigest()
            meta: Dict[str, Any] = {"converter": "markitdown", "source_url": normalized_url}
            if getattr(res, "title", None):
                meta["title"] = str(res.title)
            warnings = scan_untrusted_document_text(md_text)
            chunk = DocumentChunk(
                chunk_id="youtube-t1",
                locator="youtube:transcript",
                text=md_text,
                metadata={"source_url": normalized_url},
                trust_level=TrustLevel.UNTRUSTED_DOCUMENT,
                is_authority=False,
            )
            chunks = [chunk] if md_text else []
            return ParseDocumentOutput(
                path=normalized_url,
                format=DocumentFormat.YOUTUBE,
                source_sha256=src_sha,
                chunks=chunks,
                metadata=meta,
                links=[normalized_url],
                warnings=sorted(set(warnings)),
                trust_level=TrustLevel.UNTRUSTED_DOCUMENT,
                is_authority=False,
                markdown_content=md_text,
                converter_engine="markitdown",
                source_url=normalized_url,
                citations=build_citations(chunks, source=normalized_url, source_sha256=src_sha),
            )

        # Bounded HTTP fetch with manual redirect re-validation against SSRF/DNS rebinding
        import requests
        from urllib.parse import urljoin
        from markitdown._stream_info import StreamInfo

        current_url = normalized_url
        resp: Optional[requests.Response] = None
        for _hop in range(5):
            guard.validate_url(current_url, resolve_dns=True, require_network_policy=True)
            resp = requests.get(
                current_url,
                stream=True,
                timeout=15,
                allow_redirects=False,
                headers={"User-Agent": "Sunday-Document-Intelligence/1.0"},
            )
            if 300 <= resp.status_code < 400 and resp.headers.get("Location"):
                next_url = urljoin(current_url, resp.headers["Location"])
                resp.close()
                current_url = next_url
                continue
            break

        if resp is None:
            raise ToolError("conversion_failed", f"No response returned for '{normalized_url}'")
        if 300 <= resp.status_code < 400 and resp.headers.get("Location"):
            resp.close()
            raise ToolError("conversion_failed", f"Too many redirects fetching '{normalized_url}'")
        try:
            resp.raise_for_status()
            buf = bytearray()
            for chunk_bytes in resp.iter_content(chunk_size=65536):
                if not chunk_bytes:
                    continue
                buf.extend(chunk_bytes)
                if len(buf) > eff_policy.max_bytes:
                    raise ToolError(
                        "validation_error",
                        f"Downloaded URL payload exceeds safe parser bound ({eff_policy.max_bytes} bytes)",
                    )
            raw_bytes = bytes(buf)
            content_type = (resp.headers.get("Content-Type") or "").split(";", 1)[0].strip().lower()
        except ToolError:
            raise
        except Exception as exc:
            raise ToolError("conversion_failed", f"Failed to fetch URL '{current_url}': {exc}") from exc
        finally:
            resp.close()

        src_sha = hashlib.sha256(raw_bytes).hexdigest()
        warnings: List[str] = []
        links: List[str] = [current_url]
        meta = {"converter": "markitdown", "source_url": current_url, "content_type": content_type}

        url_path = Path(urlparse(current_url).path or "")
        ext = url_path.suffix.lower() or mimetypes.guess_extension(content_type or "") or ".html"
        if content_type in {"text/html", "application/xhtml+xml"} or ext in {".html", ".htm"}:
            clean_bytes, title, html_links, html_warn = sanitize_html_bytes(
                raw_bytes.decode("utf-8", errors="replace")
            )
            warnings.extend(html_warn)
            links.extend(html_links)
            if title:
                meta["title"] = title
            stream_bytes = clean_bytes
            ext = ".html"
            content_type = "text/html"
        else:
            stream_bytes = raw_bytes

        try:
            res = client.convert_stream(
                io.BytesIO(stream_bytes),
                stream_info=StreamInfo(
                    extension=ext,
                    mimetype=content_type or None,
                    filename=url_path.name or f"remote{ext}",
                    url=current_url,
                ),
            )
        except Exception as exc:
            raise ToolError("conversion_failed", f"MarkItDown failed to convert URL '{current_url}': {exc}") from exc

        md_text = (getattr(res, "markdown", None) or getattr(res, "text_content", "") or "").strip()
        if getattr(res, "title", None) and "title" not in meta:
            meta["title"] = str(res.title)

        chunks, chunk_warn = split_markdown_into_chunks(
            md_text,
            prefix="url",
            max_chunks=max_chunks,
            extra_metadata={"source_url": current_url},
        )
        warnings.extend(chunk_warn)
        warnings.extend(scan_untrusted_document_text(md_text))

        return ParseDocumentOutput(
            path=current_url,
            format=DocumentFormat.URL,
            source_sha256=src_sha,
            chunks=chunks,
            metadata=meta,
            links=sorted(set(links)),
            warnings=sorted(set(warnings)),
            trust_level=TrustLevel.UNTRUSTED_DOCUMENT,
            is_authority=False,
            markdown_content=md_text,
            converter_engine="markitdown",
            source_url=current_url,
            citations=build_citations(chunks, source=current_url, source_sha256=src_sha),
        )
