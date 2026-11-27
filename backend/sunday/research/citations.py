"""Structured citations and strict supporting-source validation (Phase 7)."""

from __future__ import annotations

from dataclasses import dataclass, field
import re
from typing import Dict, List, Optional

from sunday.research.claims import ClaimRecord, ClaimRelation
from sunday.research.source_registry import SourceRegistry


class CitationValidationError(ValueError):
    """Raised when a report attempts to cite an unknown or non-supporting source."""


@dataclass
class CitationRecord:
    """Explicit citation binding a claim statement to a supporting source."""

    citation_id: str
    claim_id: str
    source_id: str
    citation_label: str
    url_or_doc_id: str
    locator_section: str
    snippet: str
    retrieved_at: str
    published_at: Optional[str] = None
    relation: ClaimRelation = ClaimRelation.SUPPORT

    def to_dict(self) -> Dict[str, object]:
        return {
            "citation_id": self.citation_id,
            "claim_id": self.claim_id,
            "source_id": self.source_id,
            "citation_label": self.citation_label,
            "url_or_doc_id": self.url_or_doc_id,
            "locator_section": self.locator_section,
            "snippet": self.snippet,
            "retrieved_at": self.retrieved_at,
            "published_at": self.published_at,
            "relation": self.relation.value,
        }


@dataclass
class CitationValidationResult:
    """Outcome of verifying citations against SourceRegistry and ClaimRecord support."""

    valid: bool
    errors: List[str] = field(default_factory=list)
    verified_count: int = 0
    rejected_count: int = 0

    def to_dict(self) -> Dict[str, object]:
        return {
            "valid": self.valid,
            "errors": list(self.errors),
            "verified_count": self.verified_count,
            "rejected_count": self.rejected_count,
        }


_INLINE_CITATION_RE = re.compile(r"\[(S\d+)\]")


class CitationRegistry:
    """Maintains structured citations and guarantees every cited source supports its claim."""

    def __init__(self, source_registry: SourceRegistry) -> None:
        self.source_registry = source_registry
        self._citations: List[CitationRecord] = []

    def build_from_claims(self, claims: List[ClaimRecord]) -> List[CitationRecord]:
        """Register citations only for source locators that support the claim."""
        self._citations.clear()
        for claim in claims:
            for loc in claim.locators:
                rel = claim.source_relations.get(loc.source_id, loc.relation)
                if rel != ClaimRelation.SUPPORT:
                    continue
                src = self.source_registry.get(loc.source_id)
                if src is None:
                    continue
                self._citations.append(
                    CitationRecord(
                        citation_id=f"cit-{len(self._citations) + 1}",
                        claim_id=claim.claim_id,
                        source_id=src.source_id,
                        citation_label=src.citation_label,
                        url_or_doc_id=src.url_or_doc_id,
                        locator_section=loc.section,
                        snippet=loc.snippet,
                        retrieved_at=loc.retrieved_at,
                        published_at=loc.published_at,
                        relation=ClaimRelation.SUPPORT,
                    )
                )
        return list(self._citations)

    def add_citation(self, claim: ClaimRecord, source_id: str) -> CitationRecord:
        """Attach one citation while enforcing that source_id exists and supports the claim."""
        src = self.source_registry.get(source_id)
        if src is None:
            raise CitationValidationError(f"Unknown source_id '{source_id}' cannot be cited")
        rel = claim.source_relations.get(source_id)
        if rel != ClaimRelation.SUPPORT:
            raise CitationValidationError(
                f"Source '{source_id}' has relation '{rel.value if rel else 'none'}' and does not support claim '{claim.claim_id}'"
            )
        matching_loc = next((l for l in claim.locators if l.source_id == source_id), None)
        rec = CitationRecord(
            citation_id=f"cit-{len(self._citations) + 1}",
            claim_id=claim.claim_id,
            source_id=src.source_id,
            citation_label=src.citation_label,
            url_or_doc_id=src.url_or_doc_id,
            locator_section=matching_loc.section if matching_loc else "Overview",
            snippet=matching_loc.snippet if matching_loc else claim.normalized_text[:200],
            retrieved_at=src.retrieved_at,
            published_at=src.published_at,
            relation=ClaimRelation.SUPPORT,
        )
        self._citations.append(rec)
        return rec

    def validate(
        self,
        *,
        claims: List[ClaimRecord],
        report_text: Optional[str] = None,
        statement_citations: Optional[List[Dict[str, object]]] = None,
    ) -> CitationValidationResult:
        """Verify all citation records and optional report inline [S#] labels."""
        errors: List[str] = []
        verified = 0
        rejected = 0
        claims_by_id = {c.claim_id: c for c in claims}

        for cit in self._citations:
            src = self.source_registry.get(cit.source_id)
            claim = claims_by_id.get(cit.claim_id)
            if src is None:
                rejected += 1
                errors.append(f"Citation {cit.citation_id} references unknown source {cit.source_id}")
                continue
            if claim is None:
                rejected += 1
                errors.append(f"Citation {cit.citation_id} references unknown claim {cit.claim_id}")
                continue
            if claim.source_relations.get(cit.source_id) != ClaimRelation.SUPPORT:
                rejected += 1
                errors.append(
                    f"Citation {cit.citation_id} cites {cit.source_id} which does not support {cit.claim_id}"
                )
                continue
            verified += 1

        if statement_citations:
            for item in statement_citations:
                cid = str(item.get("claim_id") or "")
                cited_labels = [str(x) for x in (item.get("citation_labels") or [])]
                claim = claims_by_id.get(cid)
                if claim is None:
                    rejected += 1
                    errors.append(f"Statement references missing claim '{cid}'")
                    continue
                supporting_ids = set(claim.supporting_source_ids())
                for lbl in cited_labels:
                    src = self.source_registry.get_by_label(lbl)
                    if src is None:
                        rejected += 1
                        errors.append(f"Statement for '{cid}' cites unknown label '[{lbl}]'")
                    elif src.source_id not in supporting_ids:
                        rejected += 1
                        errors.append(
                            f"Statement for '{cid}' cites '[{lbl}]' ({src.source_id}) which does not support that claim"
                        )
                    else:
                        verified += 1

        if report_text:
            for lbl in _INLINE_CITATION_RE.findall(report_text):
                src = self.source_registry.get_by_label(lbl)
                if src is None:
                    rejected += 1
                    errors.append(f"Report inline citation '[{lbl}]' does not resolve to any registered source")

        return CitationValidationResult(
            valid=len(errors) == 0,
            errors=errors,
            verified_count=verified,
            rejected_count=rejected,
        )

    def list_citations(self) -> List[CitationRecord]:
        return list(self._citations)


