"""Pure-Python memory ranking, BM25 scoring, and hybrid fusion helpers.

Absorbed selectively from Mem0 (commit f1791daa86d469249c9b002f62644d58a1eb96a0, Apache-2.0)
and information retrieval literature (Cormack et al. 2009, Robertson et al. 1994).
Strictly standard library Python: zero external NLP or framework dependencies.
"""

from collections import Counter, defaultdict
from datetime import datetime, timezone
import math
import re
from typing import Any, Dict, List, Optional, Sequence, Set, Tuple

# Built-in stopword set (standard English stopwords for lexical filtering)
STOPWORDS: Set[str] = frozenset({
    "a", "about", "above", "after", "again", "against", "all", "am", "an", "and",
    "any", "are", "aren't", "as", "at", "be", "because", "been", "before", "being",
    "below", "between", "both", "but", "by", "can't", "cannot", "could", "couldn't",
    "did", "didn't", "do", "does", "doesn't", "doing", "don't", "down", "during",
    "each", "few", "for", "from", "further", "had", "hadn't", "has", "hasn't",
    "have", "haven't", "having", "he", "he'd", "he'll", "he's", "her", "here",
    "here's", "hers", "herself", "him", "himself", "his", "how", "how's", "i",
    "i'd", "i'll", "i'm", "i've", "if", "in", "into", "is", "isn't", "it", "it's",
    "its", "itself", "let's", "me", "more", "most", "mustn't", "my", "myself", "no",
    "nor", "not", "of", "off", "on", "once", "only", "or", "other", "ought", "our",
    "ours", "ourselves", "out", "over", "own", "same", "shan't", "she", "she'd",
    "she'll", "she's", "should", "shouldn't", "so", "some", "such", "than", "that",
    "that's", "the", "their", "theirs", "them", "themselves", "then", "there",
    "there's", "these", "they", "they'd", "they'll", "they're", "they've", "this",
    "those", "through", "to", "too", "under", "until", "up", "very", "was",
    "wasn't", "we", "we'd", "we'll", "we're", "we've", "were", "weren't", "what",
    "what's", "when", "when's", "where", "where's", "which", "while", "who",
    "who's", "whom", "why", "why's", "with", "won't", "would", "wouldn't", "you",
    "you'd", "you'll", "you're", "you've", "your", "yours", "yourself", "yourselves",
})

# Token pattern: alphanumeric words, supporting internal underscores or hyphens
TOKEN_PATTERN = re.compile(r"\b[a-zA-Z0-9]+(?:[-_][a-zA-Z0-9]+)*\b")


def tokenize(text: str, filter_stopwords: bool = False) -> List[str]:
    """Tokenize text into lowercase alphanumeric terms.

    Args:
        text: Input string.
        filter_stopwords: If True, remove common English stopwords.

    Returns:
        List of lowercased string tokens.
    """
    if not text or not text.strip():
        return []
    tokens = TOKEN_PATTERN.findall(text.lower())
    if filter_stopwords:
        tokens = [t for t in tokens if t not in STOPWORDS]
    return tokens


