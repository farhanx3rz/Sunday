"""Phase 3 (Milestone 02F) canonical schemas and provenance contracts for filesystem and document tools."""

from __future__ import annotations

from enum import Enum
from typing import Any, Dict, List, Optional

from pydantic import BaseModel, ConfigDict, Field, model_validator


class DocumentFormat(str, Enum):
    PDF = "pdf"
    DOCX = "docx"
    XLSX = "xlsx"
    PPTX = "pptx"
    CSV = "csv"
    HTML = "html"
    MARKDOWN = "markdown"
    TEXT = "text"
    IMAGE = "image"
    AUDIO = "audio"
    YOUTUBE = "youtube"
    URL = "url"
    EPUB = "epub"
    ARCHIVE = "archive"
    BINARY = "binary"


class FilePermissionCapability(str, Enum):
    READ = "files:read"
    CREATE = "files:create"
    MODIFY = "files:modify"
    MOVE = "files:move"
    DELETE = "files:delete"


class TrustLevel(str, Enum):
    UNTRUSTED_DOCUMENT = "untrusted_document"
    USER_CREATED = "user_created"
    VERIFIED_OUTPUT = "verified_output"


class DocumentChunk(BaseModel):
    model_config = ConfigDict(extra="forbid")

    chunk_id: str
    locator: str
    text: str
    metadata: Dict[str, Any] = Field(default_factory=dict)
    trust_level: TrustLevel = TrustLevel.UNTRUSTED_DOCUMENT
    is_authority: bool = False


class FileEntryInfo(BaseModel):
    model_config = ConfigDict(extra="forbid")

    path: str
    name: str
    is_dir: bool
    size_bytes: int = 0
    extension: str = ""
    sha256: Optional[str] = None
    modified_at: Optional[str] = None
    is_symlink: bool = False
    is_junction: bool = False


class RollbackRecord(BaseModel):
    model_config = ConfigDict(extra="forbid")

    original_path: str
    backup_path: Optional[str] = None
    original_sha256: Optional[str] = None
    operation: str
    created_at: str


# ---------------------------------------------------------------------------
# Tool Inputs & Outputs (all extra="forbid")
# ---------------------------------------------------------------------------


class FileSearchInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    root_path: str = Field(..., min_length=1, max_length=1024)
    pattern: str = Field(default="*", min_length=1, max_length=128)
    query: Optional[str] = Field(default=None, max_length=256)
    recursive: bool = True
    max_results: int = Field(default=100, ge=1, le=1000)


class FileSearchOutput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    root_path: str
    matches: List[FileEntryInfo] = Field(default_factory=list)
    total_matches: int
    truncated: bool = False


class ListDirectoryInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    path: str = Field(..., min_length=1, max_length=1024)
    include_hidden: bool = False
    max_entries: int = Field(default=200, ge=1, le=2000)


class ListDirectoryOutput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    path: str
    entries: List[FileEntryInfo] = Field(default_factory=list)
    total_entries: int
    truncated: bool = False


class ReadTextInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    path: str = Field(..., min_length=1, max_length=1024)
    encoding: str = Field(default="utf-8", min_length=1, max_length=32)
    max_bytes: int = Field(default=512 * 1024, ge=1, le=10 * 1024 * 1024)
    offset_chars: int = Field(default=0, ge=0)
    max_chars: int = Field(default=100_000, ge=1, le=1_000_000)


class ReadTextOutput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    path: str
    content: str
    sha256: str
    size_bytes: int
    encoding: str
    truncated: bool = False
    trust_level: TrustLevel = TrustLevel.UNTRUSTED_DOCUMENT
    is_authority: bool = False
    warnings: List[str] = Field(default_factory=list)


class ReadMetadataInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    path: str = Field(..., min_length=1, max_length=1024)
    compute_hash: bool = True


class ReadMetadataOutput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    path: str
    name: str
    exists: bool
    is_file: bool
    is_dir: bool
    is_symlink: bool
    size_bytes: int
    extension: str
    format: DocumentFormat
    sha256: Optional[str] = None
    created_at: Optional[str] = None
    modified_at: Optional[str] = None


class CreateFileInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    path: str = Field(..., min_length=1, max_length=1024)
    content: str = Field(default="")
    encoding: str = Field(default="utf-8", min_length=1, max_length=32)
    create_parents: bool = False


class CreateFileOutput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    path: str
    sha256: str
    size_bytes: int
    verified: bool
    changed_resources: List[str] = Field(default_factory=list)


class WriteFileInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    path: str = Field(..., min_length=1, max_length=1024)
    content: str
    encoding: str = Field(default="utf-8", min_length=1, max_length=32)
    overwrite: bool = False
    expected_sha256: Optional[str] = Field(default=None, min_length=64, max_length=64)
    preserve_backup: bool = True


class WriteFileOutput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    path: str
    sha256: str
    size_bytes: int
    verified: bool
    overwrote_existing: bool
    rollback: Optional[RollbackRecord] = None
    changed_resources: List[str] = Field(default_factory=list)


class EditFileInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    path: str = Field(..., min_length=1, max_length=1024)
    old_text: str = Field(..., min_length=1)
    new_text: str
    replace_all: bool = False
    encoding: str = Field(default="utf-8", min_length=1, max_length=32)
    expected_sha256: Optional[str] = Field(default=None, min_length=64, max_length=64)
    preserve_backup: bool = True


