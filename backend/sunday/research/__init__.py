"""Phase 7 (Milestone 02J) Research & Web Intelligence package."""

from sunday.research.citations import CitationRecord, CitationRegistry, CitationValidationError, CitationValidationResult
from sunday.research.claims import ClaimExtractor, ClaimLocator, ClaimRecord, ClaimRelation, ContradictionRecord
from sunday.research.credibility import CredibilityAssessment, CredibilityEvaluator
from sunday.research.extraction import ContentExtractor, ExtractedDocument, ExtractedSection, scan_untrusted_web_text
from sunday.research.fetch import FetchResult, ResearchFetcher
from sunday.research.pipeline import ResearchPipeline, ResearchResult
from sunday.research.planner import ResearchBudget, ResearchPlan, ResearchPlanner, ResearchSecurityError, ResearchSubquestion, sanitize_search_query
from sunday.research.registry import register_research_tools
from sunday.research.reports import ReportGenerator, ResearchReport, verify_report_citations
from sunday.research.search import DuckDuckGoHtmlSearchProvider, SearchProvider, SearchResult, SearchService, StaticSearchProvider
from sunday.research.source_registry import SourceRecord, SourceRegistry
from sunday.research.synthesis import ResearchSynthesis, ResearchSynthesizer, SynthesizedFinding

__all__ = [
    "CitationRecord",
    "CitationRegistry",
    "CitationValidationError",
    "CitationValidationResult",
    "ClaimExtractor",
    "ClaimLocator",
    "ClaimRecord",
    "ClaimRelation",
    "ContentExtractor",
    "ContradictionRecord",
    "CredibilityAssessment",
    "CredibilityEvaluator",
    "DuckDuckGoHtmlSearchProvider",
    "ExtractedDocument",
    "ExtractedSection",
    "FetchResult",
    "ReportGenerator",
    "ResearchBudget",
    "ResearchFetcher",
    "ResearchPipeline",
    "ResearchPlan",
    "ResearchPlanner",
    "ResearchReport",
    "ResearchResult",
    "ResearchSecurityError",
    "ResearchSubquestion",
    "ResearchSynthesis",
    "ResearchSynthesizer",
    "SearchProvider",
    "SearchResult",
    "SearchService",
    "SourceRecord",
    "SourceRegistry",
    "StaticSearchProvider",
    "SynthesizedFinding",
    "register_research_tools",
    "sanitize_search_query",
    "scan_untrusted_web_text",
    "verify_report_citations",
]
