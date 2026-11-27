"""Claim extraction, locator binding, corroboration, and contradiction detection (Phase 7)."""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
import re
from typing import Dict, List, Optional, Tuple

from sunday.research.credibility import CredibilityAssessment
from sunday.research.extraction import ExtractedDocument, scan_untrusted_web_text
from sunday.research.source_registry import SourceRecord


class ClaimRelation(str, Enum):
    """Relationship between a source and a claim."""

    SUPPORT = "support"
    CONTRADICT = "contradict"
    MENTION = "mention"


@dataclass
class ClaimLocator:
    """Exact source provenance locator for a claim."""

    source_id: str
    url_or_doc_id: str
    section: str
    snippet: str
    retrieved_at: str
    published_at: Optional[str] = None
    relation: ClaimRelation = ClaimRelation.SUPPORT

    def to_dict(self) -> Dict[str, object]:
        return {
            "source_id": self.source_id,
            "url_or_doc_id": self.url_or_doc_id,
            "section": self.section,
            "snippet": self.snippet,
            "retrieved_at": self.retrieved_at,
            "published_at": self.published_at,
            "relation": self.relation.value,
        }


@dataclass
class ClaimRecord:
    """Structured Blueprint 7C claim record."""

    claim_id: str
    normalized_text: str
    source_ids: List[str] = field(default_factory=list)
    source_locations: List[str] = field(default_factory=list)
    retrieved_at: str = ""
    published_at: Optional[str] = None
    locators: List[ClaimLocator] = field(default_factory=list)
    relation: ClaimRelation = ClaimRelation.SUPPORT
    source_relations: Dict[str, ClaimRelation] = field(default_factory=dict)
    confidence: float = 0.5
    unresolved_caveats: List[str] = field(default_factory=list)
    topic_tokens: Tuple[str, ...] = field(default_factory=tuple)

    def supporting_source_ids(self) -> List[str]:
        return [
            sid
            for sid in self.source_ids
            if self.source_relations.get(sid, self.relation) == ClaimRelation.SUPPORT
        ]

    def to_dict(self) -> Dict[str, object]:
        return {
            "claim_id": self.claim_id,
            "normalized_text": self.normalized_text,
            "source_ids": list(self.source_ids),
            "source_locations": list(self.source_locations),
            "retrieved_at": self.retrieved_at,
            "published_at": self.published_at,
            "locators": [loc.to_dict() for loc in self.locators],
            "relation": self.relation.value,
            "source_relations": {k: v.value for k, v in self.source_relations.items()},
            "confidence": round(self.confidence, 3),
            "unresolved_caveats": list(self.unresolved_caveats),
        }


@dataclass
class ContradictionRecord:
    """Pair of independent sources making incompatible claims."""

    contradiction_id: str
    claim_a_id: str
    claim_b_id: str
    claim_a_text: str
    claim_b_text: str
    source_a_id: str
    source_b_id: str
    reason: str
    severity: str = "high"

    def to_dict(self) -> Dict[str, object]:
        return {
            "contradiction_id": self.contradiction_id,
            "claim_a_id": self.claim_a_id,
            "claim_b_id": self.claim_b_id,
            "claim_a_text": self.claim_a_text,
            "claim_b_text": self.claim_b_text,
            "source_a_id": self.source_a_id,
            "source_b_id": self.source_b_id,
            "reason": self.reason,
            "severity": self.severity,
        }


_STOPWORDS = frozenset(
    {
        "the", "and", "for", "that", "this", "with", "from", "into", "about", "have", "has",
        "had", "are", "was", "were", "will", "would", "could", "should", "can", "may",
        "might", "its", "their", "them", "they", "been", "being", "also", "than", "then",
        "more", "most", "very", "such", "only", "when", "where", "which", "while", "what",
        "not", "never", "cannot", "does", "doesn", "didn", "isn", "aren", "won",
        "without", "none", "neither", "nor",
    }
)