class EditFileOutput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    path: str
    replacements: int
    sha256: str
    size_bytes: int
    verified: bool
    rollback: Optional[RollbackRecord] = None
    changed_resources: List[str] = Field(default_factory=list)


class CopyFileInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    source_path: str = Field(..., min_length=1, max_length=1024)
    destination_path: str = Field(..., min_length=1, max_length=1024)
    overwrite: bool = False
    expected_source_sha256: Optional[str] = Field(default=None, min_length=64, max_length=64)


class CopyFileOutput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    source_path: str
    destination_path: str
    sha256: str
    size_bytes: int
    verified: bool
    rollback: Optional[RollbackRecord] = None
    changed_resources: List[str] = Field(default_factory=list)


class MoveFileInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    source_path: str = Field(..., min_length=1, max_length=1024)
    destination_path: str = Field(..., min_length=1, max_length=1024)
    overwrite: bool = False
    expected_source_sha256: Optional[str] = Field(default=None, min_length=64, max_length=64)


class MoveFileOutput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    source_path: str
    destination_path: str
    sha256: str
    size_bytes: int
    verified: bool
    rollback: Optional[RollbackRecord] = None
    changed_resources: List[str] = Field(default_factory=list)


class RenameFileInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    path: str = Field(..., min_length=1, max_length=1024)
    new_name: str = Field(..., min_length=1, max_length=255)
    overwrite: bool = False
    expected_sha256: Optional[str] = Field(default=None, min_length=64, max_length=64)


class RenameFileOutput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    old_path: str
    new_path: str
    sha256: str
    verified: bool
    rollback: Optional[RollbackRecord] = None
    changed_resources: List[str] = Field(default_factory=list)


class DeleteFileInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    path: str = Field(..., min_length=1, max_length=1024)
    expected_sha256: Optional[str] = Field(default=None, min_length=64, max_length=64)
    preserve_backup: bool = True
    use_recycle_bin: bool = False


class DeleteFileOutput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    path: str
    deleted: bool
    verified: bool
    moved_to_recycle_bin: bool = False
    rollback: Optional[RollbackRecord] = None
    changed_resources: List[str] = Field(default_factory=list)


class TrashFileInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    path: str = Field(..., min_length=1, max_length=1024)
    expected_sha256: Optional[str] = Field(default=None, min_length=64, max_length=64)


class TrashFileOutput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    path: str
    trashed: bool
    moved_to_recycle_bin: bool
    verified: bool
    changed_resources: List[str] = Field(default_factory=list)


class HashFileInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    path: str = Field(..., min_length=1, max_length=1024)
    algorithm: str = Field(default="sha256", pattern=r"^(sha256|sha512)$")


class HashFileOutput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    path: str
    algorithm: str
    digest: str
    size_bytes: int


class CompareFilesInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    file_a: str = Field(..., min_length=1, max_length=1024)
    file_b: str = Field(..., min_length=1, max_length=1024)
    include_diff: bool = True
    max_diff_lines: int = Field(default=200, ge=1, le=2000)


class CompareFilesOutput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    file_a: str
    file_b: str
    identical: bool
    sha256_a: str
    sha256_b: str
    size_a: int
    size_b: int
    diff_lines: List[str] = Field(default_factory=list)


class ParseDocumentInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    path: Optional[str] = Field(default=None, min_length=1, max_length=1024)
    url: Optional[str] = Field(default=None, min_length=1, max_length=2048)
    format_hint: Optional[DocumentFormat] = None
    max_chunks: int = Field(default=500, ge=1, le=5000)
    use_docling: bool = False
    prefer_markitdown: bool = True
    allow_network: bool = False
    allow_ocr: bool = False
    allow_audio_transcription: bool = False

    @model_validator(mode="after")
    def _validate_target_present(self) -> "ParseDocumentInput":
        if not self.path and not self.url:
            raise ValueError("Either 'path' or 'url' must be provided")
        return self


class ParseDocumentOutput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    path: str
    format: DocumentFormat
    source_sha256: str
    chunks: List[DocumentChunk] = Field(default_factory=list)
    metadata: Dict[str, Any] = Field(default_factory=dict)
    links: List[str] = Field(default_factory=list)
    warnings: List[str] = Field(default_factory=list)
    trust_level: TrustLevel = TrustLevel.UNTRUSTED_DOCUMENT
    is_authority: bool = False
    markdown_content: str = ""
    converter_engine: str = "native"
    source_url: Optional[str] = None
    citations: List[Dict[str, Any]] = Field(default_factory=list)


class GenerateDocumentInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    output_path: str = Field(..., min_length=1, max_length=1024)
    format: DocumentFormat
    title: str = Field(default="Sunday Document", min_length=1, max_length=256)
    paragraphs: List[str] = Field(default_factory=list)
    tables: List[List[List[str]]] = Field(default_factory=list)
    sheets: List[Dict[str, Any]] = Field(default_factory=list)
    slides: List[Dict[str, Any]] = Field(default_factory=list)
    rows: List[List[str]] = Field(default_factory=list)
    headers: List[str] = Field(default_factory=list)
    html_body: Optional[str] = None
    overwrite: bool = False


class GenerateDocumentOutput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    output_path: str
    format: DocumentFormat
    sha256: str
    size_bytes: int
    verified: bool
    verification_summary: str
    reopened_chunk_count: int = 0
    rollback: Optional[RollbackRecord] = None
    changed_resources: List[str] = Field(default_factory=list)
