"""Structured research report generation and citation verification (Phase 7)."""

from __future__ import annotations

from dataclasses import dataclass, field
import re
from typing import Dict, List
import uuid

from sunday.research.citations import CitationRegistry, CitationValidationResult
from sunday.research.claims import ClaimRecord
from sunday.research.credibility import CredibilityAssessment
from sunday.research.source_registry import SourceRecord, SourceRegistry
from sunday.research.synthesis import ResearchSynthesis


_INLINE_LABEL_RE = re.compile(r"\[(S\d+)\]")


@dataclass
class ResearchReport:
    """Final evidence-backed research report with verified citations."""

    report_id: str
    title: str
    research_question: str
    executive_summary: str
    markdown: str
    references: List[Dict[str, object]] = field(default_factory=list)
    citation_validation: CitationValidationResult = field(
        default_factory=lambda: CitationValidationResult(valid=True)
    )

    def to_dict(self) -> Dict[str, object]:
        return {
            "report_id": self.report_id,
            "title": self.title,
            "research_question": self.research_question,
            "executive_summary": self.executive_summary,
            "markdown": self.markdown,
            "references": list(self.references),
            "citation_validation": self.citation_validation.to_dict(),
        }


def verify_report_citations(
    markdown: str,
    *,
    source_registry: SourceRegistry,
    citation_registry: CitationRegistry,
    claims: List[ClaimRecord],
    synthesis: ResearchSynthesis,
) -> CitationValidationResult:
    """Verify every inline [S#] in the rendered report resolves to a supporting source."""
    statement_checks = [
        {
            "claim_id": f.claim_id,
            "citation_labels": list(f.citation_labels),
        }
        for f in synthesis.findings
    ]
    res = citation_registry.validate(
        claims=claims,
        report_text=markdown,
        statement_citations=statement_checks,
    )
    # Also ensure every inline citation referenced anywhere in markdown appears in source_registry
    labels_in_text = set(_INLINE_LABEL_RE.findall(markdown or ""))
    missing = [lbl for lbl in sorted(labels_in_text) if source_registry.get_by_label(lbl) is None]
    if missing:
        res.valid = False
        for lbl in missing:
            res.errors.append(f"Unresolved inline citation [{lbl}] in report body")
    return res


class ReportGenerator:
    """Renders verified Markdown and reference tables from synthesis + provenance."""

    def generate(
        self,
        *,
        synthesis: ResearchSynthesis,
        source_registry: SourceRegistry,
        citation_registry: CitationRegistry,
        claims: List[ClaimRecord],
        assessments: Dict[str, CredibilityAssessment],
    ) -> ResearchReport:
        sources: List[SourceRecord] = source_registry.list_sources()
        lines: List[str] = [
            f"# Research Report: {synthesis.research_question}",
            "",
            f"**Confidence:** {synthesis.confidence_summary.upper()}",
            "",
            "## Executive Summary",
            synthesis.executive_summary,
            "",
            "## Key Findings",
        ]

        if synthesis.findings:
            for finding in synthesis.findings:
                cites = " ".join(f"[{lbl}]" for lbl in finding.citation_labels)
                tag = finding.status.replace("_", " ").title()
                badge_suffix = f" — _{finding.confidence_badge}_" if getattr(finding, "confidence_badge", "") else ""
                lines.append(f"- **({tag}, {finding.confidence:.2f})** {finding.statement} {cites}{badge_suffix}")
        else:
            lines.append("- No verified findings met minimum citation support; outcome remains uncertain.")

        lines.extend(["", "## Contradictions & Conflicting Evidence"])
        if synthesis.contradictions:
            for con in synthesis.contradictions:
                src_a = source_registry.get(con.source_a_id)
                src_b = source_registry.get(con.source_b_id)
                lbl_a = f"[{src_a.citation_label}]" if src_a else con.source_a_id
                lbl_b = f"[{src_b.citation_label}]" if src_b else con.source_b_id
                lines.append(
                    f"- **{con.reason}:** {lbl_a} \"{con.claim_a_text}\" vs. {lbl_b} \"{con.claim_b_text}\""
                )
        else:
            lines.append("- No direct contradictions detected across retrieved sources.")

        lines.extend(["", "## Uncertainties & Caveats"])
        if synthesis.uncertainties:
            for item in synthesis.uncertainties[:12]:
                lines.append(f"- {item}")
        else:
            lines.append("- None noted.")

        adv_keys = {"self_contradictory_source", "seo_farm_penalty", "prompt_injection_detected"}
        flagged_sources = [
            s for s in sources
            if s.untrusted_warnings
            or (assessments.get(s.source_id) and any(r in adv_keys for r in assessments[s.source_id].rationale))
        ]
        if flagged_sources:
            lines.extend(["", "## Untrusted Content Security Notes"])
            for s in flagged_sources:
                cred = assessments.get(s.source_id)
                adv_reasons = [r for r in (cred.rationale if cred else []) if r in adv_keys]
                detail_parts = []
                if s.untrusted_warnings:
                    detail_parts.append(f"{len(s.untrusted_warnings)} untrusted instruction pattern(s)")
                if adv_reasons:
                    detail_parts.append("adversarial flags: " + ", ".join(adv_reasons))
                lines.append(
                    f"- Source [{s.citation_label}] (`{s.url_or_doc_id}`) flagged ({'; '.join(detail_parts)}); quarantined strictly as inert data."
                )

        lines.extend(["", "## References"])
        references: List[Dict[str, object]] = []
        for s in sources:
            cred = assessments.get(s.source_id)
            score_str = f"{cred.score:.2f} ({cred.tier})" if cred else "n/a"
            pub_str = s.published_at or "unknown"
            lines.append(
                f"- **[{s.citation_label}]** {s.title} — `{s.url_or_doc_id}` (published: {pub_str}, retrieved: {s.retrieved_at}, credibility: {score_str}, sha256: `{s.content_hash[:12]}`)"
            )
            references.append(
                {
                    "citation_label": s.citation_label,
                    "source_id": s.source_id,
                    "title": s.title,
                    "url_or_doc_id": s.url_or_doc_id,
                    "source_type": s.source_type,
                    "published_at": s.published_at,
                    "retrieved_at": s.retrieved_at,
                    "content_hash": s.content_hash,
                    "credibility": cred.to_dict() if cred else None,
                }
            )

        markdown = "\n".join(lines).strip() + "\n"
        validation = verify_report_citations(
            markdown,
            source_registry=source_registry,
            citation_registry=citation_registry,
            claims=claims,
            synthesis=synthesis,
        )

        return ResearchReport(
            report_id=str(uuid.uuid4()),
            title=f"Research Report: {synthesis.research_question}",
            research_question=synthesis.research_question,
            executive_summary=synthesis.executive_summary,
            markdown=markdown,
            references=references,
            citation_validation=validation,
        )
