"""Declarative plan graph generator and dependency DAG validator.

Implements PlanGraph and PlanGraphGenerator with:
- Topological sort and iterative cycle detection (recursion-safe for 100+ steps)
- Independent parallel step execution readiness check
- Dependency validation against self-references and non-existent IDs
- Complete JSON/dict serialization roundtrip
"""

from __future__ import annotations

from collections import deque
import json
from typing import Any, Dict, List, Optional, Sequence, Union

from sunday.cognition.errors import InvalidStepDependencyError, PlanDAGCycleError
from sunday.cognition.schemas import Intent, PlanStep, StepStatus


class StepDictProxy(dict):
    """Dictionary supporting integer and string key lookup for PlanStep objects."""

    def __getitem__(self, key: Any) -> PlanStep:
        str_key = str(key)
        if super().__contains__(str_key):
            return super().__getitem__(str_key)
        return super().__getitem__(key)

    def __contains__(self, key: Any) -> bool:
        str_key = str(key)
        return super().__contains__(str_key) or super().__contains__(key)

    def get(self, key: Any, default: Any = None) -> Any:
        str_key = str(key)
        if super().__contains__(str_key):
            return super().get(str_key)
        return super().get(key, default)


class PlanGraph:
    """Declarative plan graph manager with dependency DAG validation."""

    def __init__(self, steps: Sequence[Union[PlanStep, Dict[str, Any]]]) -> None:
        self.steps: StepDictProxy = StepDictProxy()
        for step in steps:
            s = step if isinstance(step, PlanStep) else PlanStep.model_validate(step)
            self.steps[str(s.step_id)] = s
        self.validate()

    def validate(self) -> None:
        """Validate DAG acyclicity, metadata completeness, and dependency existence."""
        for step_id, step in list(self.steps.items()):
            # 1. Metadata completeness validation
            if not step.description or not step.description.strip():
                raise ValueError("Step description cannot be empty")

            criteria_list = step.success_criteria if isinstance(step.success_criteria, list) else [step.success_criteria]
            if not criteria_list or not any(str(c).strip() for c in criteria_list):
                raise ValueError("Step success_criteria cannot be empty")

            # 2. Dependency existence and self-reference checks
            for dep in step.depends_on:
                dep_str = str(dep)
                if dep_str not in self.steps:
                    raise InvalidStepDependencyError(f"Step {step_id} references non-existent dependency {dep}")
                if dep_str == str(step_id):
                    raise PlanDAGCycleError(f"Self-referencing cycle detected in step {step_id}")

        # 3. Iterative cycle detection via Kahn's algorithm (safe against recursion depth limits)
        in_degree: Dict[str, int] = {s_id: 0 for s_id in self.steps}
        dependents: Dict[str, List[str]] = {s_id: [] for s_id in self.steps}

        for s_id, step in self.steps.items():
            for dep in step.depends_on:
                dep_str = str(dep)
                in_degree[s_id] += 1
                dependents[dep_str].append(s_id)

        queue = deque([s_id for s_id, deg in in_degree.items() if deg == 0])
        visited_count = 0

        while queue:
            curr = queue.popleft()
            visited_count += 1
            for nxt in dependents[curr]:
                in_degree[nxt] -= 1
                if in_degree[nxt] == 0:
                    queue.append(nxt)

        if visited_count < len(self.steps):
            raise PlanDAGCycleError(f"Cyclic dependency detected in plan graph: {len(self.steps) - visited_count} cycle nodes")

    def get_step(self, step_id: Union[int, str]) -> Optional[PlanStep]:
        """Retrieve step by string or integer ID."""
        return self.steps.get(str(step_id))

    def get_executable_steps(self) -> List[PlanStep]:
        """Return steps whose dependencies are all completed and whose status is pending."""
        executable: List[PlanStep] = []
        for step in self.steps.values():
            status_str = step.status.value if isinstance(step.status, StepStatus) else str(step.status).lower()
            if status_str != "pending":
                continue

            deps_completed = True
            for dep in step.depends_on:
                dep_step = self.steps.get(str(dep))
                if not dep_step:
                    deps_completed = False
                    break
                dep_status = dep_step.status.value if isinstance(dep_step.status, StepStatus) else str(dep_step.status).lower()
                if dep_status != "completed":
                    deps_completed = False
                    break

            if deps_completed:
                executable.append(step)

        return executable

    def topological_sort(self) -> List[PlanStep]:
        """Return steps in valid topological execution order."""
        in_degree: Dict[str, int] = {s_id: len(step.depends_on) for s_id, step in self.steps.items()}
        dependents: Dict[str, List[str]] = {s_id: [] for s_id in self.steps}
        for s_id, step in self.steps.items():
            for dep in step.depends_on:
                dependents[str(dep)].append(s_id)

        queue = deque([s_id for s_id, deg in in_degree.items() if deg == 0])
        sorted_steps: List[PlanStep] = []

        while queue:
            curr = queue.popleft()
            sorted_steps.append(self.steps[curr])
            for nxt in dependents[curr]:
                in_degree[nxt] -= 1
                if in_degree[nxt] == 0:
                    queue.append(nxt)

        return sorted_steps

    def is_completed(self) -> bool:
        """True if graph has steps and all steps are completed."""
        if not self.steps:
            return False
        return all(
            (s.status.value if isinstance(s.status, StepStatus) else str(s.status).lower()) == "completed"
            for s in self.steps.values()
        )

    def is_failed(self) -> bool:
        """True if any step is in failed status."""
        return any(
            (s.status.value if isinstance(s.status, StepStatus) else str(s.status).lower()) == "failed"
            for s in self.steps.values()
        )

    def to_json(self) -> str:
        """Serialize plan steps to JSON string."""
        return json.dumps([s.model_dump(mode="json") for s in self.steps.values()])

    @classmethod
    def from_json(cls, json_str: str) -> "PlanGraph":
        """Deserialize JSON string into PlanGraph."""
        data = json.loads(json_str)
        steps = [PlanStep.model_validate(item) for item in data]
        return cls(steps)


class PlanGraphGenerator:
    """Generates declarative plan graphs from user Intent."""

    @staticmethod
    def generate_deterministic_plan(intent: Intent) -> PlanGraph:
        """Generate a deterministic plan graph for common intent types without LLM overhead."""
        steps: List[PlanStep] = []
        if intent.task_category == "query" or not intent.constraints:
            steps.append(
                PlanStep(
                    step_id="1",
                    description=f"Answer query: {intent.goal}",
                    success_criteria=["Response generated matching request"],
                    status=StepStatus.PENDING,
                    depends_on=[],
                )
            )
        else:
            steps.append(
                PlanStep(
                    step_id="1",
                    description=f"Validate preconditions for: {intent.goal}",
                    success_criteria=["Preconditions verified"],
                    status=StepStatus.PENDING,
                    depends_on=[],
                )
            )
            steps.append(
                PlanStep(
                    step_id="2",
                    description=f"Execute action for: {intent.goal}",
                    success_criteria=intent.success_criteria or ["Operation finished"],
                    status=StepStatus.PENDING,
                    depends_on=["1"],
                )
            )
        return PlanGraph(steps)

    @classmethod
    def generate_from_intent(cls, intent: Intent) -> PlanGraph:
        """Generate plan graph from intent."""
        return cls.generate_deterministic_plan(intent)
