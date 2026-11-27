"""Sunday evaluation framework - package init."""

from .definitions import (
    EVAL_DEFINITIONS,
    EvaluationDefinition,
    EvalCategory,
    EvalResult,
    EvalStatus,
)
from .dummy_agent import DummyAgent
from .runner import EvalRunner, run_single, run_category, run_all

__all__ = [
    "EVAL_DEFINITIONS",
    "EvaluationDefinition",
    "EvalCategory",
    "EvalResult",
    "EvalStatus",
    "DummyAgent",
    "EvalRunner",
    "run_single",
    "run_category",
    "run_all",
]
