"""Agent Zero-inspired specialist sub-profiles (developer, researcher, auditor) within Cognition."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Dict, Tuple


@dataclass(frozen=True)
class SpecialistProfile:
    profile_id: str
    role: str
    allowed_tool_prefixes: Tuple[str, ...]
    system_directive: str
    prefer_sandbox: bool = False


SPECIALIST_PROFILES: Dict[str, SpecialistProfile] = {
    "developer": SpecialistProfile(
        profile_id="developer",
        role="Autonomous Software Engineer",
        allowed_tool_prefixes=("files.", "system.run_command", "skills."),
        system_directive="Edit only within workspace_root, verify changes via pytest/lint gates, never bypass PathSafetyGuard.",
        prefer_sandbox=True,
    ),
    "researcher": SpecialistProfile(
        profile_id="researcher",
        role="Provenance-Bound Research Analyst",
        allowed_tool_prefixes=("research.", "browser.", "memory."),
        system_directive="Cite every factual claim with a SUPPORT-bound CitationRegistry label; deduplicate syndicated copies.",
        prefer_sandbox=False,
    ),
    "auditor": SpecialistProfile(
        profile_id="auditor",
        role="Read-Only Verification & Security Auditor",
        allowed_tool_prefixes=("files.read", "files.hash", "files.search", "worker.diagnostics"),
        system_directive="Operate in strict read-only inspection mode; never mutate files or escalate privileges.",
        prefer_sandbox=False,
    ),
}


def get_specialist_profile(profile_id: str) -> SpecialistProfile:
    key = str(profile_id or "").strip().lower()
    if key not in SPECIALIST_PROFILES:
        raise KeyError(f"Unknown specialist profile '{profile_id}'")
    return SPECIALIST_PROFILES[key]