_SYNTHESIS_STOPWORDS = frozenset(
    {
        "that", "this", "with", "from", "were", "have", "been", "they", "their",
        "which", "about", "into", "over", "than", "more", "some", "also", "very",
        "across", "every", "under", "where", "when", "what", "will", "would",
    }
)


_NEGATION_RE = re.compile(
    r"\b(?:not|never|no|failed|cannot|can't|won't|didn't|doesn't|without|zero|neither|none|lack(?:ed|s)?)\b",
    re.IGNORECASE,
)
_NUMBER_RE = re.compile(r"\b\d+(?:\.\d+)?%?")


def _content_tokens(text: str) -> set[str]:
    cleaned = _INLINE_CITATION_RE.sub(" ", text or "")
    return {
        t
        for t in re.findall(r"[a-z0-9]{4,}", cleaned.lower())
        if t not in _SYNTHESIS_STOPWORDS
    }


def _stem_tokens(tokens: set[str]) -> set[str]:
    return {t[:5] if len(t) >= 5 else t for t in tokens}


def _extract_numbers(text: str) -> set[str]:
    cleaned = _INLINE_CITATION_RE.sub(" ", text or "")
    return set(_NUMBER_RE.findall(cleaned))


def enforce_citation_bound_synthesis(
    report_text: str,
    claims: List[ClaimRecord],
    citation_registry: CitationRegistry,
) -> Dict[str, object]:
    """Agent Zero-inspired verification ensuring synthesis sentences align in topic, polarity & numbers with SUPPORT citations."""
    base = citation_registry.validate(claims=claims, report_text=report_text)
    errors = list(base.errors)
    sentences = [s.strip() for s in re.split(r"(?<=[.!?])\s+", (report_text or "").strip()) if s.strip()]
    uncited: List[str] = []
    misaligned: List[str] = []
    polarity_errors: List[str] = []
    numerical_errors: List[str] = []

    for sent in sentences:
        if len(sent.split()) < 4:
            continue
        labels = _INLINE_CITATION_RE.findall(sent)
        if not labels:
            uncited.append(sent[:120])
            errors.append(f"Uncited factual/causal synthesis sentence: '{sent[:80]}'")
            continue
        sent_tokens = _stem_tokens(_content_tokens(sent))
        sent_neg = bool(_NEGATION_RE.search(_INLINE_CITATION_RE.sub(" ", sent)))
        sent_nums = _extract_numbers(sent)
        min_overlap = 1 if len(sent_tokens) <= 2 else 2

        for lbl in labels:
            src = citation_registry.source_registry.get_by_label(lbl)
            if src is None:
                continue
            supporting_claims = [c for c in claims if c.source_relations.get(src.source_id) == ClaimRelation.SUPPORT]
            if not supporting_claims:
                errors.append(f"Inline citation '[{lbl}]' is not bound to any SUPPORT claim")
                continue

            aligned_claim: Optional[ClaimRecord] = None
            best_claim_text = ""
            for sc in supporting_claims:
                loc_text = " ".join(l.snippet for l in sc.locators if l.source_id == src.source_id)
                c_text = f"{sc.normalized_text} {loc_text}"
                claim_tokens = _stem_tokens(_content_tokens(c_text))
                overlap = len(sent_tokens & claim_tokens)
                ratio = overlap / max(1, len(sent_tokens))
                if overlap >= min_overlap and (overlap >= 3 or ratio >= 0.30):
                    aligned_claim = sc
                    best_claim_text = c_text
                    break

            if aligned_claim is None:
                misaligned.append(f"[{lbl}] -> {sent[:80]}")
                errors.append(f"Misaligned citation '[{lbl}]' does not support sentence '{sent[:80]}'")
                continue

            claim_neg = bool(_NEGATION_RE.search(best_claim_text))
            if sent_neg != claim_neg:
                polarity_errors.append(f"[{lbl}] -> {sent[:80]}")
                errors.append(f"Polarity contradiction on citation '[{lbl}]' for sentence '{sent[:80]}'")

            claim_nums = _extract_numbers(best_claim_text)
            if sent_nums and claim_nums and not sent_nums.issubset(claim_nums):
                numerical_errors.append(f"[{lbl}] {sorted(sent_nums)} vs {sorted(claim_nums)}")
                errors.append(f"Numerical contradiction on citation '[{lbl}]': {sorted(sent_nums)} not in {sorted(claim_nums)}")

    return {
        "valid": len(errors) == 0,
        "errors": errors,
        "uncited_sentences": uncited,
        "misaligned_citations": misaligned,
        "polarity_contradictions": polarity_errors,
        "numerical_contradictions": numerical_errors,
        "verified_count": base.verified_count,
        "rejected_count": base.rejected_count + len(uncited) + len(misaligned) + len(polarity_errors) + len(numerical_errors),
    }
