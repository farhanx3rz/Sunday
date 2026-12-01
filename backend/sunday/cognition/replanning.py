"""Bounded replanning engine with hard ceiling enforcement.

Enforces:
- Hard maximum 5 replan attempts by default (configurable within bounds 0..10)
- Immediate halt on 6th replan attempt with ReplanLimitExceededError
- Completed step immutability (completed steps cannot be unmarked or mutated)
- Loop breaking on identical failing action proposals
- Dynamic plan graph patching
"""

from __future__ import annotations

from typing import Any, Dict, List, Optional, Set, Union

from sunday.cognition.errors import ReplanLimitExceededError
from sunday.cognition.planning import PlanGraph
from sunday.cognition.schemas import PlanStep, StepStatus


class BoundedReplanningEngine:
    """Bounded replanning engine with hard ceiling and immutability guarantees."""

    def __init__(self, max_replans: int = 5) -> None:
        if max_replans < 0 or max_replans > 10:
            raise ValueError(f"max_replans must be between 0 and 10, got {max_replans}")
        self.max_replans = max_replans
        self.replan_count = 0
        self.failed_proposals: Set[str] = set()

    @staticmethod
    def sanitize_replan_limit(val: int) -> int:
        """Sanitize replan limit: negative resets to 5; excessive clamped to 10."""
        if val < 0:
            return 5
        return min(val, 10)

    def should_replan(self) -> bool:
        """Check if further replans are permitted."""
        return self.replan_count < self.max_replans

    def replan(
        self,
        plan_graph: PlanGraph,
        failed_step_id: Union[int, str],
        new_steps: List[PlanStep],
        failed_action_signature: Optional[str] = None,
        replace_pending: bool = False,
    ) -> PlanGraph:
        """Produce a patched plan graph within bounded limits.

        Preserves completed steps, enforces completed step immutability,
        detects loop failures, and updates attempt counts.
        """
        # 1. Replan ceiling check (do not mutate replan_count or failed_proposals until PlanGraph validates)
        if self.replan_count >= self.max_replans:
            raise ReplanLimitExceededError(f"Replan ceiling of {self.max_replans} reached")

        next_replan_count = self.replan_count + 1

        # 2. Loop detection against failed action signatures
        remediation_step_ids = {str(ns.step_id) for ns in new_steps}
        for step in new_steps:
            is_downstream_of_new = any(str(d) in remediation_step_ids for d in (step.depends_on or []))
            if is_downstream_of_new:
                continue
            sig = step.tool or (step.proposed_action.tool_name if step.proposed_action else "")
            args_val = step.arguments or (step.proposed_action.arguments if step.proposed_action else {})
            arg_str = str(args_val) if args_val else "{}"
            combined_sig = f"{sig}:{arg_str}".strip(":")
            if combined_sig and (
                combined_sig in self.failed_proposals
                or (failed_action_signature and combined_sig == failed_action_signature)
            ):
                raise ValueError(f"Identical failing plan detected for action: {combined_sig}")

        # 3. Completed step immutability check
        for step in new_steps:
            str_id = str(step.step_id)
            if str_id in plan_graph.steps:
                prior_step = plan_graph.steps[str_id]
                prior_status = prior_step.status.value if isinstance(prior_step.status, StepStatus) else str(prior_step.status).lower()
                if prior_status == "completed":
                    raise ValueError("Completed steps are immutable and cannot be unmarked")

        # 4. Stage copied steps before constructing PlanGraph (prevents mutating caller steps on DAG error)
        new_step_ids = {str(ns.step_id) for ns in new_steps}
        failed_id_str = str(failed_step_id)
        replacement_dep = str(new_steps[-1].step_id) if new_steps else None
        preserved: List[PlanStep] = []
        for s in plan_graph.steps.values():
            s_id = str(s.step_id)
            if s_id == failed_id_str or s_id in new_step_ids:
                continue
            status_str = s.status.value if isinstance(s.status, StepStatus) else str(s.status).lower()
            if status_str == "completed":
                preserved.append(s.model_copy(deep=True))
            elif not replace_pending:
                staged = s.model_copy(deep=True)
                if status_str == "running":
                    staged.status = StepStatus.PENDING
                updated_deps: List[str] = []
                for dep in (staged.depends_on or []):
                    dep_str = str(dep)
                    if dep_str == failed_id_str:
                        if replacement_dep and replacement_dep not in updated_deps:
                            updated_deps.append(replacement_dep)
                    elif dep_str not in updated_deps:
                        updated_deps.append(dep_str)
                staged.depends_on = updated_deps
                preserved.append(staged)

        staged_new_steps: List[PlanStep] = []
        for s in new_steps:
            ns = s.model_copy(deep=True)
            ns.attempt_count = next_replan_count
            staged_new_steps.append(ns)

        new_graph = PlanGraph(preserved + staged_new_steps)
        self.replan_count = next_replan_count
        if failed_action_signature:
            self.failed_proposals.add(failed_action_signature)
        return new_graph
