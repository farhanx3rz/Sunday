"""Check or bump synchronized app versions for Sunday Mobile (Android) and Desktop."""

from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SEMVER_RE = re.compile(r"^\d+\.\d+\.\d+(?:-[0-9A-Za-z.-]+)?(?:\+[0-9A-Za-z.-]+)?$")

MOBILE_PKG = ROOT / "apps" / "mobile" / "package.json"
MOBILE_GRADLE = ROOT / "apps" / "mobile" / "android" / "app" / "build.gradle"
DESKTOP_PKG = ROOT / "apps" / "desktop" / "package.json"
DESKTOP_TAURI = ROOT / "apps" / "desktop" / "src-tauri" / "tauri.conf.json"
DESKTOP_CARGO = ROOT / "apps" / "desktop" / "src-tauri" / "Cargo.toml"


def _read_json_version(path: Path) -> str:
    data = json.loads(path.read_text(encoding="utf-8"))
    return str(data.get("version", "")).strip()


def _write_json_version(path: Path, version: str) -> None:
    raw = path.read_text(encoding="utf-8")
    updated = re.sub(
        r'("version"\s*:\s*")([^"]+)(")',
        rf"\g<1>{version}\g<3>",
        raw,
        count=1,
    )
    path.write_text(updated, encoding="utf-8")


def _read_gradle_versions(path: Path) -> tuple[int, str]:
    text = path.read_text(encoding="utf-8")
    code_m = re.search(r"versionCode\s+(\d+)", text)
    name_m = re.search(r'versionName\s+"([^"]+)"', text)
    if not code_m or not name_m:
        raise RuntimeError(f"Could not find versionCode/versionName in {path}")
    return int(code_m.group(1)), name_m.group(1).strip()


def _write_gradle_versions(path: Path, version: str, code: int) -> None:
    text = path.read_text(encoding="utf-8")
    text = re.sub(r"(versionCode\s+)\d+", rf"\g<1>{code}", text, count=1)
    text = re.sub(r'(versionName\s+")[^"]+(")', rf"\g<1>{version}\g<2>", text, count=1)
    path.write_text(text, encoding="utf-8")


def _read_cargo_version(path: Path) -> str:
    text = path.read_text(encoding="utf-8")
    m = re.search(r'^version\s*=\s*"([^"]+)"', text, flags=re.MULTILINE)
    if not m:
        raise RuntimeError(f"Could not find version in {path}")
    return m.group(1).strip()


def _write_cargo_version(path: Path, version: str) -> None:
    text = path.read_text(encoding="utf-8")
    updated = re.sub(
        r'^(version\s*=\s*")[^"]+(")',
        rf"\g<1>{version}\g<2>",
        text,
        count=1,
        flags=re.MULTILINE,
    )
    path.write_text(updated, encoding="utf-8")


def check_versions() -> int:
    errors: list[str] = []
    mob_pkg_v = _read_json_version(MOBILE_PKG)
    mob_code, mob_gradle_v = _read_gradle_versions(MOBILE_GRADLE)
    desk_pkg_v = _read_json_version(DESKTOP_PKG)
    desk_tauri_v = _read_json_version(DESKTOP_TAURI)
    desk_cargo_v = _read_cargo_version(DESKTOP_CARGO)

    for label, v in (
        ("mobile/package.json", mob_pkg_v),
        ("mobile/build.gradle", mob_gradle_v),
        ("desktop/package.json", desk_pkg_v),
        ("desktop/tauri.conf.json", desk_tauri_v),
        ("desktop/Cargo.toml", desk_cargo_v),
    ):
        if not SEMVER_RE.match(v):
            errors.append(f"Invalid semver in {label}: {v!r}")

    if mob_pkg_v != mob_gradle_v:
        errors.append(f"Mobile version drift: package.json={mob_pkg_v} != build.gradle={mob_gradle_v}")
    if not (desk_pkg_v == desk_tauri_v == desk_cargo_v):
        errors.append(
            f"Desktop version drift: package.json={desk_pkg_v}, tauri.conf.json={desk_tauri_v}, Cargo.toml={desk_cargo_v}"
        )

    print(f"Android: versionName={mob_gradle_v} (package.json={mob_pkg_v}, versionCode={mob_code})")
    print(f"Desktop: version={desk_pkg_v} (tauri={desk_tauri_v}, cargo={desk_cargo_v})")
    if errors:
        for err in errors:
            print(f"ERROR: {err}", file=sys.stderr)
        return 1
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description="Check or bump Sunday Mobile/Desktop app versions.")
    parser.add_argument("--check", action="store_true", help="Verify version files are valid semver and in sync.")
    parser.add_argument("--target", choices=("mobile", "desktop", "all"), default="all")
    parser.add_argument("--version", help="Target semver version (e.g. 1.1.0)")
    parser.add_argument("--android-code", type=int, default=None, help="Explicit Android versionCode")
    args = parser.parse_args()

    if args.check:
        return check_versions()

    if not args.version or not SEMVER_RE.match(args.version.strip()):
        print("ERROR: --version must be a valid semver string (e.g. 1.1.0)", file=sys.stderr)
        return 2

    version = args.version.strip()
    if args.target in ("mobile", "all"):
        current_code, _ = _read_gradle_versions(MOBILE_GRADLE)
        next_code = args.android_code if args.android_code is not None else current_code + 1
        _write_json_version(MOBILE_PKG, version)
        _write_gradle_versions(MOBILE_GRADLE, version, next_code)
        print(f"Updated mobile to {version} (versionCode={next_code})")

    if args.target in ("desktop", "all"):
        _write_json_version(DESKTOP_PKG, version)
        _write_json_version(DESKTOP_TAURI, version)
        _write_cargo_version(DESKTOP_CARGO, version)
        print(f"Updated desktop to {version}")

    return check_versions()


if __name__ == "__main__":
    raise SystemExit(main())
