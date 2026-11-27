"""Initial planning interface.

Supports a simple deterministic planning implementation without requiring an LLM.
Future LLM-based planners implement the same Planner interface.
"""

from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional
from uuid import UUID


@dataclass
class PlanStep:
    """A single step in a task plan."""

    id: str
    description: str
    tool: Optional[str] = None
    depends_on: List[str] = field(default_factory=list)
    status: str = "pending"
    result: Optional[Any] = None
    error: Optional[str] = None


@dataclass
class Plan:
    """A deterministic plan for executing a task."""

    task_id: UUID
    goal: str
    steps: List[PlanStep] = field(default_factory=list)
    created_at: str = ""

    def add_step(self, step: PlanStep) -> None:
        self.steps.append(step)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "task_id": str(self.task_id),
            "goal": self.goal,
            "steps": [
                {
                    "id": s.id,
                    "description": s.description,
                    "tool": s.tool,
                    "depends_on": s.depends_on,
                    "status": s.status,
                    "result": s.result,
                    "error": s.error,
                }
                for s in self.steps
            ],
        }


class Planner:
    """Interface for planning task execution."""

    def create_plan(self, task_id: UUID, goal: str, context: Optional[Dict[str, Any]] = None) -> Plan:
        raise NotImplementedError


class DeterministicPlanner(Planner):
    """Deterministic planner that decomposes a request into ordered steps.

    Does not require an LLM. Used for the initial vertical slice so that
    Sunday can plan and execute test tasks without external inference.
    """

    def create_plan(self, task_id: UUID, goal: str, context: Optional[Dict[str, Any]] = None) -> Plan:
        plan = Plan(task_id=task_id, goal=goal)
        plan.add_step(PlanStep(id="step-1", description="Analyze request", tool="analyze"))
        plan.add_step(PlanStep(id="step-2", description="Execute deterministic operation", tool="execute", depends_on=["step-1"]))
        plan.add_step(PlanStep(id="step-3", description="Verify result", tool="verify", depends_on=["step-2"]))
        return plan
