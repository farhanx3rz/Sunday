"""Allowlisted Cloud ToolContracts for Phase 7 Research & Web Intelligence."""

from __future__ import annotations

from typing import Any, Dict, List, Optional

from pydantic import BaseModel, ConfigDict, Field

from sunday.browser.network_guard import BrowserNetworkError, BrowserNetworkGuard
from sunday.core.network_policy import NetworkEgressBlockedError
from sunday.research.citations import CitationRegistry
from sunday.research.claims import ClaimLocator, ClaimRecord, ClaimRelation
from sunday.research.pipeline import ResearchPipeline
from sunday.research.planner import ResearchBudget, ResearchPlanner, ResearchSecurityError
from sunday.research.reports import verify_report_citations
from sunday.research.social_channels import github_read, github_search, reddit_search, reddit_thread
from sunday.research.source_registry import SourceRegistry
from sunday.research.synthesis import ResearchSynthesis, SynthesizedFinding
from sunday.tools.contracts import (
    ExecutionLocation,
    IdempotencyBehavior,
    OfflineBehavior,
    SideEffectClass,
    ToolContext,
    ToolContract,
    ToolError,
)
from sunday.tools.registry import ToolRegistry


class ResearchPlanInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    query: str = Field(..., min_length=3, max_length=1500)
    max_subquestions: int = Field(default=5, ge=1, le=8)
    max_queries: int = Field(default=8, ge=1, le=12)
    extra_queries: List[str] = Field(default_factory=list, max_length=6)


class ResearchPlanOutput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    plan: Dict[str, Any]


class ResearchRunInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    query: str = Field(..., min_length=3, max_length=1500)
    seed_urls: List[str] = Field(default_factory=list, max_length=10)
    max_sources: int = Field(default=6, ge=1, le=10)
    max_queries: int = Field(default=4, ge=1, le=8)
    save_to_memory: bool = Field(default=False)


class ResearchRunOutput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    report_id: str
    markdown: str
    confidence_summary: str
    sources_count: int
    claims_count: int
    contradictions_count: int
    citations_valid: bool
    memory_saved_ids: List[str] = Field(default_factory=list)


class VerifyCitationsInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    sources: List[Dict[str, Any]] = Field(default_factory=list)
    claims: List[Dict[str, Any]] = Field(default_factory=list)
    statement_citations: List[Dict[str, Any]] = Field(default_factory=list)
    report_markdown: str = Field(default="", max_length=50_000)


class VerifyCitationsOutput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    valid: bool
    verified_count: int
    rejected_count: int
    errors: List[str] = Field(default_factory=list)


class GitHubSearchInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    query: str = Field(..., min_length=2, max_length=300)
    kind: str = Field(default="repositories")
    limit: int = Field(default=6, ge=1, le=15)


class GitHubSearchOutput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    kind: str
    query: str
    total_count: int
    items: List[Dict[str, Any]] = Field(default_factory=list)
    markdown: str


class GitHubReadInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    target: str = Field(..., min_length=3, max_length=500)
    path: Optional[str] = Field(default=None, max_length=400)
    max_chars: int = Field(default=6000, ge=500, le=16000)


class GitHubReadOutput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    kind: str
    owner: str
    repo: str
    url: str
    markdown: str
    full_name: Optional[str] = None
    description: Optional[str] = None
    stars: Optional[int] = None
    forks: Optional[int] = None
    open_issues: Optional[int] = None
    license: Optional[str] = None
    pushed_at: Optional[str] = None
    language: Optional[str] = None
    number: Optional[int] = None
    title: Optional[str] = None
    state: Optional[str] = None
    path: Optional[str] = None
    content: Optional[str] = None


class RedditSearchInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    subreddit: Optional[str] = Field(default=None, max_length=60)
    query: Optional[str] = Field(default=None, max_length=300)
    limit: int = Field(default=8, ge=1, le=20)


class RedditSearchOutput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    subreddit: Optional[str] = None
    query: Optional[str] = None
    count: int
    posts: List[Dict[str, Any]] = Field(default_factory=list)
    markdown: str


class RedditThreadInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    target: str = Field(..., min_length=4, max_length=500)
    max_comments: int = Field(default=12, ge=1, le=25)
    max_chars: int = Field(default=6000, ge=500, le=16000)


class RedditThreadOutput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    id: str
    subreddit: str = ""
    title: str = ""
    author: str = ""
    score: int = 0
    url: str
    comments: List[Dict[str, Any]] = Field(default_factory=list)
    markdown: str


def register_research_tools(
    registry: ToolRegistry,
    *,
    model_gateway: Optional[Any] = None,
) -> None:
    """Register Phase 7 research.* cloud contracts in ToolRegistry."""

    async def _handle_plan(args: ResearchPlanInput, ctx: ToolContext) -> ResearchPlanOutput:
        planner = ResearchPlanner(model_gateway=model_gateway)
        try:
            plan = planner.build_plan(
                args.query,
                budget=ResearchBudget(
                    max_subquestions=args.max_subquestions,
                    max_queries=args.max_queries,
                ),
                extra_queries=args.extra_queries,
            )
            return ResearchPlanOutput(plan=plan.to_dict())
        except ResearchSecurityError as exc:
            raise ToolError("permission_denied", str(exc)) from exc
        except ValueError as exc:
            raise ToolError("validation_error", str(exc)) from exc

    async def _handle_run(args: ResearchRunInput, ctx: ToolContext) -> ResearchRunOutput:
        guard = BrowserNetworkGuard(
            allow_local_files=False,
            approved_roots=ctx.approved_roots,
        )
        pipeline = ResearchPipeline(
            model_gateway=model_gateway,
            network_guard=guard,
        )
        try:
            result = await pipeline.run(
                args.query,
                seed_urls=args.seed_urls,
                budget=ResearchBudget(
                    max_sources=args.max_sources,
                    max_queries=args.max_queries,
                ),
                save_to_memory=args.save_to_memory,
                account_id=ctx.account_id,
                owner_id=ctx.owner_id,
            )
        except ResearchSecurityError as exc:
            raise ToolError("permission_denied", str(exc)) from exc
        except BrowserNetworkError as exc:
            raise ToolError(exc.detail.code, exc.detail.message, details=exc.detail.details) from exc
        except ValueError as exc:
            raise ToolError("validation_error", str(exc)) from exc

        return ResearchRunOutput(
            report_id=result.report.report_id,
            markdown=result.report.markdown,
            confidence_summary=result.synthesis.confidence_summary,
            sources_count=len(result.sources),
            claims_count=len(result.claims),
            contradictions_count=len(result.contradictions),
            citations_valid=result.report.citation_validation.valid,
            memory_saved_ids=result.memory_saved_ids,
        )

    async def _handle_verify_citations(args: VerifyCitationsInput, ctx: ToolContext) -> VerifyCitationsOutput:
        src_reg = SourceRegistry()
        for raw_s in args.sources:
            src_reg.register_source(
                url_or_doc_id=str(raw_s.get("url_or_doc_id") or raw_s.get("url") or "unknown"),
                source_type="local_document" if raw_s.get("source_type") == "local_document" else "web",
                title=str(raw_s.get("title") or ""),
                retrieved_at=raw_s.get("retrieved_at"),
                published_at=raw_s.get("published_at"),
                content_hash=str(raw_s.get("content_hash") or ""),
            )

        claims: List[ClaimRecord] = []
        for idx, raw_c in enumerate(args.claims, start=1):
            cid = str(raw_c.get("claim_id") or f"claim-{idx}")
            raw_rels = raw_c.get("source_relations") or {}
            rels: Dict[str, ClaimRelation] = {}
            locators: List[ClaimLocator] = []
            sids = [str(s) for s in (raw_c.get("source_ids") or [])]
            for sid in sids:
                rel_val = str(raw_rels.get(sid, raw_c.get("relation", "support"))).lower()
                try:
                    rel = ClaimRelation(rel_val)
                except ValueError:
                    rel = ClaimRelation.MENTION
                rels[sid] = rel
                src = src_reg.get(sid)
                if src:
                    locators.append(
                        ClaimLocator(
                            source_id=sid,
                            url_or_doc_id=src.url_or_doc_id,
                            section=str(raw_c.get("section") or "Overview"),
                            snippet=str(raw_c.get("normalized_text") or "")[:160],
                            retrieved_at=src.retrieved_at,
                            published_at=src.published_at,
                            relation=rel,
                        )
                    )
            claims.append(
                ClaimRecord(
                    claim_id=cid,
                    normalized_text=str(raw_c.get("normalized_text") or ""),
                    source_ids=sids,
                    locators=locators,
                    source_relations=rels,
                )
            )

        cit_reg = CitationRegistry(src_reg)
        cit_reg.build_from_claims(claims)
        findings = [
            SynthesizedFinding(
                finding_id=f"f-{i}",
                claim_id=str(sc.get("claim_id") or ""),
                statement="",
                confidence=0.8,
                status="corroborated",
                citation_labels=[str(l) for l in (sc.get("citation_labels") or [])],
            )
            for i, sc in enumerate(args.statement_citations, start=1)
        ]
        synth = ResearchSynthesis(
            research_question="citation verification",
            executive_summary="",
            findings=findings,
        )
        res = verify_report_citations(
            args.report_markdown,
            source_registry=src_reg,
            citation_registry=cit_reg,
            claims=claims,
            synthesis=synth,
        )
        return VerifyCitationsOutput(
            valid=res.valid,
            verified_count=res.verified_count,
            rejected_count=res.rejected_count,
            errors=res.errors,
        )

    registry.register(
        ToolContract(
            tool_id="research.plan",
            version="1",
            name="Research Planner",
            description="Decompose a research question into bounded subquestions, gaps, and secret-safe queries.",
            input_model=ResearchPlanInput,
            output_model=ResearchPlanOutput,
            side_effect_class=SideEffectClass.NONE,
            data_sensitivity="public",
            supported_operating_modes=["local", "online", "auto"],
            offline_behavior=OfflineBehavior.SUPPORTED,
            idempotency=IdempotencyBehavior.IDEMPOTENT,
            execution_location=ExecutionLocation.CLOUD,
            handler=_handle_plan,
        )
    )
    registry.register(
        ToolContract(
            tool_id="research.run",
            version="1",
            name="Bounded Multi-Source Research",
            description="Execute multi-source web research with SSRF protection, claim tracing, contradiction detection, and cited reporting.",
            input_model=ResearchRunInput,
            output_model=ResearchRunOutput,
            side_effect_class=SideEffectClass.NONE,
            data_sensitivity="public",
            supported_operating_modes=["local", "online", "auto"],
            offline_behavior=OfflineBehavior.BLOCKED,
            idempotency=IdempotencyBehavior.IDEMPOTENT,
            execution_location=ExecutionLocation.CLOUD,
            handler=_handle_run,
        )
    )
    registry.register(
        ToolContract(
            tool_id="research.verify_citations",
            version="1",
            name="Verify Research Citations",
            description="Validate that every report citation resolves to a registered supporting source.",
            input_model=VerifyCitationsInput,
            output_model=VerifyCitationsOutput,
            side_effect_class=SideEffectClass.NONE,
            data_sensitivity="public",
            supported_operating_modes=["local", "online", "auto"],
            offline_behavior=OfflineBehavior.SUPPORTED,
            idempotency=IdempotencyBehavior.IDEMPOTENT,
            execution_location=ExecutionLocation.CLOUD,
            handler=_handle_verify_citations,
        )
    )

    async def _handle_github_search(args: GitHubSearchInput, ctx: ToolContext) -> GitHubSearchOutput:
        try:
            res = await github_search(args.query, kind=args.kind, limit=args.limit)
            return GitHubSearchOutput(**res)
        except NetworkEgressBlockedError as exc:
            raise ToolError("permission_denied", str(exc)) from exc
        except ValueError as exc:
            raise ToolError("validation_error", str(exc)) from exc
        except Exception as exc:
            raise ToolError("external_error", f"GitHub search failed: {exc}") from exc

    async def _handle_github_read(args: GitHubReadInput, ctx: ToolContext) -> GitHubReadOutput:
        try:
            res = await github_read(args.target, path=args.path, max_chars=args.max_chars)
            return GitHubReadOutput(**res)
        except NetworkEgressBlockedError as exc:
            raise ToolError("permission_denied", str(exc)) from exc
        except ValueError as exc:
            raise ToolError("validation_error", str(exc)) from exc
        except Exception as exc:
            raise ToolError("external_error", f"GitHub read failed: {exc}") from exc

    async def _handle_reddit_search(args: RedditSearchInput, ctx: ToolContext) -> RedditSearchOutput:
        try:
            res = await reddit_search(subreddit=args.subreddit, query=args.query, limit=args.limit)
            return RedditSearchOutput(**res)
        except NetworkEgressBlockedError as exc:
            raise ToolError("permission_denied", str(exc)) from exc
        except ValueError as exc:
            raise ToolError("validation_error", str(exc)) from exc
        except Exception as exc:
            raise ToolError("external_error", f"Reddit search failed: {exc}") from exc

    async def _handle_reddit_thread(args: RedditThreadInput, ctx: ToolContext) -> RedditThreadOutput:
        try:
            res = await reddit_thread(args.target, max_comments=args.max_comments, max_chars=args.max_chars)
            return RedditThreadOutput(**res)
        except NetworkEgressBlockedError as exc:
            raise ToolError("permission_denied", str(exc)) from exc
        except ValueError as exc:
            raise ToolError("validation_error", str(exc)) from exc
        except Exception as exc:
            raise ToolError("external_error", f"Reddit thread read failed: {exc}") from exc

    registry.register(
        ToolContract(
            tool_id="research.github_search",
            version="1",
            name="GitHub Search",
            description="Search public GitHub repositories or issues via GitHub REST API.",
            input_model=GitHubSearchInput,
            output_model=GitHubSearchOutput,
            side_effect_class=SideEffectClass.NONE,
            data_sensitivity="public",
            supported_operating_modes=["local", "online", "auto"],
            offline_behavior=OfflineBehavior.BLOCKED,
            idempotency=IdempotencyBehavior.IDEMPOTENT,
            execution_location=ExecutionLocation.CLOUD,
            handler=_handle_github_search,
        )
    )
    registry.register(
        ToolContract(
            tool_id="research.github_read",
            version="1",
            name="GitHub Reader",
            description="Read a GitHub repository README, issue/PR discussion, or file contents.",
            input_model=GitHubReadInput,
            output_model=GitHubReadOutput,
            side_effect_class=SideEffectClass.NONE,
            data_sensitivity="public",
            supported_operating_modes=["local", "online", "auto"],
            offline_behavior=OfflineBehavior.BLOCKED,
            idempotency=IdempotencyBehavior.IDEMPOTENT,
            execution_location=ExecutionLocation.CLOUD,
            handler=_handle_github_read,
        )
    )
    registry.register(
        ToolContract(
            tool_id="research.reddit_search",
            version="1",
            name="Reddit Search",
            description="Browse a subreddit or search Reddit posts without API keys.",
            input_model=RedditSearchInput,
            output_model=RedditSearchOutput,
            side_effect_class=SideEffectClass.NONE,
            data_sensitivity="public",
            supported_operating_modes=["local", "online", "auto"],
            offline_behavior=OfflineBehavior.BLOCKED,
            idempotency=IdempotencyBehavior.IDEMPOTENT,
            execution_location=ExecutionLocation.CLOUD,
            handler=_handle_reddit_search,
        )
    )
    registry.register(
        ToolContract(
            tool_id="research.reddit_thread",
            version="1",
            name="Reddit Thread Reader",
            description="Read a Reddit post and its top comments from a post URL or ID.",
            input_model=RedditThreadInput,
            output_model=RedditThreadOutput,
            side_effect_class=SideEffectClass.NONE,
            data_sensitivity="public",
            supported_operating_modes=["local", "online", "auto"],
            offline_behavior=OfflineBehavior.BLOCKED,
            idempotency=IdempotencyBehavior.IDEMPOTENT,
            execution_location=ExecutionLocation.CLOUD,
            handler=_handle_reddit_thread,
        )
    )
