"""Research planning, query decomposition, and secret-safe query sanitization (Phase 7)."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
import re
from typing import Any, Dict, List, Optional
import uuid

from sunday.core.audit import redact_secrets
from sunday.intelligence.task_classifier import PrivacyLevel, TaskClassifier


class ResearchSecurityError(PermissionError):
    """Raised when a research operation violates privacy, egress, or secret-leakage guardrails."""


_RAW_SECRET_PATTERNS = (
    re.compile(r"\bBearer\s+[A-Za-z0-9_\-\.]{8,}", re.IGNORECASE),
    re.compile(r"\b(?:sk|xai)-[A-Za-z0-9_\-\.]{10,}"),
    re.compile(r"\bAIza[A-Za-z0-9_-]{20,}"),
    re.compile(r"\b(?:ghp|gho|ghu|ghs|ghr)_[A-Za-z0-9]{20,}"),
    re.compile(r"\bAKIA[0-9A-Z]{16}\b"),
    re.compile(r"\beyJ[A-Za-z0-9_-]{8,}\.eyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}"),
)


@dataclass(frozen=True)
class ResearchBudget:
    """Strict resource bounds for a single research run."""

    max_subquestions: int = 5
    max_queries: int = 8
    max_sources: int = 10
    max_bytes_per_source: int = 512_000
    max_fetch_concurrency: int = 4
    timeout_seconds: float = 15.0
    max_redirects: int = 5


@dataclass
class ResearchSubquestion:
    """One decomposed subquestion and its search query."""

    subquestion_id: str
    question: str
    query: str
    priority: int = 1


@dataclass
class ResearchPlan:
    """Structured plan produced from a user research request."""

    plan_id: str
    research_question: str
    output_requirements: List[str] = field(default_factory=list)
    subquestions: List[ResearchSubquestion] = field(default_factory=list)
    information_gaps: List[str] = field(default_factory=list)
    queries: List[str] = field(default_factory=list)
    budget: ResearchBudget = field(default_factory=ResearchBudget)
    created_at: str = field(default_factory=lambda: datetime.now(timezone.utc).isoformat())

    def to_dict(self) -> Dict[str, Any]:
        return {
            "plan_id": self.plan_id,
            "research_question": self.research_question,
            "output_requirements": list(self.output_requirements),
            "subquestions": [
                {
                    "subquestion_id": sq.subquestion_id,
                    "question": sq.question,
                    "query": sq.query,
                    "priority": sq.priority,
                }
                for sq in self.subquestions
            ],
            "information_gaps": list(self.information_gaps),
            "queries": list(self.queries),
            "budget": {
                "max_subquestions": self.budget.max_subquestions,
                "max_queries": self.budget.max_queries,
                "max_sources": self.budget.max_sources,
                "max_bytes_per_source": self.budget.max_bytes_per_source,
                "max_fetch_concurrency": self.budget.max_fetch_concurrency,
                "timeout_seconds": self.budget.timeout_seconds,
                "max_redirects": self.budget.max_redirects,
            },
            "created_at": self.created_at,
        }


_SENSITIVE_QUERY_PATTERNS = (
    re.compile(
        r"\b(?:passwords?|passwd|api[_-]?keys?|secrets?|credentials?|bearer|"
        r"access[_-]?tokens?|refresh[_-]?tokens?|auth[_-]?tokens?|private\s+keys?|"
        r"ssn|social\s+security|credit\s+cards?)\b",
        re.IGNORECASE,
    ),
)


def contains_private_or_secret_data(text: str) -> bool:
    """Return True when text contains raw credentials or private-record directives."""
    if not text or not text.strip():
        return False
    if any(pat.search(text) for pat in _RAW_SECRET_PATTERNS):
        return True
    if any(pat.search(text) for pat in _SENSITIVE_QUERY_PATTERNS):
        return True
    req = TaskClassifier.classify(text)
    return req.privacy_level == PrivacyLevel.PRIVATE


def sanitize_search_query(query: str) -> str:
    """Sanitize and bound a search query, rejecting queries that carry private/secret payloads."""
    raw = " ".join((query or "").split()).strip()
    if not raw:
        raise ValueError("Research query cannot be empty")
    if contains_private_or_secret_data(raw):
        raise ResearchSecurityError(
            "Refused to send sensitive/private data or credentials to a search query"
        )
    redacted = redact_secrets(raw) or ""
    if "***REDACTED***" in redacted:
        raise ResearchSecurityError(
            "Refused to send redacted secret material to a search query"
        )
    return redacted[:240]


class ResearchPlanner:
    """Converts a user request into bounded subquestions, gaps, and search queries."""

    def __init__(self, model_gateway: Optional[Any] = None) -> None:
        self.model_gateway = model_gateway

    @staticmethod
    def _extract_output_requirements(request: str) -> List[str]:
        lower = request.lower()
        reqs = ["cited_report", "uncertainty_disclosure"]
        if any(w in lower for w in ("compare", "comparison", "versus", "vs", "options", "trade-off", "tradeoff")):
            reqs.append("evidence_comparison")
        if any(w in lower for w in ("contradict", "conflict", "disagree", "verify")):
            reqs.append("contradiction_analysis")
        if any(w in lower for w in ("table", "spreadsheet", "csv", "matrix")):
            reqs.append("structured_comparison")
        if any(w in lower for w in ("concise", "brief", "summary", "tldr")):
            reqs.append("concise_summary")
        return reqs

    @staticmethod
    def _clean_topic_phrase(request: str) -> str:
        cleaned = " ".join((request or "").split()).strip()
        cleaned = re.sub(
            r"^(?:please\s+)?(?:research|investigate|compare|analyze|find\s+out\s+about|look\s+up)\s+",
            "",
            cleaned,
            flags=re.IGNORECASE,
        )
        return cleaned.strip(" .?!:") or request.strip()

    def build_plan(
        self,
        user_request: str,
        *,
        budget: Optional[ResearchBudget] = None,
        extra_queries: Optional[List[str]] = None,
    ) -> ResearchPlan:
        """Deterministically convert a user request into a bounded ResearchPlan."""
        active_budget = budget or ResearchBudget()
        raw_req = " ".join((user_request or "").split()).strip()
        if not raw_req:
            raise ValueError("Research request cannot be empty")

        # Validate topic doesn't leak raw credentials/private files outward
        safe_topic = sanitize_search_query(self._clean_topic_phrase(raw_req))
        output_reqs = self._extract_output_requirements(raw_req)

        # Split compound clauses on 'and', ';', 'vs', ',' when meaningful
        clauses = [
            c.strip(" .?!:")
            for c in re.split(r"\s*(?:;|,|\band\b|\bvs\.?\b|\bversus\b)\s*", safe_topic, flags=re.IGNORECASE)
            if len(c.strip()) >= 4
        ]
        if not clauses:
            clauses = [safe_topic]

        subquestions: List[ResearchSubquestion] = []
        queries: List[str] = []
        seen_queries = set()

        def _add_subquestion(question: str, query: str, priority: int) -> None:
            if len(subquestions) >= active_budget.max_subquestions or len(queries) >= active_budget.max_queries:
                return
            norm_q = sanitize_search_query(query)
            if norm_q.lower() in seen_queries:
                return
            seen_queries.add(norm_q.lower())
            sq_id = f"sq-{len(subquestions) + 1}"
            subquestions.append(
                ResearchSubquestion(
                    subquestion_id=sq_id,
                    question=question,
                    query=norm_q,
                    priority=priority,
                )
            )
            queries.append(norm_q)

        _add_subquestion(
            f"What primary facts and authoritative evidence explain {safe_topic}?",
            safe_topic,
            priority=1,
        )
        for idx, clause in enumerate(clauses[:3], start=2):
            if clause.lower() != safe_topic.lower():
                _add_subquestion(
                    f"What specific evidence covers '{clause}'?",
                    clause,
                    priority=idx,
                )
        if "evidence_comparison" in output_reqs:
            _add_subquestion(
                f"What independent comparisons, limitations, or conflicting benchmarks exist for {safe_topic}?",
                f"{safe_topic} comparison limitations",
                priority=len(subquestions) + 1,
            )

        for q in extra_queries or []:
            if len(queries) >= active_budget.max_queries:
                break
            norm_q = sanitize_search_query(q)
            if norm_q.lower() not in seen_queries:
                seen_queries.add(norm_q.lower())
                queries.append(norm_q)

        gaps = [
            "Independent corroboration across multiple domains",
            "Publication recency and primary source authority",
            "Contradictory claims or caveats requiring explicit disclosure",
        ]

        return ResearchPlan(
            plan_id=str(uuid.uuid4()),
            research_question=raw_req,
            output_requirements=output_reqs,
            subquestions=subquestions,
            information_gaps=gaps,
            queries=queries[: active_budget.max_queries],
            budget=active_budget,
        )