_NEGATION_RE = re.compile(
    r"\b(?:not|never|no\s+longer|cannot|can't|won't|isn't|aren't|doesn't|does\s+not|"
    r"do\s+not|did\s+not|unsupported|fails?\s+to|prohibited|forbidden|disabled|lacks?)\b",
    re.IGNORECASE,
)

_NUMBER_UNIT_RE = re.compile(
    r"\b(\d+(?:\.\d+)?)\s*(%|percent|ms|s|sec|seconds|minutes|hours|days|gb|mb|kb|tb|x|usd|\$)?\b",
    re.IGNORECASE,
)


def _split_sentences(text: str) -> List[str]:
    cleaned = " ".join((text or "").split())
    if not cleaned:
        return []
    parts = re.split(r"(?<=[.!?])\s+(?=[A-Z0-9\"'(])", cleaned)
    return [p.strip() for p in parts if len(p.strip()) >= 20]


def _topic_tokens(sentence: str) -> Tuple[str, ...]:
    tokens = []
    for tok in re.findall(r"[a-z]{3,}", sentence.lower()):
        if tok not in _STOPWORDS:
            tokens.append(tok)
    return tuple(dict.fromkeys(tokens))


def _is_negated(sentence: str) -> bool:
    return bool(_NEGATION_RE.search(sentence))


def _extract_numbers(sentence: str) -> List[Tuple[str, str]]:
    out: List[Tuple[str, str]] = []
    for num, unit in _NUMBER_UNIT_RE.findall(sentence):
        norm_unit = (unit or "").lower()
        if norm_unit == "percent":
            norm_unit = "%"
        out.append((num, norm_unit))
    return out


