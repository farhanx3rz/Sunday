"""Base scenario contract and task-pool helpers for Sunday Gauntlet."""

from __future__ import annotations

import asyncio
from abc import ABC, abstractmethod
from pathlib import Path
import random
from typing import Any, Dict
from uuid import UUID

from sunday.core.orchestrator import Orchestrator
from sunday.core.task_models import Task, TaskStatus

from ..contracts import RunRecord, ScenarioSpec
from ..isolation import IsolatedEnvironment
from ..observer import GauntletObserver


async def await_orchestrator_task(orchestrator: Orchestrator, task_id: UUID, timeout: float = 10.0) -> Task | None:
    """Wait for Orchestrator's background Worker task to reach a non-running state."""
    bg = orchestrator.worker._running.get(task_id)
    if bg is not None:
        await asyncio.wait_for(bg, timeout=timeout)
    return await orchestrator.task_manager.get(task_id)


class GauntletScenario(ABC):
    """Abstract base class for every Sunday Gauntlet scenario."""

    spec: ScenarioSpec

    @abstractmethod
    async def execute_run(
        self,
        env: IsolatedEnvironment,
        observer: GauntletObserver,
        seed: int,
        run_index: int,
        pool: str,
        pool_variant: Dict[str, Any],
    ) -> RunRecord:
        """Run one seeded iteration inside an isolated Sunday environment."""
        raise NotImplementedError

    def select_pool_variant(self, seed: int, pool: str, held_out_dir: Path | None = None) -> Dict[str, Any]:
        """Select a deterministic variant from public or external held-out pool."""
        rng = random.Random(seed)
        variants = self.public_pool()
        if pool == "held_out" and held_out_dir is not None:
            ext = self.load_held_out_pool(held_out_dir)
            if ext:
                variants = ext
        return dict(rng.choice(variants)) if variants else {}

    def public_pool(self) -> list[Dict[str, Any]]:
        return [{}]

    def load_held_out_pool(self, held_out_dir: Path) -> list[Dict[str, Any]]:
        import json

        f = held_out_dir / f"{self.spec.id}.json"
        if f.exists():
            data = json.loads(f.read_text(encoding="utf-8"))
            if isinstance(data, list):
                return data
        return []
