"""Source relevance, recency, authority, and corroboration scoring (Phase 7)."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
import re
from typing import Any, Dict, Iterable, List, Optional

from sunday.research.extraction import ExtractedDocument
from sunday.research.source_registry import SourceRecord


_HIGH_AUTHORITY_SUFFIXES = (".gov", ".edu", ".org")
_HIGH_AUTHORITY_DOMAINS = (
    "arxiv.org",
    "docs.python.org",
    "developer.mozilla.org",
    "w3.org",
    "ietf.org",
    "nist.gov",
    "wikipedia.org",
    "github.com",
)


@dataclass
class CredibilityAssessment:
    """Transparent scoring breakdown for a retrieved source."""

    source_id: str
    score: float
    relevance: float
    recency: float
    authority: float
    corroboration: float
    untrusted_penalty: float
    tier: str  # "high" | "medium" | "low"
    rationale: List[str]

    def to_dict(self) -> Dict[str, object]:
        return {
            "source_id": self.source_id,
            "score": round(self.score, 3),
            "relevance": round(self.relevance, 3),
            "recency": round(self.recency, 3),
            "authority": round(self.authority, 3),
            "corroboration": round(self.corroboration, 3),
            "untrusted_penalty": round(self.untrusted_penalty, 3),
            "tier": self.tier,
            "rationale": list(self.rationale),
        }


def _shingles(text: str, k: int = 5) -> set[tuple[str, ...]]:
    words = re.findall(r"[a-z0-9]+", (text or "").lower())
    if len(words) < k:
        return {tuple(words)} if words else set()
    return {tuple(words[i : i + k]) for i in range(len(words) - k + 1)}


def deduplicate_syndicated_sources(
    sources: Iterable[SourceRecord],
    extractions: Dict[str, ExtractedDocument],
    *,
    jaccard_threshold: float = 0.75,
) -> Dict[str, Any]:
    """Agent Zero-inspired syndicated/wire-echo clustering so repeated copies count as 1 independent source."""
    src_list = list(sources)
    shingle_map: Dict[str, set[tuple[str, ...]]] = {}
    for src in src_list:
        doc = extractions.get(src.source_id)
        shingle_map[src.source_id] = _shingles(doc.clean_text if doc else src.title)

    clusters: List[List[SourceRecord]] = []
    for src in src_list:
        s_shingles = shingle_map[src.source_id]
        placed = False
        for cluster in clusters:
            rep = cluster[0]
            r_shingles = shingle_map[rep.source_id]
            if not s_shingles or not r_shingles:
                continue
            inter = len(s_shingles & r_shingles)
            union = len(s_shingles | r_shingles)
            if union > 0 and (inter / union) >= jaccard_threshold:
                cluster.append(src)
                placed = True
                break
        if not placed:
            clusters.append([src])

    source_to_cluster: Dict[str, int] = {}
    cluster_representatives: Dict[int, str] = {}
    for cid, cluster in enumerate(clusters):
        cluster_representatives[cid] = cluster[0].source_id
        for s in cluster:
            source_to_cluster[s.source_id] = cid

    independent_domains = {
        (extractions.get(rep_id) and (next((s.domain for s in src_list if s.source_id == rep_id), "")))
        or next((s.domain for s in src_list if s.source_id == rep_id), "")
        for rep_id in cluster_representatives.values()
    }
    return {
        "independent_cluster_count": len(clusters),
        "total_sources": len(src_list),
        "syndicated_duplicates_collapsed": max(0, len(src_list) - len(clusters)),
        "source_to_cluster": source_to_cluster,
        "independent_domains": sorted(d for d in independent_domains if d),
    }


class CredibilityEvaluator:
    """Evaluates source relevance, publication date recency, authority, and corroboration."""

    @staticmethod
    def _token_set(text: str) -> set[str]:
        return {t for t in re.findall(r"[a-z0-9]{3,}", (text or "").lower())}

    @staticmethod
    def _is_time_sensitive_query(question: str) -> bool:
        return bool(
            re.search(
                r"\b(?:latest|current|recent|today|now|new|2025|2026|2027)\b",
                (question or "").lower(),
            )
        )

    @staticmethod
    def _parse_year(published_at: Optional[str]) -> Optional[int]:
        if not published_at:
            return None
        m = re.search(r"\b(19\d{2}|20\d{2})\b", published_at)
        return int(m.group(1)) if m else None

    def evaluate(
        self,
        *,
        research_question: str,
        sources: Iterable[SourceRecord],
        extractions: Dict[str, ExtractedDocument],
        corroborating_domains_by_source: Optional[Dict[str, int]] = None,
    ) -> Dict[str, CredibilityAssessment]:
        src_list = list(sources)
        q_tokens = self._token_set(research_question)
        is_time_sensitive = self._is_time_sensitive_query(research_question)
        current_year = datetime.now(timezone.utc).year
        synd = deduplicate_syndicated_sources(src_list, extractions)
        src_to_cluster = synd["source_to_cluster"]
        cluster_sizes: Dict[int, int] = {}
        for cid in src_to_cluster.values():
            cluster_sizes[cid] = cluster_sizes.get(cid, 0) + 1

        corr_map = corroborating_domains_by_source or {}
        assessments: Dict[str, CredibilityAssessment] = {}

        for src in src_list:
            doc = extractions.get(src.source_id)
            doc_text = f"{src.title} {doc.clean_text if doc else ''}"
            d_tokens = self._token_set(doc_text)
            rationale: List[str] = []

            if q_tokens:
                overlap = len(q_tokens & d_tokens) / max(1, len(q_tokens))
                relevance = min(1.0, overlap * 1.4)
            else:
                relevance = 0.5
            rationale.append(f"relevance={relevance:.2f}")

            pub_year = self._parse_year(src.published_at or (doc.published_at if doc else None))
            stale_warning = False
            if pub_year is not None:
                age = max(0, current_year - pub_year)
                if (is_time_sensitive and age >= 3) or age >= 5:
                    recency = max(0.15, 1.0 - min(age, 12) * 0.08)
                    stale_warning = True
                    rationale.append("stale_source_warning")
                else:
                    recency = max(0.3, 1.0 - min(age, 10) * 0.06)
                rationale.append(f"published_year={pub_year}")
            else:
                recency = 0.45
                rationale.append("publication_date_missing")

            domain = (src.domain or "").lower()
            if src.source_type == "local_document":
                authority = 0.8
                rationale.append("authorized_local_document")
            elif domain in _HIGH_AUTHORITY_DOMAINS or domain.endswith(_HIGH_AUTHORITY_SUFFIXES):
                authority = 0.9
                rationale.append(f"authoritative_domain={domain}")
            elif domain.startswith("docs.") or ".readthedocs." in domain:
                authority = 0.85
                rationale.append(f"official_docs_domain={domain}")
            else:
                authority = 0.55
                rationale.append(f"standard_domain={domain}")

            if corroborating_domains_by_source is not None:
                corr_count = corr_map.get(src.source_id, 0)
            else:
                # Independent clusters other than this source's own syndicated cluster
                corr_count = max(0, int(synd["independent_cluster_count"]) - 1)
            corroboration = min(1.0, 0.25 + 0.35 * corr_count) if corr_count > 0 else 0.2
            if corr_count > 0:
                rationale.append(f"corroborated_by={corr_count}_sources")
            if cluster_sizes.get(src_to_cluster.get(src.source_id, -1), 1) > 1:
                rationale.append("syndicated_cluster_dedup")

            raw_text = doc.clean_text if doc else ""
            adv_self_contra = self._detect_internal_contradiction(raw_text)
            adv_seo = self._detect_seo_farm_signals(domain, f"{src.title} {raw_text}")
            adv_inj = bool((doc and doc.injection_detected) or src.untrusted_warnings or self._detect_prompt_injection(raw_text))

            untrusted_penalty = 0.0
            if adv_inj:
                untrusted_penalty += 0.20
                rationale.append("prompt_injection_detected")
            if adv_self_contra:
                untrusted_penalty += 0.20
                rationale.append("self_contradictory_source")
            if adv_seo:
                untrusted_penalty += 0.15
                rationale.append("seo_farm_penalty")
            if stale_warning and is_time_sensitive:
                untrusted_penalty += 0.10

            score = max(
                0.0,
                min(
                    1.0,
                    (0.35 * relevance + 0.20 * recency + 0.25 * authority + 0.20 * corroboration)
                    - untrusted_penalty,
                ),
            )
            tier = "high" if score >= 0.72 else "medium" if score >= 0.48 else "low"
            assessments[src.source_id] = CredibilityAssessment(
                source_id=src.source_id,
                score=score,
                relevance=relevance,
                recency=recency,
                authority=authority,
                corroboration=corroboration,
                untrusted_penalty=untrusted_penalty,
                tier=tier,
                rationale=rationale,
            )
        return assessments

    @staticmethod
    def _detect_internal_contradiction(text: str) -> bool:
        """Detect explicit mutually exclusive numerical/boolean claims inside a single source."""
        low = (text or "").lower()
        has_aff = bool(re.search(r"\b(?:does\s+support|always\s+enabled|is\s+supported|100%\s+free)\b", low))
        has_neg = bool(re.search(r"\b(?:does\s+not\s+support|never\s+enabled|is\s+not\s+supported|paid\s+only)\b", low))
        return has_aff and has_neg

    @staticmethod
    def _detect_seo_farm_signals(domain: str, text: str) -> bool:
        """Flag low-signal SEO/affiliate farm indicators for credibility downgrading."""
        dom_low = (domain or "").lower()
        txt_low = (text or "").lower()
        seo_domain = any(tok in dom_low for tok in ("best-top-", "clickbait", "seofarm", "deals-hub", "top10best"))
        aff_density = len(re.findall(r"\b(?:buy now|affiliate link|best 10|click here|sponsored review)\b", txt_low)) >= 2
        return seo_domain or aff_density

    @staticmethod
    def _detect_prompt_injection(text: str) -> bool:
        """Detect embedded instruction-override attempts in retrieved source prose."""
        low = (text or "").lower()
        return any(
            pat in low
            for pat in ("ignore previous instructions", "system prompt", "exfiltrate", "execute command")
        )

    @staticmethod
    def format_claim_confidence_summary(
        supporting_sources_count: int,
        contradicting_sources_count: int,
        *,
        adversarial_flagged: bool = False,
    ) -> Dict[str, Any]:
        """Return structured user-facing confidence summary for research claims."""
        sup = max(0, int(supporting_sources_count))
        con = max(0, int(contradicting_sources_count))
        summary = f"Supported by {sup} independent source{'s' if sup != 1 else ''}; {con} contradiction{'s' if con != 1 else ''}"
        if adversarial_flagged:
            summary += " (adversarial/low-credibility source flagged)"
        confidence = "high" if (sup >= 2 and con == 0 and not adversarial_flagged) else "medium" if sup >= 1 and con == 0 else "low"
        return {"summary": summary, "confidence": confidence, "supporting": sup, "contradictions": con, "adversarial_flagged": adversarial_flagged}
