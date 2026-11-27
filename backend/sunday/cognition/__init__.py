"""Sunday Cognitive Core package.

Adaptive 9-stage reasoning cycle, declarative planning, bounded replanning,
context blocks, execution budgets, and tamper-evident action contracts.
"""

from sunday.cognition.brain import (
    CognitiveBrain,
    DefaultCognitiveBrain,
)
from sunday.cognition.budgets import (
    BudgetTracker,
    ExecutionBudget,
    ExecutionBudgetGuard,
)
from sunday.cognition.context import (
    BlockType,
    ContextBlock,
    ContextCompiler,
    ContextManager,
    ContextWindowManager,
    RecalledContextBlock,
    SkillCatalogBlock,
    SystemPolicyBlock,
    TaskWorkingMemoryBlock,
    UserPreferencesBlock,
)
from sunday.cognition.cycle import (
    AdaptiveCycleController,
    FusedPlanningOutput,
    FusedStep,
)
from sunday.cognition.errors import (
    ActionLoopDetectedError,
    BudgetExceededError,
    CognitiveError,
    ErrorSignatureLoopDetectedError,
    InvalidStepDependencyError,
    ModelCallBudgetExceededError,
    PlanDAGCycleError,
    PolicyVetoError,
    PrivateCoTLeakageError,
    ProposalHashMismatchError,
    ReplanLimitExceededError,
    TimeBudgetExceededError,
    TokenBudgetExceededError,
)
from sunday.cognition.evaluation import (
    MetacognitiveEvaluator,
)
from sunday.cognition.planning import (
    PlanGraph,
    PlanGraphGenerator,
    StepDictProxy,
)
from sunday.cognition.replanning import (
    BoundedReplanningEngine,
)
from sunday.cognition.schemas import (
    ActionProposal,
    CognitiveResult,
    CognitiveThoughtChunk,
    Intent,
    PlanStep,
    StepObservation,
    StepStatus,
    compute_canonical_proposal_hash,
)

__all__ = [
    # Brain
    "CognitiveBrain",
    "DefaultCognitiveBrain",
    # Budgets
    "BudgetTracker",
    "ExecutionBudget",
    "ExecutionBudgetGuard",
    # Context
    "BlockType",
    "ContextBlock",
    "ContextCompiler",
    "ContextManager",
    "ContextWindowManager",
    "RecalledContextBlock",
    "SkillCatalogBlock",
    "SystemPolicyBlock",
    "TaskWorkingMemoryBlock",
    "UserPreferencesBlock",
    # Cycle
    "AdaptiveCycleController",
    "FusedPlanningOutput",
    "FusedStep",
    # Errors
    "ActionLoopDetectedError",
    "BudgetExceededError",
    "CognitiveError",
    "ErrorSignatureLoopDetectedError",
    "InvalidStepDependencyError",
    "ModelCallBudgetExceededError",
    "PlanDAGCycleError",
    "PolicyVetoError",
    "PrivateCoTLeakageError",
    "ProposalHashMismatchError",
    "ReplanLimitExceededError",
    "TimeBudgetExceededError",
    "TokenBudgetExceededError",
    # Evaluation
    "MetacognitiveEvaluator",
    # Planning
    "PlanGraph",
    "PlanGraphGenerator",
    "StepDictProxy",
    # Replanning
    "BoundedReplanningEngine",
    # Schemas
    "ActionProposal",
    "CognitiveResult",
    "CognitiveThoughtChunk",
    "Intent",
    "PlanStep",
    "StepObservation",
    "StepStatus",
    "compute_canonical_proposal_hash",
]
