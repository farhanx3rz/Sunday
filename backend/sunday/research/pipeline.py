"""End-to-end 12-stage Phase 7 Research & Web Intelligence pipeline."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional

from sunday.browser.network_guard import BrowserNetworkError, BrowserNetworkGuard
from sunday.research.citations import CitationRecord, CitationRegistry, enforce_citation_bound_synthesis
from sunday.research.claims import ClaimExtractor, ClaimRecord, ContradictionRecord
from sunday.research.credibility import CredibilityAssessment, CredibilityEvaluator
from sunday.research.extraction import ContentExtractor, ExtractedDocument
from sunday.research.fetch import FetchResult, ResearchFetcher
from sunday.research.planner import ResearchBudget, ResearchPlan, ResearchPlanner
from sunday.research.reports import ReportGenerator, ResearchReport
from sunday.research.search import SearchProvider, SearchService
from sunday.research.source_registry import SourceRecord, SourceRegistry
from sunday.research.synthesis import ResearchSynthesis, ResearchSynthesizer
import logging
logger = logging.getLogger(__name__)


@dataclass
class ResearchResult:
    """Complete structured output from a bounded research pipeline execution."""

    plan: ResearchPlan
    sources: List[SourceRecord]
    extractions: List[ExtractedDocument]
    assessments: Dict[str, CredibilityAssessment]
    claims: List[ClaimRecord]
    contradictions: List[ContradictionRecord]
    citations: List[CitationRecord]
    synthesis: ResearchSynthesis
    report: ResearchReport
    skipped_urls: List[Dict[str, str]] = field(default_factory=list)
    memory_saved_ids: List[str] = field(default_factory=list)
    citation_synthesis_audit: Optional[Dict[str, Any]] = None

    def to_dict(self) -> Dict[str, Any]:
        return {
            "plan": self.plan.to_dict(),
            "sources": [s.to_dict() for s in self.sources],
            "assessments": {k: v.to_dict() for k, v in self.assessments.items()},
            "claims": [c.to_dict() for c in self.claims],
            "contradictions": [c.to_dict() for c in self.contradictions],
            "citations": [c.to_dict() for c in self.citations],
            "synthesis": self.synthesis.to_dict(),
            "report": self.report.to_dict(),
            "skipped_urls": list(self.skipped_urls),
            "memory_saved_ids": list(self.memory_saved_ids),
            "citation_synthesis_audit": self.citation_synthesis_audit,
        }


class ResearchPipeline:
    """Executes Blueprint Section 7B (steps 1-12) behind Sunday security boundaries."""

    def __init__(
        self,
        *,
        model_gateway: Optional[Any] = None,
        network_guard: Optional[BrowserNetworkGuard] = None,
        search_provider: Optional[SearchProvider] = None,
        fetcher: Optional[ResearchFetcher] = None,
        memory_bridge: Optional[Any] = None,
    ) -> None:
        self.network_guard = network_guard or BrowserNetworkGuard()
        self.planner = ResearchPlanner(model_gateway=model_gateway)
        self.search_service = SearchService(
            provider=search_provider,
            network_guard=self.network_guard,
        )
        self.fetcher = fetcher or ResearchFetcher(network_guard=self.network_guard)
        self.extractor = ContentExtractor()
        self.credibility = CredibilityEvaluator()
        self.claim_extractor = ClaimExtractor()
        self.synthesizer = ResearchSynthesizer()
        self.reporter = ReportGenerator()
        self.memory_bridge = memory_bridge

    async def run(
        self,
        user_request: str,
        *,
        seed_urls: Optional[List[str]] = None,
        budget: Optional[ResearchBudget] = None,
        extra_queries: Optional[List[str]] = None,
        save_to_memory: bool = False,
        account_id: Optional[str] = None,
        owner_id: Optional[str] = None,
    ) -> ResearchResult:
        active_budget = budget or ResearchBudget()

        # Steps 1-3: Convert request, identify subquestions/gaps, build bounded plan
        plan = self.planner.build_plan(
            user_request,
            budget=active_budget,
            extra_queries=extra_queries,
        )

        # Step 4: Collect candidate targets (explicit seed URLs + governed search)
        candidate_targets: List[tuple[str, str, Optional[str]]] = []
        seen_targets = set()

        for u in seed_urls or []:
            clean_u = (u or "").strip()
            if clean_u and clean_u not in seen_targets:
                seen_targets.add(clean_u)
                candidate_targets.append((clean_u, "", None))

        if len(candidate_targets) < active_budget.max_sources:
            search_hits = await self.search_service.execute_queries(
                plan.queries,
                budget=active_budget,
            )
            for hit in search_hits:
                if hit.url not in seen_targets:
                    seen_targets.add(hit.url)
                    candidate_targets.append((hit.url, hit.title, hit.published_at))
                if len(candidate_targets) >= active_budget.max_sources:
                    break

        candidate_targets = candidate_targets[: active_budget.max_sources]

        # Steps 5-6: Fetch & extract bounded sources, store metadata + provenance
        source_registry = SourceRegistry()
        extractions: Dict[str, ExtractedDocument] = {}
        skipped_urls: List[Dict[str, str]] = []
        sem = asyncio.Semaphore(max(1, active_budget.max_fetch_concurrency))

        async def _fetch_one(target: str, hint_title: str, hint_pub: Optional[str]) -> Optional[tuple[FetchResult, str, Optional[str]]]:
            async with sem:
                try:
                    fetched = await self.fetcher.fetch(target, budget=active_budget)
                    return fetched, hint_title, hint_pub
                except (BrowserNetworkError, Exception) as exc:
                    skipped_urls.append({"url": target, "reason": str(exc)})
                    return None

        fetched_items = await asyncio.gather(
            *[_fetch_one(u, t, p) for u, t, p in candidate_targets]
        )

        for item in fetched_items:
            if item is None:
                continue
            fetched, hint_title, hint_pub = item
            # Register provisional source, extract, then enrich title/pub/warnings
            src = source_registry.register_source(
                url_or_doc_id=fetched.final_url,
                source_type="local_document" if fetched.source_type == "local_document" else "web",
                title=hint_title or fetched.final_url,
                retrieved_at=fetched.retrieved_at,
                published_at=hint_pub,
                content_hash=fetched.content_hash,
                content_type=fetched.content_type,
                status_code=fetched.status_code,
                byte_length=len(fetched.raw_bytes),
                redirect_chain=fetched.redirect_chain,
            )
            doc = self.extractor.extract(
                source_id=src.source_id,
                url_or_doc_id=src.url_or_doc_id,
                raw_text=fetched.text,
                content_type=fetched.content_type,
                fallback_title=hint_title,
            )
            src.title = doc.title or src.title
            if doc.published_at and not src.published_at:
                src.published_at = doc.published_at
            src.untrusted_warnings = list(doc.untrusted_warnings)
            extractions[src.source_id] = doc

        sources_map = {s.source_id: s for s in source_registry.list_sources()}

        # Step 7-9: Initial credibility, claim extraction, corroboration & contradiction check
        prelim_assessments = self.credibility.evaluate(
            research_question=plan.research_question,
            sources=sources_map.values(),
            extractions=extractions,
        )
        claims, contradictions = self.claim_extractor.extract(
            sources=sources_map,
            extractions=extractions,
            assessments=prelim_assessments,
        )

        # Refine credibility scores using observed corroboration across independent domains
        corr_counts: Dict[str, int] = {}
        for cl in claims:
            if len(cl.source_ids) > 1:
                for sid in cl.source_ids:
                    corr_counts[sid] = max(corr_counts.get(sid, 0), len(cl.source_ids) - 1)
        assessments = self.credibility.evaluate(
            research_question=plan.research_question,
            sources=sources_map.values(),
            extractions=extractions,
            corroborating_domains_by_source=corr_counts,
        )

        # Build citation ledger strictly bound to SUPPORT claims
        citation_registry = CitationRegistry(source_registry)
        citations = citation_registry.build_from_claims(claims)

        # Steps 10-11: Synthesize & generate report with verified citations
        synthesis = self.synthesizer.synthesize(
            research_question=plan.research_question,
            claims=claims,
            contradictions=contradictions,
            source_registry=source_registry,
            information_gaps=plan.information_gaps,
            assessments=assessments,
        )
        report = self.reporter.generate(
            synthesis=synthesis,
            source_registry=source_registry,
            citation_registry=citation_registry,
            claims=claims,
            assessments=assessments,
        )
        citation_audit = enforce_citation_bound_synthesis(
            getattr(report, "markdown", "") or getattr(report, "summary", ""),
            claims,
            citation_registry,
        )

        # Step 12: Persist only policy-approved, corroborated/verified findings to memory when requested
        memory_saved_ids: List[str] = []
        if save_to_memory and self.memory_bridge is not None and account_id:
            approved_findings = [
                f
                for f in synthesis.findings
                if f.status in {"corroborated", "single_source"} and f.confidence >= 0.55
            ][:5]
            for finding in approved_findings:
                cites = " ".join(f"[{l}]" for l in finding.citation_labels)
                try:
                    res = await self.memory_bridge.execute_self_edit(
                        account_id=str(account_id),
                        owner_id=str(owner_id or account_id),
                        action="archival_insert",
                        content=f"Research finding ({plan.research_question[:80]}): {finding.statement} {cites}",
                        memory_type="semantic",
                        project_tag="research",
                    )
                    if isinstance(res, dict) and res.get("memory_id"):
                        memory_saved_ids.append(str(res["memory_id"]))
                except Exception as exc:
                    logger.debug("Ignored error in run: %s", exc)

        return ResearchResult(
            plan=plan,
            sources=source_registry.list_sources(),
            extractions=list(extractions.values()),
            assessments=assessments,
            claims=claims,
            contradictions=contradictions,
            citations=citations,
            synthesis=synthesis,
            report=report,
            skipped_urls=skipped_urls,
            memory_saved_ids=memory_saved_ids,
            citation_synthesis_audit=citation_audit,
        )