class BM25Scorer:
    """Pure-Python Okapi BM25 implementation with smoothed non-negative Lucene IDF.

    Parameters:
        corpus: Sequence of document strings.
        k1: Term frequency saturation parameter (default 1.5).
        b: Document length normalization parameter (default 0.75).
        filter_stopwords: If True, exclude stopwords during tokenization.
    """

    def __init__(
        self,
        corpus: Sequence[str],
        k1: float = 1.5,
        b: float = 0.75,
        filter_stopwords: bool = False,
    ) -> None:
        self.k1 = k1
        self.b = b
        self.filter_stopwords = filter_stopwords
        self.corpus_size = len(corpus)
        self.doc_lengths: List[int] = []
        self.doc_term_freqs: List[Dict[str, int]] = []
        self.df: Dict[str, int] = defaultdict(int)
        self.idf: Dict[str, float] = {}
        self.avgdl: float = 0.0

        if self.corpus_size > 0:
            self._build_index(corpus)

    def _build_index(self, corpus: Sequence[str]) -> None:
        total_len = 0
        for doc in corpus:
            tokens = tokenize(doc, filter_stopwords=self.filter_stopwords)
            length = len(tokens)
            self.doc_lengths.append(length)
            total_len += length

            tf: Dict[str, int] = Counter(tokens)
            self.doc_term_freqs.append(tf)

            for term in tf:
                self.df[term] += 1

        self.avgdl = total_len / self.corpus_size if self.corpus_size > 0 else 0.0

        # Lucene smoothed non-negative IDF: ln(1.0 + (N - n(q) + 0.5) / (n(q) + 0.5)) >= 0
        for term, n_q in self.df.items():
            self.idf[term] = math.log(1.0 + (self.corpus_size - n_q + 0.5) / (n_q + 0.5))

    def score(self, query: str, doc_index: int) -> float:
        """Score document at doc_index against the query.

        Returns 0.0 if index out of bounds, doc is empty, query is empty,
        or no query terms match the document.
        """
        if doc_index < 0 or doc_index >= self.corpus_size:
            return 0.0
        doc_len = self.doc_lengths[doc_index]
        if doc_len == 0 or self.avgdl == 0.0:
            return 0.0

        query_tokens = tokenize(query, filter_stopwords=self.filter_stopwords)
        if not query_tokens:
            return 0.0

        tf = self.doc_term_freqs[doc_index]
        score = 0.0

        for token in query_tokens:
            freq = tf.get(token, 0)
            if freq == 0:
                continue
            idf = self.idf.get(token, 0.0)
            len_norm = 1.0 - self.b + self.b * (doc_len / self.avgdl)
            term_score = idf * (freq * (self.k1 + 1.0)) / (freq + self.k1 * len_norm)
            score += term_score

        return score

    def score_document(self, query: str, document: str) -> float:
        """Score an ad-hoc document against the corpus IDF and average document length."""
        tokens = tokenize(document, filter_stopwords=self.filter_stopwords)
        doc_len = len(tokens)
        if doc_len == 0:
            return 0.0
        avgdl = self.avgdl if self.avgdl > 0.0 else float(doc_len)

        query_tokens = tokenize(query, filter_stopwords=self.filter_stopwords)
        if not query_tokens:
            return 0.0

        tf = Counter(tokens)
        score = 0.0

        for token in query_tokens:
            freq = tf.get(token, 0)
            if freq == 0:
                continue
            # If term is in corpus, use corpus IDF; otherwise use single-document smoothed IDF
            if token in self.idf:
                idf = self.idf[token]
            else:
                idf = math.log(1.0 + (1.0 - 1.0 + 0.5) / (1.0 + 0.5))
            len_norm = 1.0 - self.b + self.b * (doc_len / avgdl)
            term_score = idf * (freq * (self.k1 + 1.0)) / (freq + self.k1 * len_norm)
            score += term_score

        return score

    def score_all(self, query: str) -> List[float]:
        """Compute BM25 scores for all documents in the corpus."""
        return [self.score(query, i) for i in range(self.corpus_size)]

    def rank(self, query: str, top_k: Optional[int] = None) -> List[Tuple[int, float]]:
        """Rank corpus documents by BM25 score descending."""
        scores = self.score_all(query)
        ranked = [(i, score) for i, score in enumerate(scores)]
        ranked.sort(key=lambda x: (-x[1], x[0]))
        if top_k is not None:
            ranked = ranked[:top_k]
        return ranked


def bm25_score(
    query: str,
    document: str,
    corpus: Optional[Sequence[str]] = None,
    avgdl: Optional[float] = None,
    k1: float = 1.5,
    b: float = 0.75,
    filter_stopwords: bool = False,
) -> float:
    """Convenience function to compute BM25 score for a document against a corpus or query.

    If corpus is provided, uses corpus statistics. If corpus is omitted, evaluates document directly.
    """
    if corpus is not None:
        scorer = BM25Scorer(corpus, k1=k1, b=b, filter_stopwords=filter_stopwords)
        return scorer.score_document(query, document)

    scorer = BM25Scorer([document], k1=k1, b=b, filter_stopwords=filter_stopwords)
    if avgdl is not None and avgdl > 0.0:
        scorer.avgdl = avgdl
    return scorer.score(query, 0)


def reciprocal_rank_fusion(
    ranked_lists: Sequence[Sequence[Any]],
    k: int = 60,
    weights: Optional[Sequence[float]] = None,
) -> List[Tuple[Any, float]]:
    """Merge multiple ranked candidate lists using Reciprocal Rank Fusion (RRF).

    Formula:
        RRF(d) = sum_m (w_m / (k + r_m(d)))

    Args:
        ranked_lists: Sequence of ranked lists of item identifiers (rank 1 is best).
        k: Smoothing constant (default 60, per Cormack et al. 2009). Must be strictly positive.
        weights: Optional per-list weight factors (default 1.0 for each list).

    Returns:
        List of (item_id, fused_score) sorted descending with deterministic tie-breaking.
    """
    if k <= 0:
        raise ValueError(f"k must be strictly positive, got {k}")

    if not ranked_lists:
        return []

    if weights is not None and len(weights) != len(ranked_lists):
        raise ValueError(f"Length of weights ({len(weights)}) must match ranked_lists ({len(ranked_lists)})")

    scores: Dict[Any, float] = defaultdict(float)
    min_ranks: Dict[Any, int] = {}

    for list_idx, ranking in enumerate(ranked_lists):
        w = weights[list_idx] if weights is not None else 1.0
        seen_in_list: Set[Any] = set()

        for rank_zero, item in enumerate(ranking):
            if item in seen_in_list:
                continue  # Retain only the best rank for duplicates within a single list
            seen_in_list.add(item)

            rank = rank_zero + 1  # 1-indexed
            scores[item] += w / (k + rank)
            if item not in min_ranks or rank < min_ranks[item]:
                min_ranks[item] = rank

    result = [(item, score) for item, score in scores.items()]
    # Deterministic tie-breaking:
    # 1. Higher fused score descending
    # 2. Lower minimum rank observed across input lists ascending
    # 3. Alphanumeric string representation of item identifier ascending
    result.sort(key=lambda x: (-x[1], min_ranks[x[0]], str(x[0])))
    return result


