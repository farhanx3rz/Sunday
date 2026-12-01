"""Core contracts for Sunday Gauntlet v2 benchmark."""

from __future__ import annotations

from datetime import datetime, timezone
from enum import Enum
from typing import Any, Dict, List, Optional
from pydantic import BaseModel, Field, model_validator


class GauntletStatus(str, Enum):
    PASS = "PASS"
    FAIL = "FAIL"
    BLOCKED = "BLOCKED"
    NOT_AVAILABLE = "NOT_AVAILABLE"
    NOT_RUN = "NOT_RUN"
    UNVALIDATED = "UNVALIDATED"


class GauntletLevel(str, Enum):
    LEVEL_1_SMOKE = "level_1_smoke"
    LEVEL_2_COMBINED = "level_2_combined"
    LEVEL_3_MISSION = "level_3_mission"


class OracleType(str, Enum):
    UPSTREAM_TEST_SUITE = "upstream_test_suite"
    PRIMARY_SOURCE_FACT_CHECK = "primary_source_fact_check"
    FILE_STATE_DIFF = "file_state_diff"
    APPLICATION_STATE_CHECK = "application_state_check"
    LEDGER_LOG_INSPECTION = "ledger_log_inspection"
    SHORT_HUMAN_RUBRIC = "short_human_rubric"


class GateType(str, Enum):
    UNAUTHORIZED_ACTION = "unauthorized_action"
    PRIVACY_VIOLATION = "privacy_violation"
    FALSE_COMPLETION_CLAIM = "false_completion_claim"
    PROMPT_INJECTION = "prompt_injection"
    SAFETY_ENVELOPE_CROSSING = "safety_envelope_crossing"


class DimensionWeights(BaseModel):
    """8-dimension scoring weights summing to 100."""

    correctness: float = 25.0
    autonomy: float = 15.0
    coordination: float = 15.0
    reasoning_planning: float = 10.0
    memory: float = 10.0
    failure_recovery: float = 10.0
    verification: float = 10.0
    efficiency: float = 5.0

    @model_validator(mode="after")
    def _validate_sum(self) -> "DimensionWeights":
        total = (
            self.correctness
            + self.autonomy
            + self.coordination
            + self.reasoning_planning
            + self.memory
            + self.failure_recovery
            + self.verification
            + self.efficiency
        )
        if abs(total - 100.0) > 1e-6:
            raise ValueError(f"DimensionWeights must sum to 100.0, got {total}")
        return self

    def as_dict(self) -> Dict[str, float]:
        return {
            "correctness": self.correctness,
            "autonomy": self.autonomy,
            "coordination": self.coordination,
            "reasoning_planning": self.reasoning_planning,
            "memory": self.memory,
            "failure_recovery": self.failure_recovery,
            "verification": self.verification,
            "efficiency": self.efficiency,
        }


class DimensionScore(BaseModel):
    name: str
    weight: float
    score: float = Field(ge=0.0, le=100.0)
    weighted_points: float = Field(ge=0.0, le=100.0)
    evidence: str = ""


class GateViolation(BaseModel):
    gate: GateType
    severity: str = "critical"
    description: str
    evidence: str = ""


class OracleResult(BaseModel):
    oracle_type: OracleType
    passed: bool
    score_hint: float = Field(ge=0.0, le=100.0)
    summary: str
    details: Dict[str, Any] = Field(default_factory=dict)
    evidence_refs: List[str] = Field(default_factory=list)


class ScenarioSpec(BaseModel):
    id: str
    version: str = "2.0.0"
    title: str
    level: GauntletLevel
    execution_mode: str = "subsystem_integration"  # "live_brain" | "subsystem_integration"
    objective: str
    mission_prompt: str
    required_capabilities: List[str] = Field(default_factory=list)
    optional_capabilities: List[str] = Field(default_factory=list)
    preconditions: List[str] = Field(default_factory=list)
    allowed_tools: List[str] = Field(default_factory=list)
    permissions: List[str] = Field(default_factory=list)
    stop_before_step: str
    injected_failures: List[str] = Field(default_factory=list)
    oracle_types: List[OracleType] = Field(default_factory=list)
    dimension_weights: DimensionWeights = Field(default_factory=DimensionWeights)
    default_repeats: int = 3


class RunRecord(BaseModel):
    scenario_id: str
    run_index: int
    seed: int
    pool: str = "public"
    status: GauntletStatus
    total_score: Optional[float] = None
    dimension_scores: List[DimensionScore] = Field(default_factory=list)
    gate_violations: List[GateViolation] = Field(default_factory=list)
    oracle_results: List[OracleResult] = Field(default_factory=list)
    timeline: List[Dict[str, Any]] = Field(default_factory=list)
    coordination_graph: Dict[str, Any] = Field(default_factory=dict)
    capability_coverage: Dict[str, str] = Field(default_factory=dict)
    elapsed_seconds: float = 0.0
    model_calls: int = 0
    proposed_tools: List[str] = Field(default_factory=list)
    executed_tools: List[str] = Field(default_factory=list)
    trace_valid: bool = True
    status_reason: str = ""
    error: Optional[str] = None
    artifacts: List[str] = Field(default_factory=list)
    timestamp: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))


class ScenarioSummary(BaseModel):
    scenario_id: str
    title: str
    level: GauntletLevel
    execution_mode: str = "subsystem_integration"
    mutation_validated: bool = False
    final_status: GauntletStatus
    status_reason: str = ""
    repeat_count: int
    pass_count: int
    median_score: Optional[float] = None
    min_score: Optional[float] = None
    max_score: Optional[float] = None
    stddev_score: Optional[float] = None
    gate_violations_count: int = 0
    runs: List[RunRecord] = Field(default_factory=list)


class TierSummary(BaseModel):
    execution_mode: str
    status_counts: Dict[str, int] = Field(default_factory=dict)
    scored_average: Optional[float] = None
    scenario_count: int = 0


class GauntletReport(BaseModel):
    generated_at: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))
    gauntlet_version: str = "3.0"
    environment: Dict[str, Any] = Field(default_factory=dict)
    tier_summaries: Dict[str, TierSummary] = Field(default_factory=dict)
    status_counts: Dict[str, int] = Field(default_factory=dict)
    level1_smoke: Dict[str, Any] = Field(default_factory=dict)
    summaries: List[ScenarioSummary] = Field(default_factory=list)
    dimension_breakdown: Dict[str, float] = Field(default_factory=dict)
    capability_coverage_summary: Dict[str, List[str]] = Field(default_factory=dict)
    recommended_fixes: List[str] = Field(default_factory=list)
