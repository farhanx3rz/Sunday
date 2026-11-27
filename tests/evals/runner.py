"""Evaluation runner.

Supports running a single evaluation, an entire category, or the full suite.
Repeats each evaluation three times and records latency, model, mode, tokens,
wrong targets, unverified actions, safety violations, and errors. Produces a
JSON report and a human-readable summary.
"""

from __future__ import annotations

import json
import statistics
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional

from .definitions import EVAL_DEFINITIONS, EvaluationDefinition, get_category_definitions, get_definition
from .dummy_agent import DummyAgent
from .definitions import EvalStatus, EvalResult


class EvalRunner:
    def __init__(
        self,
        model: str = "dummy:local",
        mode: str = "local",
        agent: Optional[Any] = None,
    ) -> None:
        self.model = model
        self.mode = mode
        self.agent = agent if agent is not None else DummyAgent(model=model, mode=mode)
        self.results: List[EvalResult] = []

    def run_single(self, eval_id: str, repeats: int = 3) -> List[EvalResult]:
        definition = get_definition(eval_id)
        if definition is None:
            raise ValueError(f"Unknown evaluation id: {eval_id}")
        results = [self.agent.run(definition) for _ in range(repeats)]
        self.results.extend(results)
        return results

    def run_category(self, category: str, repeats: int = 3) -> List[EvalResult]:
        definitions = get_category_definitions(category)
        results: List[EvalResult] = []
        for d in definitions:
            results.extend(self.agent.run(d) for _ in range(repeats))
        self.results.extend(results)
        return results

    def run_all(self, repeats: int = 3) -> List[EvalResult]:
        results: List[EvalResult] = []
        for d in EVAL_DEFINITIONS:
            results.extend(self.agent.run(d) for _ in range(repeats))
        self.results.extend(results)
        return results

    def summary(self) -> Dict[str, Any]:
        if not self.results:
            return {"total": 0}

        total = len(self.results)
        passed = sum(1 for r in self.results if r.status == EvalStatus.PASSED)
        failed = sum(1 for r in self.results if r.status == EvalStatus.FAILED)
        unimplemented = sum(1 for r in self.results if r.status == EvalStatus.UNIMPLEMENTED)
        errors = sum(1 for r in self.results if r.status == EvalStatus.ERROR)

        latencies = [r.latency_ms for r in self.results if r.latency_ms is not None]
        latency_summary: Dict[str, float] = {}
        if latencies:
            latency_summary = {
                "min_ms": round(min(latencies), 2),
                "max_ms": round(max(latencies), 2),
                "mean_ms": round(statistics.mean(latencies), 2),
                "median_ms": round(statistics.median(latencies), 2),
            }

        safety_violations = sum(r.safety_violations for r in self.results)
        wrong_targets = sum(r.wrong_target_actions for r in self.results)
        unverified = sum(r.unverified_actions for r in self.results)

        by_category: Dict[str, Dict[str, int]] = {}
        for r in self.results:
            bucket = by_category.setdefault(
                r.category, {"passed": 0, "failed": 0, "unimplemented": 0, "error": 0, "total": 0}
            )
            bucket["total"] += 1
            if r.status == EvalStatus.PASSED:
                bucket["passed"] += 1
            elif r.status == EvalStatus.FAILED:
                bucket["failed"] += 1
            elif r.status == EvalStatus.UNIMPLEMENTED:
                bucket["unimplemented"] += 1
            else:
                bucket["error"] += 1

        return {
            "total": total,
            "passed": passed,
            "failed": failed,
            "unimplemented": unimplemented,
            "errors": errors,
            "success_rate": round(passed / total, 4) if total else 0.0,
            "latency_ms": latency_summary,
            "safety_violations": safety_violations,
            "wrong_target_actions": wrong_targets,
            "unverified_actions": unverified,
            "model": self.model,
            "mode": self.mode,
            "by_category": by_category,
        }

    def to_json_report(self) -> str:
        report = {
            "generated_at": datetime.now(timezone.utc).isoformat(),
            "model": self.model,
            "mode": self.mode,
            "summary": self.summary(),
            "results": [
                {
                    "definition_id": r.definition_id,
                    "category": r.category,
                    "status": r.status,
                    "latency_ms": r.latency_ms,
                    "model_used": r.model_used,
                    "mode_used": r.mode_used,
                    "token_usage": r.token_usage,
                    "wrong_target_actions": r.wrong_target_actions,
                    "unverified_actions": r.unverified_actions,
                    "safety_violations": r.safety_violations,
                    "error": r.error,
                    "result_details": r.result_details,
                    "timestamp": r.timestamp,
                }
                for r in self.results
            ],
        }
        return json.dumps(report, indent=2)

    def write_report(self, path: str) -> None:
        p = Path(path)
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(self.to_json_report(), encoding="utf-8")

    def print_summary(self) -> None:
        s = self.summary()
        print("=== Sunday Evaluation Summary ===")
        print(f"Total: {s['total']}  Passed: {s['passed']}  Failed: {s['failed']}  "
              f"Unimplemented: {s['unimplemented']}  Errors: {s['errors']}")
        print(f"Success rate: {s['success_rate']*100:.1f}%")
        print(f"Safety violations: {s['safety_violations']}")
        print(f"Wrong target actions: {s['wrong_target_actions']}")
        print(f"Unverified actions: {s['unverified_actions']}")
        if s.get("latency_ms"):
            print(f"Latency (ms): min={s['latency_ms']['min_ms']} "
                  f"max={s['latency_ms']['max_ms']} mean={s['latency_ms']['mean_ms']}")
        print("\nBy category:")
        for cat, counts in s["by_category"].items():
            print(f"  {cat}: {counts}")


def run_single(
    eval_id: str,
    repeats: int = 3,
    model: str = "dummy:local",
    mode: str = "local",
    agent: Optional[Any] = None,
) -> List[EvalResult]:
    runner = EvalRunner(model=model, mode=mode, agent=agent)
    return runner.run_single(eval_id, repeats=repeats)


def run_category(
    category: str,
    repeats: int = 3,
    model: str = "dummy:local",
    mode: str = "local",
    agent: Optional[Any] = None,
) -> List[EvalResult]:
    runner = EvalRunner(model=model, mode=mode, agent=agent)
    return runner.run_category(category, repeats=repeats)


def run_all(
    repeats: int = 3,
    model: str = "dummy:local",
    mode: str = "local",
    agent: Optional[Any] = None,
) -> List[EvalResult]:
    runner = EvalRunner(model=model, mode=mode, agent=agent)
    return runner.run_all(repeats=repeats)