def exponential_recency_decay(
    created_at: datetime,
    half_life_days: float = 30.0,
    reference_time: Optional[datetime] = None,
) -> float:
    """Compute exponential recency decay factor in range [0.0, 1.0].

    Formula:
        factor = 0.5 ** (delta_days / half_life_days)

    Args:
        created_at: Timestamp when memory or document was created.
        half_life_days: Half-life in days (default 30.0). Must be strictly positive.
        reference_time: Point of comparison (default now).

    Returns:
        Decay factor in [0.0, 1.0]. Future timestamps (delta_days < 0) are clamped to 1.0.
    """
    if half_life_days <= 0.0:
        raise ValueError(f"half_life_days must be positive, got {half_life_days}")

    if reference_time is None:
        reference_time = datetime.now(timezone.utc) if created_at.tzinfo is not None else datetime.now(timezone.utc).replace(tzinfo=None)

    # Align timezone awareness
    if created_at.tzinfo is None and reference_time.tzinfo is not None:
        created_at = created_at.replace(tzinfo=timezone.utc)
    elif created_at.tzinfo is not None and reference_time.tzinfo is None:
        reference_time = reference_time.replace(tzinfo=timezone.utc)

    delta_seconds = (reference_time - created_at).total_seconds()
    delta_days = delta_seconds / 86400.0

    if delta_days <= 0.0:
        return 1.0  # Future timestamps clamped, never amplified > 1.0

    factor = 0.5 ** (delta_days / half_life_days)
    return max(0.0, min(1.0, factor))


def decay_score(
    score: float,
    age_seconds: float,
    half_life_seconds: float,
) -> float:
    """Decay a raw score given an age and half-life in seconds.

    Args:
        score: Initial numerical score.
        age_seconds: Elapsed time in seconds.
        half_life_seconds: Half-life interval in seconds. Must be strictly positive.

    Returns:
        Decayed score.
    """
    if half_life_seconds <= 0.0:
        raise ValueError(f"half_life_seconds must be positive, got {half_life_seconds}")

    age = max(0.0, age_seconds)
    factor = 0.5 ** (age / half_life_seconds)
    return score * factor


def compute_hybrid_score(
    lexical_score: float,
    vector_score: float,
    recency_factor: float,
    importance: float = 0.5,
    entity_score: float = 0.0,
    weights: Optional[Dict[str, float]] = None,
) -> float:
    """Calculate multi-factor composite memory score in range [0.0, 1.0].

    Combines lexical (BM25), vector (cosine similarity), recency decay factor,
    importance rating, and optional entity match score.

    Default weights:
        vector: 0.40, lexical: 0.25, entity: 0.15, recency: 0.10, importance: 0.10 (sum = 1.0)
    """
    default_weights = {
        "vector": 0.40,
        "lexical": 0.25,
        "entity": 0.15,
        "recency": 0.10,
        "importance": 0.10,
    }
    w = dict(default_weights if weights is None else weights)
    total_w = sum(w.values())
    if total_w <= 0.0:
        raise ValueError("Sum of weights must be positive")

    norm_w = {k: v / total_w for k, v in w.items()}

    s_lex = max(0.0, min(1.0, lexical_score))
    s_vec = max(0.0, min(1.0, vector_score))
    s_rec = max(0.0, min(1.0, recency_factor))
    s_imp = max(0.0, min(1.0, importance))
    s_ent = max(0.0, min(1.0, entity_score))

    score = (
        norm_w.get("lexical", 0.0) * s_lex
        + norm_w.get("vector", 0.0) * s_vec
        + norm_w.get("recency", 0.0) * s_rec
        + norm_w.get("importance", 0.0) * s_imp
        + norm_w.get("entity", 0.0) * s_ent
    )
    return max(0.0, min(1.0, score))
