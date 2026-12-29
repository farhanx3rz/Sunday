"""Evidence-preserving synthesis with contradiction & uncertainty disclosure (Phase 7)."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Dict, List, Optional

from sunday.research.claims import ClaimRecord, ContradictionRecord
from sunday.research.credibility import CredibilityAssessment, CredibilityEvaluator
from sunday.research.source_registry import SourceRegistry


_ADVERSARIAL_RATIONALES = {
    "self_contradictory_source",
    "seo_farm_penalty",
    "prompt_injection_detected",
}


@dataclass
class SynthesizedFinding:
    """One synthesized research finding bound strictly to supporting sources."""

    finding_id: str
    claim_id: str
    statement: str
    confidence: float
    status: str  # "corroborated" | "single_source" | "contested" | "uncertain"
    citation_labels: List[str] = field(default_factory=list)
    supporting_source_ids: List[str] = field(default_factory=list)
    caveats: List[str] = field(default_factory=list)
    confidence_badge: str = ""
    adversarial_flags: List[str] = field(default_factory=list)

    def to_dict(self) -> Dict[str, object]:
        return {
            "finding_id": self.finding_id,
            "claim_id": self.claim_id,
            "statement": self.statement,
            "confidence": round(self.confidence, 3),
            "status": self.status,
            "citation_labels": list(self.citation_labels),
            "supporting_source_ids": list(self.supporting_source_ids),
            "caveats": list(self.caveats),
            "confidence_badge": self.confidence_badge,
            "adversarial_flags": list(self.adversarial_flags),
        }


@dataclass
class ResearchSynthesis:
    """Complete synthesis preserving corroboration, conflicts, and uncertainty."""

    research_question: str
    executive_summary: str
    findings: List[SynthesizedFinding] = field(default_factory=list)
    contradictions: List[ContradictionRecord] = field(default_factory=list)
    uncertainties: List[str] = field(default_factory=list)
    confidence_summary: str = "medium"

    def to_dict(self) -> Dict[str, object]:
        return {
            "research_question": self.research_question,
            "executive_summary": self.executive_summary,
            "findings": [f.to_dict() for f in self.findings],
            "contradictions": [c.to_dict() for c in self.contradictions],
            "uncertainties": list(self.uncertainties),
            "confidence_summary": self.confidence_summary,
        }

    def compact_brief(self, *, max_chars: int = 1800) -> str:
        """Render a concise, citation-grounded brief tailored for flash-tier models."""
        lines: List[str] = [
            f"Research: {self.research_question} | Confidence: {self.confidence_summary}",
        ]
        for f in self.findings[:10]:
            tag = f.status.upper().replace("_", "-")
            cites = ", ".join(f"[{c}]" for c in f.citation_labels)
            caveat = f" (caveat: {f.caveats[0]})" if f.caveats else ""
            lines.append(f"- [{tag}] {f.statement} {cites}{caveat}".strip())
        if self.contradictions:
            lines.append(
                "Contradictions: "
                + "; ".join(f"{c.reason}" for c in self.contradictions[:3])
            )
        if self.uncertainties:
            lines.append("Uncertainties: " + "; ".join(self.uncertainties[:3]))
        out = "\n".join(lines)
        if len(out) <= max_chars:
            return out
        return out[: max(0, max_chars - 3)].rstrip() + "..."


class ResearchSynthesizer:
    """Builds grounded findings without fabricating support or hiding conflicts."""

    def synthesize(
        self,
        *,
        research_question: str,
        claims: List[ClaimRecord],
        contradictions: List[ContradictionRecord],
        source_registry: SourceRegistry,
        information_gaps: Optional[List[str]] = None,
        assessments: Optional[Dict[str, CredibilityAssessment]] = None,
    ) -> ResearchSynthesis:
        cred_map = assessments or {}
        injected_source_ids = {
            src.source_id
            for src in source_registry.list_sources()
            if bool(src.untrusted_warnings)
            or (
                cred_map.get(src.source_id) is not None
                and "prompt_injection_detected" in cred_map[src.source_id].rationale
            )
        }
        active_contradictions = [
            con
            for con in contradictions
            if con.source_a_id not in injected_source_ids and con.source_b_id not in injected_source_ids
        ]

        contested_claim_ids = set()
        contra_count_by_claim: Dict[str, int] = {}
        for con in active_contradictions:
            contested_claim_ids.add(con.claim_a_id)
            contested_claim_ids.add(con.claim_b_id)
            contra_count_by_claim[con.claim_a_id] = contra_count_by_claim.get(con.claim_a_id, 0) + 1
            contra_count_by_claim[con.claim_b_id] = contra_count_by_claim.get(con.claim_b_id, 0) + 1

        findings: List[SynthesizedFinding] = []
        uncertainties: List[str] = []

        # Order: corroborated first, then single-source, then contested/uncertain
        ordered_claims = sorted(
            claims,
            key=lambda c: (-len(c.supporting_source_ids()), -c.confidence, c.claim_id),
        )

        for claim in ordered_claims:
            raw_supporting_ids = claim.supporting_source_ids()
            if not raw_supporting_ids:
                uncertainties.append(f"Unverified statement lacked supporting source: {claim.normalized_text}")
                continue
            supporting_ids = [sid for sid in raw_supporting_ids if sid not in injected_source_ids]
            if not supporting_ids:
                uncertainties.append(
                    f"Excluded claim supported solely by prompt-injection-quarantined source(s): {claim.normalized_text}"
                )
                continue
            labels = []
            for sid in supporting_ids:
                src = source_registry.get(sid)
                if src is not None and src.citation_label not in labels:
                    labels.append(src.citation_label)
            if not labels:
                continue

            penalties: List[float] = []
            adv_flags: List[str] = []
            flagged_sources = 0
            for sid in supporting_ids:
                cred = cred_map.get(sid)
                if cred is not None:
                    penalties.append(float(cred.untrusted_penalty))
                    src_flags = [r for r in cred.rationale if r in _ADVERSARIAL_RATIONALES]
                    if src_flags:
                        flagged_sources += 1
                        for fl in src_flags:
                            if fl not in adv_flags:
                                adv_flags.append(fl)

            avg_penalty = (sum(penalties) / len(penalties)) if penalties else 0.0
            effective_conf = max(0.0, float(claim.confidence) - avg_penalty)
            all_adv = bool(supporting_ids) and (flagged_sources == len(supporting_ids))
            caveats = list(dict.fromkeys(claim.unresolved_caveats))

            if claim.claim_id in contested_claim_ids:
                status = "contested"
            elif all_adv and effective_conf < 0.55:
                status = "uncertain"
                caveats.append("Supported only by adversarial/low-credibility source(s)")
            elif len(labels) >= 2 and effective_conf >= 0.55:
                status = "corroborated"
            elif effective_conf < 0.45:
                status = "uncertain"
            else:
                status = "single_source"

            badge = CredibilityEvaluator.format_claim_confidence_summary(
                len(labels),
                contra_count_by_claim.get(claim.claim_id, 0),
                adversarial_flagged=bool(adv_flags),
            )["summary"]

            findings.append(
                SynthesizedFinding(
                    finding_id=f"finding-{len(findings) + 1}",
                    claim_id=claim.claim_id,
                    statement=claim.normalized_text,
                    confidence=effective_conf,
                    status=status,
                    citation_labels=labels,
                    supporting_source_ids=supporting_ids,
                    caveats=caveats,
                    confidence_badge=badge,
                    adversarial_flags=adv_flags,
                )
            )
            if status in {"single_source", "uncertain", "contested"}:
                uncertainties.append(
                    f"[{status}] {claim.normalized_text} ({', '.join(f'[{l}]' for l in labels)})"
                )

        # Rank non-adversarial corroborated claims ahead of penalized/adversarial findings
        status_rank = {"corroborated": 0, "single_source": 1, "contested": 2, "uncertain": 3}
        findings.sort(
            key=lambda f: (bool(f.adversarial_flags), status_rank.get(f.status, 9), -f.confidence, f.claim_id)
        )
        for idx, f in enumerate(findings, start=1):
            f.finding_id = f"finding-{idx}"

        if not findings:
            uncertainties.append(
                "No verified claims met evidence requirements within the configured search budget; report marks findings as uncertain."
            )
        for gap in information_gaps or []:
            if gap not in uncertainties:
                uncertainties.append(gap)

        corroborated_count = sum(1 for f in findings if f.status == "corroborated")
        avg_conf = sum(f.confidence for f in findings) / len(findings) if findings else 0.0
        confidence_summary = (
            "high"
            if corroborated_count >= 2 and not active_contradictions and avg_conf >= 0.70
            else "low"
            if not findings or avg_conf < 0.45 or len(active_contradictions) > len(findings) / 2
            else "medium"
        )

        summary_parts = [
            f"Evaluated {len(source_registry.list_sources())} source(s) for '{research_question}'.",
            f"Extracted {len(findings)} evidence-bound finding(s) ({corroborated_count} corroborated across independent sources).",
        ]
        if active_contradictions:
            summary_parts.append(
                f"Detected {len(active_contradictions)} contradiction(s) across independent sources; conflicting claims are explicitly surfaced below."
            )
        if not findings:
            summary_parts.append("Insufficient corroborated evidence was retrieved; claims remain uncertain.")

        return ResearchSynthesis(
            research_question=research_question,
            executive_summary=" ".join(summary_parts),
            findings=findings,
            contradictions=list(active_contradictions),
            uncertainties=list(dict.fromkeys(uncertainties)),
            confidence_summary=confidence_summary,
        )
