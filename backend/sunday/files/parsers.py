"""Format-specific document adapters for PDF, DOCX, XLSX, PPTX, CSV, HTML, and Markdown/PlainText."""

from __future__ import annotations

import csv
import html
import importlib.util
import io
import mimetypes
from pathlib import Path
import re
import tempfile
from typing import Any, Dict, List, Optional, Tuple
from xml.sax.saxutils import escape as xml_escape
import xml.etree.ElementTree as ET
import zipfile

from sunday.core.config import settings
from sunday.tools.contracts import ToolError

from .contracts import (
    DocumentChunk,
    DocumentFormat,
    GenerateDocumentInput,
    ParseDocumentOutput,
    TrustLevel,
)
from .markitdown_adapter import (
    DocumentConversionPolicy,
    MarkItDownConversionAdapter,
    build_citations,
    detect_source_type,
)
from .path_safety import compute_file_sha256
from .untrusted import (
    DEFAULT_MAX_FILE_BYTES,
    enforce_archive_bounds,
    enforce_file_size_limit,
    enforce_xml_safety,
    read_zip_member_bounded,
    scan_untrusted_document_text,
)

_SLIDE_NUM_RE = re.compile(r"slide(\d+)\.xml$", re.IGNORECASE)
_COL_LETTER_RE = re.compile(r"^([A-Z]+)")


def detect_document_format(
    path: Optional[Path] = None,
    hint: Optional[DocumentFormat] = None,
    *,
    url: Optional[str] = None,
    mime_type: Optional[str] = None,
) -> DocumentFormat:
    return detect_source_type(path, url=url, mime_type=mime_type, hint=hint)


def _col_index_to_letters(idx: int) -> str:
    letters = []
    n = idx + 1
    while n > 0:
        n, rem = divmod(n - 1, 26)
        letters.append(chr(65 + rem))
    return "".join(reversed(letters))


def _col_letters_to_index(col_ref: str) -> int:
    m = _COL_LETTER_RE.match(col_ref)
    if not m:
        return 0
    val = 0
    for ch in m.group(1):
        val = val * 26 + (ord(ch) - 64)
    return max(0, val - 1)


def _local_tag(tag: str) -> str:
    if "}" in tag:
        return tag.split("}", 1)[1]
    return tag


# ---------------------------------------------------------------------------
# PDF Adapter (pypdf + reportlab)
# ---------------------------------------------------------------------------


class PdfDocumentAdapter:
    """Read/generate PDFs using pypdf and reportlab with embedded-script detection."""

    @staticmethod
    def parse(path: Path, *, max_chunks: int = 500) -> ParseDocumentOutput:
        enforce_file_size_limit(path)
        src_sha = compute_file_sha256(path)
        warnings: List[str] = []
        chunks: List[DocumentChunk] = []
        meta: Dict[str, Any] = {}

        try:
            from pypdf import PdfReader

            reader = PdfReader(str(path), strict=False)
        except Exception as exc:
            raise ToolError("malformed_document", f"Failed to parse PDF '{path.name}': {exc}") from exc

        # Detect embedded JavaScript, Launch actions, or OpenAction without executing
        try:
            raw_head = path.read_bytes()[:2 * 1024 * 1024]
            for marker in (b"/JavaScript", b"/JS", b"/Launch", b"/EmbeddedFiles", b"/OpenAction"):
                if marker in raw_head:
                    warnings.append(f"pdf_active_feature_detected_not_executed: {marker.decode('ascii', errors='ignore')}")
        except OSError:
            pass

        if reader.metadata:
            meta = {
                k.lstrip("/"): str(v)
                for k, v in reader.metadata.items()
                if v is not None
            }
        meta["page_count"] = len(reader.pages)

        for idx, page in enumerate(reader.pages, start=1):
            if len(chunks) >= max_chunks:
                warnings.append("chunk_limit_reached")
                break
            try:
                text = (page.extract_text() or "").strip()
            except Exception as exc:
                text = ""
                warnings.append(f"page_{idx}_extraction_warning: {exc}")
            warnings.extend(scan_untrusted_document_text(text))
            chunks.append(
                DocumentChunk(
                    chunk_id=f"pdf-p{idx}",
                    locator=f"page:{idx}",
                    text=text,
                    metadata={"page": idx},
                    trust_level=TrustLevel.UNTRUSTED_DOCUMENT,
                    is_authority=False,
                )
            )

        return ParseDocumentOutput(
            path=str(path),
            format=DocumentFormat.PDF,
            source_sha256=src_sha,
            chunks=chunks,
            metadata=meta,
            links=[],
            warnings=sorted(set(warnings)),
            trust_level=TrustLevel.UNTRUSTED_DOCUMENT,
            is_authority=False,
        )

    @staticmethod
    def generate(req: GenerateDocumentInput, staged_path: Path) -> None:
        from reportlab.lib.pagesizes import letter
        from reportlab.pdfgen import canvas

        c = canvas.Canvas(str(staged_path), pagesize=letter)
        c.setTitle(req.title)
        width, height = letter
        y = height - 60

        def _draw_line(line: str, *, bold: bool = False, size: int = 11) -> None:
            nonlocal y
            if y < 60:
                c.showPage()
                y = height - 60
            c.setFont("Helvetica-Bold" if bold else "Helvetica", size)
            c.drawString(50, y, line[:110])
            y -= (size + 6)

        _draw_line(req.title, bold=True, size=14)
        y -= 6

        for para in req.paragraphs:
            for line in (para.splitlines() or [""]):
                # Wrap long lines deterministically so text extraction preserves words
                while len(line) > 95:
                    _draw_line(line[:95])
                    line = line[95:]
                _draw_line(line)
            y -= 4

        for t_idx, table in enumerate(req.tables, start=1):
            _draw_line(f"Table {t_idx}", bold=True, size=11)
            for row in table:
                _draw_line(" | ".join(str(cell) for cell in row))
            y -= 6

        c.save()


# ---------------------------------------------------------------------------
# DOCX Adapter (ECMA-376 OpenXML)
# ---------------------------------------------------------------------------


