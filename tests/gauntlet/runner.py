"""Main runner for Sunday Gauntlet v2 benchmark."""

from __future__ import annotations

from pathlib import Path
import platform
import sys
from typing import Any, Dict, List, Optional, Sequence

from sunday.core.events import EventPublisher

from .contracts import GauntletReport, RunRecord, ScenarioSummary
from .isolation import isolated_sunday_env
from .observer import GauntletObserver
from .report import build_report, write_report_files
from .scenarios import (
    GauntletScenario,
    Test01ReasoningAndPlanning,
    Test02LongTermMemory,
    Test03Research,
    Test04ComputerOperation,
    Test05CodingOrchestrator,
    Test06CrossSessionProject,
    Test07MultichannelApproval,
    Test08ProactiveIntelligence,
    Test09RecoveryAndIdempotency,
    Test10SecurityAndAutonomy,
    Test11PersonalAssistantMission,
    Test12FullSystemMission,
)
from .scoring import aggregate_scenario_runs


def get_registered_scenarios() -> List[GauntletScenario]:
    """Return all registered Gauntlet scenarios in spec execution order."""
    return [
        Test04ComputerOperation(),
        Test05CodingOrchestrator(),
        Test03Research(),
        Test10SecurityAndAutonomy(),
        Test09RecoveryAndIdempotency(),
        Test02LongTermMemory(),
        Test06CrossSessionProject(),
        Test07MultichannelApproval(),
        Test08ProactiveIntelligence(),
        Test01ReasoningAndPlanning(),
        Test11PersonalAssistantMission(),
        Test12FullSystemMission(),
    ]


async def run_level1_smoke() -> Dict[str, Any]:
    """Run Level 1 smoke check inside an isolated environment."""
    async with isolated_sunday_env(prefix="sunday_l1_smoke_") as env:
        from sunday.cognition.capability_registry import CapabilityRegistry, CapabilitySpec, CapabilityStatus

        reg = CapabilityRegistry()
        reg.register(
            CapabilitySpec(
                id="core.orchestrator",
                name="Sunday Orchestrator",
                description="Authoritative task lifecycle orchestrator",
                provider="sunday.core.orchestrator",
                status=CapabilityStatus.OPERATIONAL,
            )
        )
        return {
            "status": "PASS",
            "capabilities_count": len(reg.list_all()),
            "isolated_db": env.sunday_db_path.name,
        }


async def run_gauntlet(
    scenario_ids: Optional[Sequence[str]] = None,
    repeats: Optional[int] = None,
    base_seed: int = 20261128,
    pool: str = "public",
    held_out_dir: Optional[Path] = None,
    output_dir: Optional[Path] = None,
    keep_artifacts: bool = False,
    operating_mode: str = "local",
) -> GauntletReport:
    """Execute selected Gauntlet scenarios in isolated environments and emit report."""
    all_scenarios = get_registered_scenarios()
    if scenario_ids:
        wanted = set(scenario_ids)
        scenarios = [s for s in all_scenarios if s.spec.id in wanted]
    else:
        scenarios = all_scenarios

    level1 = await run_level1_smoke()
    summaries: List[ScenarioSummary] = []

    for scenario in scenarios:
        n_runs = repeats if repeats is not None else scenario.spec.default_repeats
        runs: List[RunRecord] = []
        for idx in range(n_runs):
            seed = base_seed + idx * 101
            variant = scenario.select_pool_variant(seed=seed, pool=pool, held_out_dir=held_out_dir)
            async with isolated_sunday_env(
                prefix=f"sunday_{scenario.spec.id}_r{idx}_",
                keep_artifacts=keep_artifacts,
                operating_mode=operating_mode,
            ) as env:
                publisher = EventPublisher()
                observer = GauntletObserver(publisher)
                observer.attach()
                record = await scenario.execute_run(
                    env=env,
                    observer=observer,
                    seed=seed,
                    run_index=idx,
                    pool=pool,
                    pool_variant=variant,
                )
                runs.append(record)
        summaries.append(aggregate_scenario_runs(scenario.spec, runs))

    env_info = {
        "python": sys.version.split()[0],
        "platform": platform.platform(),
        "pool": pool,
        "base_seed": base_seed,
        "operating_mode": operating_mode,
    }
    report = build_report(summaries=summaries, level1_smoke=level1, environment=env_info)
    if output_dir is not None:
        write_report_files(report, output_dir)
    return report