class ClaimExtractor:
    """Extracts located claims, groups corroborations, and surfaces contradictions."""

    def extract(
        self,
        *,
        sources: Dict[str, SourceRecord],
        extractions: Dict[str, ExtractedDocument],
        assessments: Optional[Dict[str, CredibilityAssessment]] = None,
        max_claims: int = 30,
    ) -> Tuple[List[ClaimRecord], List[ContradictionRecord]]:
        raw_claims: List[ClaimRecord] = []
        seen_normalized = set()

        for sid, doc in extractions.items():
            src = sources.get(sid)
            if src is None:
                continue
            cred = assessments.get(sid).score if assessments and sid in assessments else 0.55
            for sec in doc.sections:
                for sentence in _split_sentences(sec.text):
                    if scan_untrusted_web_text(sentence):
                        continue
                    norm = " ".join(sentence.split())
                    if len(norm) > 420:
                        norm = norm[:417] + "..."
                    key = (sid, norm.lower())
                    if key in seen_normalized:
                        continue
                    seen_normalized.add(key)

                    tokens = _topic_tokens(norm)
                    if len(tokens) < 2:
                        continue

                    locator = ClaimLocator(
                        source_id=sid,
                        url_or_doc_id=src.url_or_doc_id,
                        section=sec.heading,
                        snippet=norm[:240],
                        retrieved_at=src.retrieved_at,
                        published_at=src.published_at or doc.published_at,
                        relation=ClaimRelation.SUPPORT,
                    )
                    caveats: List[str] = []
                    if not locator.published_at:
                        caveats.append("Source publication date unavailable")
                    if doc.injection_detected:
                        caveats.append("Source contained untrusted prompt-injection markers that were ignored")

                    raw_claims.append(
                        ClaimRecord(
                            claim_id=f"claim-{len(raw_claims) + 1}",
                            normalized_text=norm,
                            source_ids=[sid],
                            source_locations=[src.url_or_doc_id],
                            retrieved_at=src.retrieved_at,
                            published_at=locator.published_at,
                            locators=[locator],
                            relation=ClaimRelation.SUPPORT,
                            source_relations={sid: ClaimRelation.SUPPORT},
                            confidence=min(0.85, max(0.25, cred * 0.85)),
                            unresolved_caveats=caveats,
                            topic_tokens=tokens,
                        )
                    )
                    if len(raw_claims) >= max_claims * 2:
                        break
                if len(raw_claims) >= max_claims * 2:
                    break

        merged_claims: List[ClaimRecord] = []
        contradictions: List[ContradictionRecord] = []
        seen_contradiction_pairs = set()

        for candidate in raw_claims:
            cand_set = set(candidate.topic_tokens)
            cand_neg = _is_negated(candidate.normalized_text)
            cand_nums = _extract_numbers(candidate.normalized_text)
            merged = False

            for existing in merged_claims:
                if candidate.source_ids[0] in existing.source_ids:
                    continue
                ex_set = set(existing.topic_tokens)
                union = cand_set | ex_set
                inter = cand_set & ex_set
                jaccard = len(inter) / max(1, len(union))
                overlap_count = len(inter)
                if overlap_count < 2 or (jaccard < 0.38 and overlap_count < 3):
                    continue

                ex_neg = _is_negated(existing.normalized_text)
                ex_nums = _extract_numbers(existing.normalized_text)

                conflict_reason: Optional[str] = None
                if cand_neg != ex_neg:
                    conflict_reason = "Polarity conflict between independent sources"
                elif cand_nums and ex_nums and cand_nums != ex_nums and overlap_count >= 2:
                    # Only treat as numeric conflict if same unit family or unitless count differs
                    units_c = {u for _, u in cand_nums}
                    units_e = {u for _, u in ex_nums}
                    if units_c & units_e or (not any(units_c) and not any(units_e)):
                        conflict_reason = f"Conflicting values reported ({cand_nums[0][0]}{cand_nums[0][1]} vs {ex_nums[0][0]}{ex_nums[0][1]})"

                if conflict_reason:
                    pair_key = tuple(sorted([existing.claim_id, candidate.claim_id]))
                    if pair_key not in seen_contradiction_pairs:
                        seen_contradiction_pairs.add(pair_key)
                        contradictions.append(
                            ContradictionRecord(
                                contradiction_id=f"contra-{len(contradictions) + 1}",
                                claim_a_id=existing.claim_id,
                                claim_b_id=candidate.claim_id,
                                claim_a_text=existing.normalized_text,
                                claim_b_text=candidate.normalized_text,
                                source_a_id=existing.source_ids[0],
                                source_b_id=candidate.source_ids[0],
                                reason=conflict_reason,
                            )
                        )
                        existing.unresolved_caveats.append(
                            f"Contradicted by {candidate.source_ids[0]}: {conflict_reason}"
                        )
                        candidate.unresolved_caveats.append(
                            f"Contradicted by {existing.source_ids[0]}: {conflict_reason}"
                        )
                        existing.confidence = max(0.2, existing.confidence - 0.15)
                        candidate.confidence = max(0.2, candidate.confidence - 0.15)
                    continue

                # Independent corroboration
                sid = candidate.source_ids[0]
                loc = candidate.source_locations[0]
                if sid not in existing.source_ids:
                    existing.source_ids.append(sid)
                if loc not in existing.source_locations:
                    existing.source_locations.append(loc)
                existing.locators.extend(candidate.locators)
                existing.source_relations[sid] = ClaimRelation.SUPPORT
                existing.confidence = min(0.98, existing.confidence + 0.18)
                merged = True
                break

            if not merged:
                merged_claims.append(candidate)

        for idx, cl in enumerate(merged_claims[:max_claims], start=1):
            cl.claim_id = f"claim-{idx}"
            if len(cl.source_ids) == 1 and "Single-source claim; awaiting independent corroboration" not in cl.unresolved_caveats:
                cl.unresolved_caveats.append("Single-source claim; awaiting independent corroboration")

        # Re-number contradictions against surviving claims
        return merged_claims[:max_claims], contradictions
