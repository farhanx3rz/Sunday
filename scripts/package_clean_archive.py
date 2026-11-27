"""Create a clean repository ZIP archive excluding secrets, runtime DBs, and node_modules."""

from __future__ import annotations

from pathlib import Path
import zipfile

EXCLUDED_DIRS = {
    ".git",
    ".pytest_cache",
    "__pycache__",
    "node_modules",
    "dist",
    "target",
    ".sunday_staging",
}

EXCLUDED_FILES = {
    ".env",
    ".env.local",
    ".env.production",
    "sunday_security_state.json",
    "Sunday_clean.zip",
}

EXCLUDED_SUFFIXES = {".db", ".sqlite", ".sqlite3", ".enc", ".key", ".pem", ".pyc", ".pyo", ".log", ".zip"}


def build_clean_archive(root: Path, output_zip: Path) -> int:
    count = 0
    with zipfile.ZipFile(output_zip, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for path in root.rglob("*"):
            if path.is_dir():
                continue
            rel = path.relative_to(root)
            if any(part in EXCLUDED_DIRS for part in rel.parts):
                continue
            if path.name in EXCLUDED_FILES or path.suffix.lower() in EXCLUDED_SUFFIXES:
                continue
            zf.write(path, rel.as_posix())
            count += 1
    return count


if __name__ == "__main__":
    repo_root = Path(__file__).resolve().parents[1]
    out = repo_root / "Sunday_clean.zip"
    n = build_clean_archive(repo_root, out)
    print(f"Wrote {n} files to {out}")