class DocxDocumentAdapter:
    """Read and generate ECMA-376 .docx packages safely without executing macros or external links."""

    @staticmethod
    def parse(path: Path, *, max_chunks: int = 500) -> ParseDocumentOutput:
        enforce_file_size_limit(path)
        src_sha = compute_file_sha256(path)
        warnings: List[str] = []
        chunks: List[DocumentChunk] = []
        links: List[str] = []
        meta: Dict[str, Any] = {}

        try:
            with zipfile.ZipFile(path, "r") as zf:
                warnings.extend(enforce_archive_bounds(zf))
                names = set(zf.namelist())
                if "word/document.xml" not in names:
                    raise ToolError("malformed_document", "Missing 'word/document.xml' in DOCX archive")

                if "docProps/core.xml" in names:
                    core_root = enforce_xml_safety(read_zip_member_bounded(zf, "docProps/core.xml"))
                    for elem in core_root.iter():
                        lt = _local_tag(elem.tag)
                        if lt in {"title", "creator", "subject"} and elem.text:
                            meta[lt] = elem.text

                if "word/_rels/document.xml.rels" in names:
                    rels_root = enforce_xml_safety(read_zip_member_bounded(zf, "word/_rels/document.xml.rels"))
                    for rel in rels_root:
                        if rel.attrib.get("TargetMode") == "External":
                            tgt = rel.attrib.get("Target", "")
                            links.append(tgt)
                            warnings.append(f"external_relationship_not_fetched: {tgt}")

                doc_root = enforce_xml_safety(read_zip_member_bounded(zf, "word/document.xml"))
        except zipfile.BadZipFile as exc:
            raise ToolError("malformed_document", f"Invalid DOCX ZIP container: {exc}") from exc

        body = None
        for child in doc_root:
            if _local_tag(child.tag) == "body":
                body = child
                break
        if body is None:
            raise ToolError("malformed_document", "DOCX document.xml missing <w:body>")

        p_idx = 0
        t_idx = 0
        for child in body:
            if len(chunks) >= max_chunks:
                warnings.append("chunk_limit_reached")
                break
            tag = _local_tag(child.tag)
            if tag == "p":
                p_idx += 1
                texts = [t.text for t in child.iter() if _local_tag(t.tag) == "t" and t.text]
                line = "".join(texts).strip()
                if line:
                    warnings.extend(scan_untrusted_document_text(line))
                    chunks.append(
                        DocumentChunk(
                            chunk_id=f"docx-p{p_idx}",
                            locator=f"paragraph:{p_idx}",
                            text=line,
                            metadata={"paragraph_index": p_idx},
                            trust_level=TrustLevel.UNTRUSTED_DOCUMENT,
                            is_authority=False,
                        )
                    )
            elif tag == "tbl":
                t_idx += 1
                rows_data: List[List[str]] = []
                for tr in child:
                    if _local_tag(tr.tag) != "tr":
                        continue
                    row_cells: List[str] = []
                    for tc in tr:
                        if _local_tag(tc.tag) != "tc":
                            continue
                        cell_texts = [t.text for t in tc.iter() if _local_tag(t.tag) == "t" and t.text]
                        row_cells.append("".join(cell_texts).strip())
                    rows_data.append(row_cells)
                table_text = "\n".join(" | ".join(r) for r in rows_data)
                warnings.extend(scan_untrusted_document_text(table_text))
                chunks.append(
                    DocumentChunk(
                        chunk_id=f"docx-t{t_idx}",
                        locator=f"table:{t_idx}",
                        text=table_text,
                        metadata={"table_index": t_idx, "rows": rows_data},
                        trust_level=TrustLevel.UNTRUSTED_DOCUMENT,
                        is_authority=False,
                    )
                )

        meta["paragraph_count"] = p_idx
        meta["table_count"] = t_idx
        return ParseDocumentOutput(
            path=str(path),
            format=DocumentFormat.DOCX,
            source_sha256=src_sha,
            chunks=chunks,
            metadata=meta,
            links=links,
            warnings=sorted(set(warnings)),
            trust_level=TrustLevel.UNTRUSTED_DOCUMENT,
            is_authority=False,
        )

    @staticmethod
    def generate(req: GenerateDocumentInput, staged_path: Path) -> None:
        content_types = (
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
            '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
            '<Default Extension="xml" ContentType="application/xml"/>'
            '<Override PartName="/word/document.xml" '
            'ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"/>'
            '<Override PartName="/docProps/core.xml" '
            'ContentType="application/vnd.openxmlformats-package.core-properties+xml"/>'
            "</Types>"
        )
        root_rels = (
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
            '<Relationship Id="rId1" '
            'Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" '
            'Target="word/document.xml"/>'
            '<Relationship Id="rId2" '
            'Type="http://schemas.openxmlformats.org/package/2006/relationships/metadata/core-properties" '
            'Target="docProps/core.xml"/>'
            "</Relationships>"
        )
        core_xml = (
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<cp:coreProperties xmlns:cp="http://schemas.openxmlformats.org/package/2006/metadata/core-properties" '
            'xmlns:dc="http://purl.org/dc/elements/1.1/">'
            f"<dc:title>{xml_escape(req.title)}</dc:title>"
            "<dc:creator>Sunday</dc:creator>"
            "</cp:coreProperties>"
        )

        body_parts: List[str] = [
            f'<w:p><w:r><w:t xml:space="preserve">{xml_escape(req.title)}</w:t></w:r></w:p>'
        ]
        for para in req.paragraphs:
            body_parts.append(
                f'<w:p><w:r><w:t xml:space="preserve">{xml_escape(para)}</w:t></w:r></w:p>'
            )
        for table in req.tables:
            trs = []
            for row in table:
                tcs = "".join(
                    f'<w:tc><w:p><w:r><w:t xml:space="preserve">{xml_escape(str(cell))}</w:t></w:r></w:p></w:tc>'
                    for cell in row
                )
                trs.append(f"<w:tr>{tcs}</w:tr>")
            body_parts.append(f"<w:tbl>{''.join(trs)}</w:tbl>")

        document_xml = (
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
            f"<w:body>{''.join(body_parts)}<w:sectPr/></w:body>"
            "</w:document>"
        )

        with zipfile.ZipFile(staged_path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
            zf.writestr("[Content_Types].xml", content_types)
            zf.writestr("_rels/.rels", root_rels)
            zf.writestr("docProps/core.xml", core_xml)
            zf.writestr("word/document.xml", document_xml)


# ---------------------------------------------------------------------------
# XLSX Adapter (ECMA-376 SpreadsheetML)
# ---------------------------------------------------------------------------


class XlsxDocumentAdapter:
    """Read and generate .xlsx workbooks, inspecting formulas as inert strings without execution."""

    @staticmethod
    def parse(path: Path, *, max_chunks: int = 500) -> ParseDocumentOutput:
        enforce_file_size_limit(path)
        src_sha = compute_file_sha256(path)
        warnings: List[str] = []
        chunks: List[DocumentChunk] = []
        meta: Dict[str, Any] = {}

        try:
            with zipfile.ZipFile(path, "r") as zf:
                warnings.extend(enforce_archive_bounds(zf))
                names = set(zf.namelist())

                shared_strings: List[str] = []
                if "xl/sharedStrings.xml" in names:
                    ss_root = enforce_xml_safety(read_zip_member_bounded(zf, "xl/sharedStrings.xml"))
                    for si in ss_root:
                        if _local_tag(si.tag) == "si":
                            parts = [t.text for t in si.iter() if _local_tag(t.tag) == "t" and t.text]
                            shared_strings.append("".join(parts))

                rel_targets: Dict[str, str] = {}
                if "xl/_rels/workbook.xml.rels" in names:
                    rels_root = enforce_xml_safety(read_zip_member_bounded(zf, "xl/_rels/workbook.xml.rels"))
                    for rel in rels_root:
                        rid = rel.attrib.get("Id")
                        tgt = rel.attrib.get("Target", "").lstrip("/")
                        if tgt.startswith("./"):
                            tgt = tgt[2:]
                        if rid and tgt:
                            rel_targets[rid] = tgt if tgt.startswith("xl/") else f"xl/{tgt}"

                sheet_specs: List[Tuple[str, str]] = []
                if "xl/workbook.xml" in names:
                    wb_root = enforce_xml_safety(read_zip_member_bounded(zf, "xl/workbook.xml"))
                    for elem in wb_root.iter():
                        if _local_tag(elem.tag) == "sheet":
                            sname = elem.attrib.get("name", "Sheet")
                            rid = next(
                                (v for k, v in elem.attrib.items() if _local_tag(k) == "id" or k.endswith("}id")),
                                "",
                            )
                            target = rel_targets.get(rid)
                            if target and target in names:
                                sheet_specs.append((sname, target))

                if not sheet_specs:
                    ws_files = sorted(n for n in names if n.startswith("xl/worksheets/") and n.endswith(".xml"))
                    sheet_specs = [(Path(w).stem, w) for w in ws_files]

                if not sheet_specs:
                    raise ToolError("malformed_document", "XLSX archive contains no worksheets")

                for idx, (sheet_name, member) in enumerate(sheet_specs, start=1):
                    if len(chunks) >= max_chunks:
                        warnings.append("chunk_limit_reached")
                        break
                    ws_root = enforce_xml_safety(read_zip_member_bounded(zf, member))
                    rows_out: List[List[str]] = []
                    formulas: Dict[str, str] = {}
                    for elem in ws_root.iter():
                        if _local_tag(elem.tag) != "row":
                            continue
                        row_cells: Dict[int, str] = {}
                        max_col = -1
                        for cell in elem:
                            if _local_tag(cell.tag) != "c":
                                continue
                            ref = cell.attrib.get("r", "")
                            col_idx = _col_letters_to_index(ref) if ref else (max_col + 1)
                            max_col = max(max_col, col_idx)
                            ctype = cell.attrib.get("t", "")
                            val_text = ""
                            for sub in cell:
                                st = _local_tag(sub.tag)
                                if st == "f" and sub.text:
                                    formulas[ref or f"R{len(rows_out)+1}C{col_idx+1}"] = sub.text
                                elif st == "v" and sub.text is not None:
                                    if ctype == "s":
                                        try:
                                            val_text = shared_strings[int(sub.text)]
                                        except (ValueError, IndexError):
                                            val_text = sub.text
                                    else:
                                        val_text = sub.text
                                elif st == "is":
                                    parts = [t.text for t in sub.iter() if _local_tag(t.tag) == "t" and t.text]
                                    val_text = "".join(parts)
                            if not val_text and ref in formulas:
                                val_text = f"={formulas[ref]}"
                            row_cells[col_idx] = val_text
                        if max_col >= 0:
                            rows_out.append([row_cells.get(c, "") for c in range(max_col + 1)])

                    sheet_text = "\n".join(" | ".join(r) for r in rows_out)
                    warnings.extend(scan_untrusted_document_text(sheet_text))
                    chunks.append(
                        DocumentChunk(
                            chunk_id=f"xlsx-s{idx}",
                            locator=f"sheet:{sheet_name}",
                            text=sheet_text,
                            metadata={"sheet_name": sheet_name, "rows": rows_out, "formulas": formulas},
                            trust_level=TrustLevel.UNTRUSTED_DOCUMENT,
                            is_authority=False,
                        )
                    )
                meta["sheet_count"] = len(sheet_specs)
                meta["sheet_names"] = [s[0] for s in sheet_specs]
        except zipfile.BadZipFile as exc:
            raise ToolError("malformed_document", f"Invalid XLSX ZIP container: {exc}") from exc

        return ParseDocumentOutput(
            path=str(path),
            format=DocumentFormat.XLSX,
            source_sha256=src_sha,
            chunks=chunks,
            metadata=meta,
            links=[],
            warnings=sorted(set(warnings)),
            trust_level=TrustLevel.UNTRUSTED_DOCUMENT,
            is_authority=False,
        )

    @staticmethod
    def generate(req: GenerateDocumentInput, staged_path: Path) -> None:
        sheets = list(req.sheets)
        if not sheets:
            rows = list(req.rows)
            if req.headers:
                rows = [req.headers] + rows
            sheets = [{"name": "Sheet1", "rows": rows or [[req.title]]}]

        sheet_overrides = "".join(
            f'<Override PartName="/xl/worksheets/sheet{i}.xml" '
            'ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"/>'
            for i in range(1, len(sheets) + 1)
        )
        content_types = (
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
            '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
            '<Default Extension="xml" ContentType="application/xml"/>'
            '<Override PartName="/xl/workbook.xml" '
            'ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml"/>'
            f"{sheet_overrides}"
            "</Types>"
        )
        root_rels = (
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
            '<Relationship Id="rId1" '
            'Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" '
            'Target="xl/workbook.xml"/>'
            "</Relationships>"
        )
        wb_sheets_xml = []
        wb_rels_xml = []
        for i, spec in enumerate(sheets, start=1):
            sname = str(spec.get("name") or f"Sheet{i}")[:31]
            wb_sheets_xml.append(f'<sheet name="{xml_escape(sname)}" sheetId="{i}" r:id="rId{i}"/>')
            wb_rels_xml.append(
                f'<Relationship Id="rId{i}" '
                'Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet" '
                f'Target="worksheets/sheet{i}.xml"/>'
            )

        workbook_xml = (
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" '
            'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">'
            f"<sheets>{''.join(wb_sheets_xml)}</sheets>"
            "</workbook>"
        )
        workbook_rels_xml = (
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
            f"{''.join(wb_rels_xml)}"
            "</Relationships>"
        )

        with zipfile.ZipFile(staged_path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
            zf.writestr("[Content_Types].xml", content_types)
            zf.writestr("_rels/.rels", root_rels)
            zf.writestr("xl/workbook.xml", workbook_xml)
            zf.writestr("xl/_rels/workbook.xml.rels", workbook_rels_xml)

            for i, spec in enumerate(sheets, start=1):
                rows_in: List[List[Any]] = list(spec.get("rows") or [])
                headers = spec.get("headers") or []
                if headers:
                    rows_in = [list(headers)] + rows_in
                formulas: Dict[str, str] = dict(spec.get("formulas") or {})

                row_xml_parts: List[str] = []
                for r_idx, row in enumerate(rows_in, start=1):
                    cells_xml: List[str] = []
                    for c_idx, val in enumerate(row):
                        ref = f"{_col_index_to_letters(c_idx)}{r_idx}"
                        formula = formulas.get(ref)
                        if isinstance(val, str) and val.startswith("="):
                            formula = val[1:]
                        if formula is not None:
                            cells_xml.append(f'<c r="{ref}"><f>{xml_escape(formula)}</f><v>0</v></c>')
                        elif isinstance(val, (int, float)) and not isinstance(val, bool):
                            cells_xml.append(f'<c r="{ref}" t="n"><v>{val}</v></c>')
                        else:
                            cells_xml.append(
                                f'<c r="{ref}" t="inlineStr"><is><t>{xml_escape(str(val))}</t></is></c>'
                            )
                    row_xml_parts.append(f'<row r="{r_idx}">{"".join(cells_xml)}</row>')

                ws_xml = (
                    '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
                    '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
                    f"<sheetData>{''.join(row_xml_parts)}</sheetData>"
                    "</worksheet>"
                )
                zf.writestr(f"xl/worksheets/sheet{i}.xml", ws_xml)


# ---------------------------------------------------------------------------
# PPTX Adapter (ECMA-376 PresentationML)
# ---------------------------------------------------------------------------


class PptxDocumentAdapter:
    """Read and generate .pptx slide decks including speaker notes."""

    @staticmethod
    def parse(path: Path, *, max_chunks: int = 500) -> ParseDocumentOutput:
        enforce_file_size_limit(path)
        src_sha = compute_file_sha256(path)
        warnings: List[str] = []
        chunks: List[DocumentChunk] = []
        meta: Dict[str, Any] = {}

        try:
            with zipfile.ZipFile(path, "r") as zf:
                warnings.extend(enforce_archive_bounds(zf))
                names = set(zf.namelist())
                slide_files: List[Tuple[int, str]] = []
                for n in names:
                    if n.startswith("ppt/slides/") and n.endswith(".xml"):
                        m = _SLIDE_NUM_RE.search(n)
                        num = int(m.group(1)) if m else 999999
                        slide_files.append((num, n))
                slide_files.sort(key=lambda item: item[0])
                if not slide_files:
                    raise ToolError("malformed_document", "PPTX archive contains no slides")

                for num, s_member in slide_files:
                    if len(chunks) >= max_chunks:
                        warnings.append("chunk_limit_reached")
                        break
                    s_root = enforce_xml_safety(read_zip_member_bounded(zf, s_member))
                    texts = [t.text.strip() for t in s_root.iter() if _local_tag(t.tag) == "t" and t.text and t.text.strip()]

                    notes_text = ""
                    rels_member = f"ppt/slides/_rels/{Path(s_member).name}.rels"
                    if rels_member in names:
                        rels_root = enforce_xml_safety(read_zip_member_bounded(zf, rels_member))
                        for rel in rels_root:
                            rtype = rel.attrib.get("Type", "")
                            tgt = rel.attrib.get("Target", "")
                            if "notesSlide" in rtype and tgt:
                                resolved_note = str(Path("ppt/slides", tgt)).replace("\\", "/")
                                # Resolve simple '../notesSlides/notesSlide1.xml' safely within archive
                                note_parts = []
                                for part in resolved_note.split("/"):
                                    if part == "..":
                                        if note_parts:
                                            note_parts.pop()
                                    elif part and part != ".":
                                        note_parts.append(part)
                                note_member = "/".join(note_parts)
                                if note_member in names:
                                    n_root = enforce_xml_safety(read_zip_member_bounded(zf, note_member))
                                    n_texts = [
                                        t.text.strip()
                                        for t in n_root.iter()
                                        if _local_tag(t.tag) == "t" and t.text and t.text.strip()
                                    ]
                                    notes_text = " ".join(n_texts)

                    combined = "\n".join(texts)
                    if notes_text:
                        combined = f"{combined}\n[Speaker Notes] {notes_text}".strip()
                    warnings.extend(scan_untrusted_document_text(combined))
                    chunks.append(
                        DocumentChunk(
                            chunk_id=f"pptx-s{num}",
                            locator=f"slide:{num}",
                            text=combined,
                            metadata={"slide_number": num, "speaker_notes": notes_text},
                            trust_level=TrustLevel.UNTRUSTED_DOCUMENT,
                            is_authority=False,
                        )
                    )
                meta["slide_count"] = len(slide_files)
        except zipfile.BadZipFile as exc:
            raise ToolError("malformed_document", f"Invalid PPTX ZIP container: {exc}") from exc

        return ParseDocumentOutput(
            path=str(path),
            format=DocumentFormat.PPTX,
            source_sha256=src_sha,
            chunks=chunks,
            metadata=meta,
            links=[],
            warnings=sorted(set(warnings)),
            trust_level=TrustLevel.UNTRUSTED_DOCUMENT,
            is_authority=False,
        )

    @staticmethod
    def generate(req: GenerateDocumentInput, staged_path: Path) -> None:
        slides = list(req.slides)
        if not slides:
            slides = [{"title": req.title, "bullets": list(req.paragraphs), "notes": ""}]

        slide_overrides = []
        pres_slide_ids = []
        pres_rels = []
        for i in range(1, len(slides) + 1):
            slide_overrides.append(
                f'<Override PartName="/ppt/slides/slide{i}.xml" '
                'ContentType="application/vnd.openxmlformats-officedocument.presentationml.slide+xml"/>'
            )
            if slides[i - 1].get("notes"):
                slide_overrides.append(
                    f'<Override PartName="/ppt/notesSlides/notesSlide{i}.xml" '
                    'ContentType="application/vnd.openxmlformats-officedocument.presentationml.notesSlide+xml"/>'
                )
            pres_slide_ids.append(f'<p:sldId id="{255 + i}" r:id="rId{i}"/>')
            pres_rels.append(
                f'<Relationship Id="rId{i}" '
                'Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/slide" '
                f'Target="slides/slide{i}.xml"/>'
            )

        content_types = (
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
            '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
            '<Default Extension="xml" ContentType="application/xml"/>'
            '<Override PartName="/ppt/presentation.xml" '
            'ContentType="application/vnd.openxmlformats-officedocument.presentationml.presentation.main+xml"/>'
            f"{''.join(slide_overrides)}"
            "</Types>"
        )
        root_rels = (
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
            '<Relationship Id="rId1" '
            'Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" '
            'Target="ppt/presentation.xml"/>'
            "</Relationships>"
        )
        presentation_xml = (
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<p:presentation xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main" '
            'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships" '
            'xmlns:p="http://schemas.openxmlformats.org/presentationml/2006/main">'
            f"<p:sldIdLst>{''.join(pres_slide_ids)}</p:sldIdLst>"
            "</p:presentation>"
        )
        presentation_rels = (
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
            f"{''.join(pres_rels)}"
            "</Relationships>"
        )

        with zipfile.ZipFile(staged_path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
            zf.writestr("[Content_Types].xml", content_types)
            zf.writestr("_rels/.rels", root_rels)
            zf.writestr("ppt/presentation.xml", presentation_xml)
            zf.writestr("ppt/_rels/presentation.xml.rels", presentation_rels)

            for i, s in enumerate(slides, start=1):
                stitle = str(s.get("title") or f"Slide {i}")
                bullets = [str(b) for b in (s.get("bullets") or [])]
                notes = str(s.get("notes") or "")

                paras_xml = [f"<a:p><a:r><a:t>{xml_escape(stitle)}</a:t></a:r></a:p>"]
                for b in bullets:
                    paras_xml.append(f"<a:p><a:r><a:t>{xml_escape(b)}</a:t></a:r></a:p>")

                slide_xml = (
                    '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
                    '<p:sld xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main" '
                    'xmlns:p="http://schemas.openxmlformats.org/presentationml/2006/main">'
                    "<p:cSld><p:spTree>"
                    "<p:sp><p:txBody><a:bodyPr/>"
                    f"{''.join(paras_xml)}"
                    "</p:txBody></p:sp>"
                    "</p:spTree></p:cSld></p:sld>"
                )
                zf.writestr(f"ppt/slides/slide{i}.xml", slide_xml)

                if notes:
                    s_rel_xml = (
                        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
                        '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
                        '<Relationship Id="rId1" '
                        'Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/notesSlide" '
                        f'Target="../notesSlides/notesSlide{i}.xml"/>'
                        "</Relationships>"
                    )
                    note_xml = (
                        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
                        '<p:notes xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main" '
                        'xmlns:p="http://schemas.openxmlformats.org/presentationml/2006/main">'
                        "<p:cSld><p:spTree><p:sp><p:txBody><a:bodyPr/>"
                        f"<a:p><a:r><a:t>{xml_escape(notes)}</a:t></a:r></a:p>"
                        "</p:txBody></p:sp></p:spTree></p:cSld></p:notes>"
                    )
                    zf.writestr(f"ppt/slides/_rels/slide{i}.xml.rels", s_rel_xml)
                    zf.writestr(f"ppt/notesSlides/notesSlide{i}.xml", note_xml)


# ---------------------------------------------------------------------------
# CSV, HTML, and Plain Text / Markdown Adapters
# ---------------------------------------------------------------------------


class CsvDocumentAdapter:
    """Parse and generate CSV files using standard library csv with formula-injection warnings."""

    @staticmethod
    def parse(path: Path, *, max_chunks: int = 500) -> ParseDocumentOutput:
        enforce_file_size_limit(path)
        src_sha = compute_file_sha256(path)
        warnings: List[str] = []
        chunks: List[DocumentChunk] = []

        raw = path.read_text(encoding="utf-8", errors="replace")
        reader = csv.reader(io.StringIO(raw))
        rows = list(reader)
        headers = rows[0] if rows else []

        for r_idx, row in enumerate(rows, start=1):
            if len(chunks) >= max_chunks:
                warnings.append("chunk_limit_reached")
                break
            for cell in row:
                if cell and cell[0] in ("=", "+", "-", "@"):
                    warnings.append(f"csv_formula_prefix_inert_warning: row {r_idx}")
                    break
            row_text = " | ".join(row)
            warnings.extend(scan_untrusted_document_text(row_text))
            chunks.append(
                DocumentChunk(
                    chunk_id=f"csv-r{r_idx}",
                    locator=f"row:{r_idx}",
                    text=row_text,
                    metadata={"row_index": r_idx, "cells": row},
                    trust_level=TrustLevel.UNTRUSTED_DOCUMENT,
                    is_authority=False,
                )
            )

        return ParseDocumentOutput(
            path=str(path),
            format=DocumentFormat.CSV,
            source_sha256=src_sha,
            chunks=chunks,
            metadata={"row_count": len(rows), "headers": headers},
            links=[],
            warnings=sorted(set(warnings)),
            trust_level=TrustLevel.UNTRUSTED_DOCUMENT,
            is_authority=False,
        )

    @staticmethod
    def generate(req: GenerateDocumentInput, staged_path: Path) -> None:
        buf = io.StringIO()
        writer = csv.writer(buf, lineterminator="\n")
        if req.headers:
            writer.writerow(req.headers)
        for row in req.rows:
            writer.writerow(row)
        staged_path.write_text(buf.getvalue(), encoding="utf-8")


class HtmlDocumentAdapter:
    """Extract visible content and links using BeautifulSoup while stripping scripts and hidden DOM."""

    @staticmethod
    def parse(path: Path, *, max_chunks: int = 500) -> ParseDocumentOutput:
        enforce_file_size_limit(path)
        src_sha = compute_file_sha256(path)
        warnings: List[str] = []
        chunks: List[DocumentChunk] = []
        links: List[str] = []

        from bs4 import BeautifulSoup

        raw = path.read_text(encoding="utf-8", errors="replace")
        soup = BeautifulSoup(raw, "html.parser")
        title = soup.title.string.strip() if soup.title and soup.title.string else ""

        # Strip active and hidden elements before extraction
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

        visible_text = soup.get_text("\n", strip=True)
        warnings.extend(scan_untrusted_document_text(visible_text))

        lines = [ln.strip() for ln in visible_text.splitlines() if ln.strip()]
        for idx, line in enumerate(lines[:max_chunks], start=1):
            chunks.append(
                DocumentChunk(
                    chunk_id=f"html-s{idx}",
                    locator=f"section:{idx}",
                    text=line,
                    metadata={"line": idx},
                    trust_level=TrustLevel.UNTRUSTED_DOCUMENT,
                    is_authority=False,
                )
            )

        return ParseDocumentOutput(
            path=str(path),
            format=DocumentFormat.HTML,
            source_sha256=src_sha,
            chunks=chunks,
            metadata={"title": title, "visible_line_count": len(lines)},
            links=links,
            warnings=sorted(set(warnings)),
            trust_level=TrustLevel.UNTRUSTED_DOCUMENT,
            is_authority=False,
        )

    @staticmethod
    def generate(req: GenerateDocumentInput, staged_path: Path) -> None:
        if req.html_body:
            body_html = req.html_body
        else:
            p_html = "\n".join(f"<p>{html.escape(p)}</p>" for p in req.paragraphs)
            body_html = f"<h1>{html.escape(req.title)}</h1>\n{p_html}"
        doc = (
            "<!DOCTYPE html>\n<html><head><meta charset=\"utf-8\">"
            f"<title>{html.escape(req.title)}</title></head>"
            f"<body>{body_html}</body></html>\n"
        )
        staged_path.write_text(doc, encoding="utf-8")


class PlainTextMarkdownAdapter:
    """Parse and generate plain text and Markdown documents with section provenance."""

    @staticmethod
    def parse(path: Path, *, fmt: DocumentFormat = DocumentFormat.TEXT, max_chunks: int = 500) -> ParseDocumentOutput:
        enforce_file_size_limit(path)
        src_sha = compute_file_sha256(path)
        raw = path.read_text(encoding="utf-8", errors="replace")
        warnings = scan_untrusted_document_text(raw)
        chunks: List[DocumentChunk] = []

        blocks = [b.strip() for b in re.split(r"\n\s*\n", raw) if b.strip()]
        if not blocks and raw.strip():
            blocks = [raw.strip()]
        for idx, block in enumerate(blocks[:max_chunks], start=1):
            chunks.append(
                DocumentChunk(
                    chunk_id=f"{fmt.value}-b{idx}",
                    locator=f"section:{idx}",
                    text=block,
                    metadata={"section_index": idx},
                    trust_level=TrustLevel.UNTRUSTED_DOCUMENT,
                    is_authority=False,
                )
            )

        return ParseDocumentOutput(
            path=str(path),
            format=fmt,
            source_sha256=src_sha,
            chunks=chunks,
            metadata={"line_count": len(raw.splitlines()), "char_count": len(raw)},
            links=[],
            warnings=sorted(set(warnings)),
            trust_level=TrustLevel.UNTRUSTED_DOCUMENT,
            is_authority=False,
        )

    @staticmethod
    def generate(req: GenerateDocumentInput, staged_path: Path, *, fmt: DocumentFormat) -> None:
        parts: List[str] = []
        if fmt == DocumentFormat.MARKDOWN:
            parts.append(f"# {req.title}")
            parts.extend(req.paragraphs)
            for table in req.tables:
                if table:
                    parts.append("| " + " | ".join(str(c) for c in table[0]) + " |")
                    parts.append("| " + " | ".join("---" for _ in table[0]) + " |")
                    for r in table[1:]:
                        parts.append("| " + " | ".join(str(c) for c in r) + " |")
        else:
            parts.append(req.title)
            parts.extend(req.paragraphs)
        staged_path.write_text("\n\n".join(parts) + "\n", encoding="utf-8")


class OptionalDoclingAdapter:
    """Optional, sandboxed Docling parser bridge (never imported unless explicitly installed and requested)."""

    @staticmethod
    def is_available() -> bool:
        return importlib.util.find_spec("docling") is not None

    @staticmethod
    def parse(path: Path, *, max_chunks: int = 500) -> ParseDocumentOutput:
        if not OptionalDoclingAdapter.is_available():
            raise ToolError(
                "capability_unavailable",
                "Optional Docling parser is not installed; use standard lightweight format adapters",
            )
        from docling.document_converter import DocumentConverter  # type: ignore

        enforce_file_size_limit(path)
        src_sha = compute_file_sha256(path)
        converter = DocumentConverter()
        result = converter.convert(str(path))
        md_text = result.document.export_to_markdown()
        warnings = scan_untrusted_document_text(md_text)
        chunks = [
            DocumentChunk(
                chunk_id="docling-s1",
                locator="section:1",
                text=md_text,
                metadata={"parser": "docling"},
                trust_level=TrustLevel.UNTRUSTED_DOCUMENT,
                is_authority=False,
            )
        ][:max_chunks]
        return ParseDocumentOutput(
            path=str(path),
            format=detect_document_format(path),
            source_sha256=src_sha,
            chunks=chunks,
            metadata={"parser": "docling"},
            links=[],
            warnings=warnings,
            trust_level=TrustLevel.UNTRUSTED_DOCUMENT,
            is_authority=False,
        )


def _rows_to_markdown_table(rows: List[List[Any]]) -> str:
    if not rows:
        return ""
    width = max((len(r) for r in rows), default=0)
    if width == 0:
        return ""
    norm = [
        [str(r[c]).replace("|", "\\|").replace("\n", " ").strip() if c < len(r) else "" for c in range(width)]
        for r in rows
    ]
    header = "| " + " | ".join(norm[0]) + " |"
    sep = "| " + " | ".join("---" for _ in range(width)) + " |"
    body = ["| " + " | ".join(r) + " |" for r in norm[1:]]
    return "\n".join([header, sep, *body])


def _build_markdown_from_native(parsed: ParseDocumentOutput) -> str:
    """Synthesize structured Markdown from native Sunday chunks when MarkItDown is disabled or falls back."""
    parts: List[str] = []
    title = str(parsed.metadata.get("title") or "").strip()
    if title:
        parts.append(f"# {title}")

    if parsed.format == DocumentFormat.CSV:
        rows = [c.metadata.get("cells", []) for c in parsed.chunks if c.metadata.get("cells")]
        if rows:
            parts.append(_rows_to_markdown_table(rows))
            return "\n\n".join(parts).strip()

    for chunk in parsed.chunks:
        loc = chunk.locator or ""
        if parsed.format == DocumentFormat.PDF and loc.startswith("page:"):
            parts.append(f"## Page {loc.split(':', 1)[1]}\n\n{chunk.text}")
        elif parsed.format == DocumentFormat.PPTX and loc.startswith("slide:"):
            parts.append(f"## Slide {loc.split(':', 1)[1]}\n\n{chunk.text}")
        elif parsed.format == DocumentFormat.XLSX and "rows" in chunk.metadata:
            sheet_name = chunk.metadata.get("sheet_name") or loc
            tbl = _rows_to_markdown_table(chunk.metadata.get("rows") or [])
            parts.append(f"## Sheet: {sheet_name}\n\n{tbl or chunk.text}")
        elif parsed.format == DocumentFormat.DOCX and "rows" in chunk.metadata:
            tbl = _rows_to_markdown_table(chunk.metadata.get("rows") or [])
            parts.append(tbl or chunk.text)
        else:
            parts.append(chunk.text)
    return "\n\n".join(p for p in parts if p).strip()


def _run_native_adapter(
    path: Path,
    *,
    fmt: DocumentFormat,
    max_chunks: int = 500,
) -> ParseDocumentOutput:
    if fmt == DocumentFormat.PDF:
        return PdfDocumentAdapter.parse(path, max_chunks=max_chunks)
    if fmt == DocumentFormat.DOCX:
        return DocxDocumentAdapter.parse(path, max_chunks=max_chunks)
    if fmt == DocumentFormat.XLSX:
        return XlsxDocumentAdapter.parse(path, max_chunks=max_chunks)
    if fmt == DocumentFormat.PPTX:
        return PptxDocumentAdapter.parse(path, max_chunks=max_chunks)
    if fmt == DocumentFormat.CSV:
        return CsvDocumentAdapter.parse(path, max_chunks=max_chunks)
    if fmt == DocumentFormat.HTML:
        return HtmlDocumentAdapter.parse(path, max_chunks=max_chunks)
    if fmt in {DocumentFormat.MARKDOWN, DocumentFormat.TEXT}:
        return PlainTextMarkdownAdapter.parse(path, fmt=fmt, max_chunks=max_chunks)
    raise ToolError("validation_error", f"Unsupported document format for parsing: '{fmt.value}'")


def parse_document_file(
    path: Path,
    *,
    format_hint: Optional[DocumentFormat] = None,
    max_chunks: int = 500,
    use_docling: bool = False,
    prefer_markitdown: bool = True,
    allow_ocr: Optional[bool] = None,
    allow_audio_transcription: Optional[bool] = None,
    policy: Optional[DocumentConversionPolicy] = None,
) -> ParseDocumentOutput:
    """Automatically detect source type and convert to structured Markdown with native Sunday fallbacks."""
    fmt = detect_document_format(path, format_hint)
    if use_docling:
        out = OptionalDoclingAdapter.parse(path, max_chunks=max_chunks)
        md_val = out.chunks[0].text if out.chunks else ""
        return out.model_copy(
            update={
                "markdown_content": md_val,
                "converter_engine": "docling",
                "citations": build_citations(out.chunks, source=str(path), source_sha256=out.source_sha256),
            }
        )

    eff_policy = policy or DocumentConversionPolicy.from_settings(
        allow_ocr=allow_ocr,
        allow_audio_transcription=allow_audio_transcription,
    )

    # MarkItDown-backed extended source types (permission-gated for OCR/audio)
    if fmt in {DocumentFormat.IMAGE, DocumentFormat.AUDIO, DocumentFormat.EPUB, DocumentFormat.ARCHIVE}:
        return MarkItDownConversionAdapter.convert_file(
            path,
            format_hint=fmt,
            max_chunks=max_chunks,
            policy=eff_policy,
        )

    # Standard document formats: preserve Sunday's native structural/security validation and locators,
    # enriching automatically with MarkItDown Markdown output and falling back cleanly if unavailable.
    if fmt in {
        DocumentFormat.PDF,
        DocumentFormat.DOCX,
        DocumentFormat.XLSX,
        DocumentFormat.PPTX,
        DocumentFormat.CSV,
        DocumentFormat.HTML,
        DocumentFormat.MARKDOWN,
        DocumentFormat.TEXT,
    }:
        native_out = _run_native_adapter(path, fmt=fmt, max_chunks=max_chunks)
        markitdown_enabled = bool(getattr(settings, "document_markitdown_enabled", True))
        if prefer_markitdown and markitdown_enabled and fmt not in {DocumentFormat.MARKDOWN, DocumentFormat.TEXT}:
            if MarkItDownConversionAdapter.is_available():
                try:
                    md_out = MarkItDownConversionAdapter.convert_file(
                        path,
                        format_hint=fmt,
                        max_chunks=max_chunks,
                        policy=eff_policy,
                    )
                    if md_out.markdown_content.strip():
                        final_chunks = native_out.chunks or md_out.chunks
                        seen_links = list(native_out.links)
                        for lnk in md_out.links:
                            if lnk not in seen_links:
                                seen_links.append(lnk)
                        merged_meta = dict(native_out.metadata)
                        for k, v in md_out.metadata.items():
                            if k not in merged_meta:
                                merged_meta[k] = v
                        merged_warnings = sorted(set(native_out.warnings) | set(md_out.warnings))
                        return native_out.model_copy(
                            update={
                                "chunks": final_chunks,
                                "metadata": merged_meta,
                                "links": seen_links,
                                "warnings": merged_warnings,
                                "markdown_content": md_out.markdown_content,
                                "converter_engine": "markitdown+native_provenance",
                                "citations": build_citations(
                                    final_chunks,
                                    source=str(path),
                                    source_sha256=native_out.source_sha256,
                                ),
                            }
                        )
                    fallback_warn = sorted(set(native_out.warnings) | {"markitdown_fallback_to_native"})
                except Exception:
                    fallback_warn = sorted(set(native_out.warnings) | {"markitdown_fallback_to_native"})
            else:
                fallback_warn = sorted(set(native_out.warnings) | {"markitdown_fallback_to_native"})

            native_md = _build_markdown_from_native(native_out)
            return native_out.model_copy(
                update={
                    "warnings": fallback_warn,
                    "markdown_content": native_md,
                    "converter_engine": "native",
                    "citations": build_citations(
                        native_out.chunks,
                        source=str(path),
                        source_sha256=native_out.source_sha256,
                    ),
                }
            )

        native_md = _build_markdown_from_native(native_out)
        return native_out.model_copy(
            update={
                "markdown_content": native_md,
                "converter_engine": "native",
                "citations": build_citations(
                    native_out.chunks,
                    source=str(path),
                    source_sha256=native_out.source_sha256,
                ),
            }
        )

    raise ToolError("validation_error", f"Unsupported document format for parsing: '{fmt.value}'")


def parse_document_bytes(
    data: bytes,
    *,
    filename: str,
    mime_type: Optional[str] = None,
    format_hint: Optional[DocumentFormat] = None,
    max_chunks: int = 500,
    prefer_markitdown: bool = True,
    allow_ocr: Optional[bool] = None,
    allow_audio_transcription: Optional[bool] = None,
    policy: Optional[DocumentConversionPolicy] = None,
) -> ParseDocumentOutput:
    """Convert uploaded in-memory file bytes into structured Markdown without requiring persistent disk storage."""
    if len(data) > DEFAULT_MAX_FILE_BYTES:
        raise ToolError(
            "validation_error",
            f"Uploaded payload size {len(data)} bytes exceeds safe parser bound ({DEFAULT_MAX_FILE_BYTES} bytes)",
            details={"size_bytes": len(data), "max_bytes": DEFAULT_MAX_FILE_BYTES},
        )

    safe_name = Path(filename or "attachment").name or "attachment"
    fmt = detect_document_format(Path(safe_name), format_hint, mime_type=mime_type)
    suffix = Path(safe_name).suffix.lower()
    if not suffix:
        suffix = mimetypes.guess_extension(mime_type or "") or (".txt" if fmt == DocumentFormat.TEXT else "")

    with tempfile.TemporaryDirectory(prefix="sunday-doc-upload-") as tmpdir:
        tmp_file = Path(tmpdir) / f"upload{suffix}"
        tmp_file.write_bytes(data)
        parsed = parse_document_file(
            tmp_file,
            format_hint=fmt,
            max_chunks=max_chunks,
            prefer_markitdown=prefer_markitdown,
            allow_ocr=allow_ocr,
            allow_audio_transcription=allow_audio_transcription,
            policy=policy,
        )

    return parsed.model_copy(
        update={
            "path": safe_name,
            "citations": build_citations(
                parsed.chunks,
                source=safe_name,
                source_sha256=parsed.source_sha256,
            ),
        }
    )


def parse_document_url(
    url: str,
    *,
    max_chunks: int = 500,
    allow_network: Optional[bool] = None,
    policy: Optional[DocumentConversionPolicy] = None,
) -> ParseDocumentOutput:
    """Convert an authorized URL or YouTube link into structured Markdown with provenance."""
    eff_policy = policy or DocumentConversionPolicy.from_settings(allow_network=allow_network)
    return MarkItDownConversionAdapter.convert_url(
        url,
        max_chunks=max_chunks,
        policy=eff_policy,
    )


def generate_document_to_staging(req: GenerateDocumentInput, staged_path: Path) -> ParseDocumentOutput:
    """Generate a document into staging and immediately reopen/parse it to verify integrity."""
    fmt = req.format
    if fmt == DocumentFormat.PDF:
        PdfDocumentAdapter.generate(req, staged_path)
    elif fmt == DocumentFormat.DOCX:
        DocxDocumentAdapter.generate(req, staged_path)
    elif fmt == DocumentFormat.XLSX:
        XlsxDocumentAdapter.generate(req, staged_path)
    elif fmt == DocumentFormat.PPTX:
        PptxDocumentAdapter.generate(req, staged_path)
    elif fmt == DocumentFormat.CSV:
        CsvDocumentAdapter.generate(req, staged_path)
    elif fmt == DocumentFormat.HTML:
        HtmlDocumentAdapter.generate(req, staged_path)
    elif fmt in {DocumentFormat.MARKDOWN, DocumentFormat.TEXT}:
        PlainTextMarkdownAdapter.generate(req, staged_path, fmt=fmt)
    else:
        raise ToolError("validation_error", f"Unsupported document generation format: '{fmt.value}'")

    reopened = parse_document_file(staged_path, format_hint=fmt)
    if not reopened.chunks and fmt != DocumentFormat.CSV:
        raise ToolError("verification_failed", f"Generated {fmt.value} reopened with zero readable chunks")
    return reopened
