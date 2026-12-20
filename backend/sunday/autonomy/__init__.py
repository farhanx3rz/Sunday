"""Sunday Earned Autonomy, Verified Execution Chain, Calibrated Competence, and Shadow Mode."""

from .calibration import CalibratedCompetenceModel, get_competence_model
from .execution_chain import (
    FOUR_SURFACE_REQUIREMENTS,
    SIX_SURFACE_REQUIREMENTS,
    ExecutionChainLedger,
    get_execution_chain_ledger,
    verify_chain_export,
)
from .shadow_mode import (
    DISABLED_SHADOW_CLASSES,
    TRUSTED_SHADOW_CLASSES,
    ShadowModeRunner,
    get_shadow_runner,
)
from .trust_ledger import AutonomyLevel, EarnedAutonomyLedger, VerifiedOutcomeRecord, get_autonomy_ledger
from .registry import (
    FULL_AUTONOMY_ONLY_TOOLS,
    PHASE7_AUTONOMY_TOOL_IDS,
    PHASE7_BROWSER_TOOL_IDS,
    PHASE7_DESKTOP_TOOL_IDS,
    PHASE7_FILES_TOOL_IDS,
    PHASE7_PROCESS_TOOL_IDS,
    PHASE7_SYSTEM_TOOL_IDS,
    PHASE7_TERMINAL_TOOL_IDS,
    PHASE7_WORKER_TOOL_IDS,
    build_autonomy_tool_contracts,
    register_autonomy_tools,
)

__all__ = [
    "AutonomyLevel",
    "CalibratedCompetenceModel",
    "DISABLED_SHADOW_CLASSES",
    "EarnedAutonomyLedger",
    "ExecutionChainLedger",
    "FOUR_SURFACE_REQUIREMENTS",
    "SIX_SURFACE_REQUIREMENTS",
    "ShadowModeRunner",
    "TRUSTED_SHADOW_CLASSES",
    "VerifiedOutcomeRecord",
    "get_autonomy_ledger",
    "get_competence_model",
    "get_execution_chain_ledger",
    "get_shadow_runner",
    "verify_chain_export",
    "FULL_AUTONOMY_ONLY_TOOLS",
    "PHASE7_AUTONOMY_TOOL_IDS",
    "PHASE7_BROWSER_TOOL_IDS",
    "PHASE7_DESKTOP_TOOL_IDS",
    "PHASE7_FILES_TOOL_IDS",
    "PHASE7_PROCESS_TOOL_IDS",
    "PHASE7_SYSTEM_TOOL_IDS",
    "PHASE7_TERMINAL_TOOL_IDS",
    "PHASE7_WORKER_TOOL_IDS",
    "build_autonomy_tool_contracts",
    "register_autonomy_tools",
]

