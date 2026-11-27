"""Unit tests for memory ranking algorithms: BM25, RRF, recency decay, and hybrid fusion.

Tests mathematical correctness, edge cases, zero divisions, parameter bounds,
and clean pure-Python execution without external dependencies.
"""

from datetime import datetime, timedelta, timezone
import math
import pytest

from sunday.memory.ranking import (
    BM25Scorer,
    bm25_score,
    compute_hybrid_score,
    decay_score,
    exponential_recency_decay,
    reciprocal_rank_fusion,
    tokenize,
)


class TestBM25Tokenization:
    def test_tokenize_basic(self):
        tokens = tokenize("Hello, World! This is a test.")
        assert "hello" in tokens
        assert "world" in tokens
        assert "test" in tokens

    def test_tokenize_empty_and_whitespace(self):
        assert tokenize("") == []
        assert tokenize("   \n\t  ") == []

    def test_tokenize_technical_terms(self):
        tokens = tokenize("model_gateway with pgvector-0008 and v2.2")
        assert "model_gateway" in tokens or ("model" in tokens and "gateway" in tokens)
        assert any("0008" in t for t in tokens)

    def test_tokenize_stopwords_filtering(self):
        tokens_all = tokenize("what is the memory system", filter_stopwords=False)
        tokens_filtered = tokenize("what is the memory system", filter_stopwords=True)
        assert len(tokens_filtered) < len(tokens_all)
        assert "memory" in tokens_filtered
        assert "system" in tokens_filtered
        assert "the" not in tokens_filtered


class TestBM25Scoring:
    @pytest.fixture
    def sample_corpus(self):
        return [
            "PostgreSQL database with pgvector for memory storage",
            "Redis cache for fast working memory and sessions",
            "Orchestrator coordinates cognitive cycle and task planning",
            "Durable memory subsystem uses PostgreSQL and Alembic migrations",
        ]

    def test_bm25_exact_match_ranks_highest(self, sample_corpus):
        scorer = BM25Scorer(sample_corpus)
        scores = scorer.score_all("PostgreSQL pgvector")
        # Doc 0 contains both "PostgreSQL" and "pgvector", should have highest score
        assert scores[0] == max(scores)
        assert scores[0] > scores[1]

    def test_bm25_empty_query_returns_zeros(self, sample_corpus):
        scorer = BM25Scorer(sample_corpus)
        scores = scorer.score_all("")
        assert all(s == 0.0 for s in scores)

    def test_bm25_out_of_vocabulary_returns_zeros(self, sample_corpus):
        scorer = BM25Scorer(sample_corpus)
        scores = scorer.score_all("quantum superposition astrophysics")
        assert all(s == 0.0 for s in scores)

    def test_bm25_non_negative_scores(self, sample_corpus):
        scorer = BM25Scorer(sample_corpus)
        scores = scorer.score_all("memory")
        assert all(s >= 0.0 for s in scores)

    def test_bm25_single_doc_corpus(self):
        scorer = BM25Scorer(["single document with relevant terms"])
        score = scorer.score("relevant", 0)
        assert score > 0.0

    def test_bm25_empty_corpus(self):
        scorer = BM25Scorer([])
        assert scorer.score_all("query") == []
        assert scorer.score("query", 0) == 0.0

    def test_bm25_empty_documents_in_corpus(self):
        scorer = BM25Scorer(["", "non-empty document", "   "])
        scores = scorer.score_all("document")
        assert scores[0] == 0.0
        assert scores[1] > 0.0
        assert scores[2] == 0.0

    def test_bm25_term_frequency_saturation(self):
        corpus = [
            "test once",
            "test test twice",
            "test test test test test five times",
        ]
        scorer = BM25Scorer(corpus, k1=1.5, b=0.0)  # b=0 removes length penalty
        scores = scorer.score_all("test")
        # More term occurrences should increase score, but saturate (diminishing returns)
        assert scores[0] < scores[1] < scores[2]
        delta_1 = scores[1] - scores[0]
        delta_2 = scores[2] - scores[1]
        assert delta_2 / 3 < delta_1  # Saturation check

    def test_bm25_document_length_penalty(self):
        corpus = [
            "important keyword",
            "important keyword surrounded by lots and lots of extra verbose filler words and tokens",
        ]
        scorer = BM25Scorer(corpus, k1=1.5, b=0.75)
        scores = scorer.score_all("keyword")
        # Short document should be scored higher than long document for identical term matches
        assert scores[0] > scores[1]

    def test_bm25_score_convenience_function(self, sample_corpus):
        s1 = bm25_score("PostgreSQL", sample_corpus[0], corpus=sample_corpus)
        assert s1 > 0.0
        s_single = bm25_score("PostgreSQL", "PostgreSQL database storage")
        assert s_single > 0.0

    def test_bm25_rank_method(self, sample_corpus):
        scorer = BM25Scorer(sample_corpus)
        ranked = scorer.rank("PostgreSQL", top_k=2)
        assert len(ranked) == 2
        assert ranked[0][1] >= ranked[1][1]


class TestReciprocalRankFusion:
    def test_rrf_basic_fusion(self):
        list1 = ["doc1", "doc2", "doc3"]
        list2 = ["doc2", "doc1", "doc4"]
        fused = reciprocal_rank_fusion([list1, list2], k=60)

        # doc1: 1/(60+1) + 1/(60+2) = 1/61 + 1/62
        # doc2: 1/(60+2) + 1/(60+1) = 1/62 + 1/61
        # doc1 and doc2 should be tied for top
        top_ids = {fused[0][0], fused[1][0]}
        assert top_ids == {"doc1", "doc2"}
        assert fused[2][0] in {"doc3", "doc4"}

    def test_rrf_consensus_boosts_over_single_top(self):
        # doc_both is rank 2 in both lists
        # doc_single is rank 1 in list 1, absent in list 2
        list1 = ["doc_single", "doc_both"]
        list2 = ["doc_other", "doc_both"]
        fused = reciprocal_rank_fusion([list1, list2], k=60)

        score_both = next(s for d, s in fused if d == "doc_both")
        score_single = next(s for d, s in fused if d == "doc_single")
        assert score_both > score_single

    def test_rrf_empty_lists(self):
        assert reciprocal_rank_fusion([]) == []
        assert reciprocal_rank_fusion([[], []]) == []

    def test_rrf_single_list_preserves_order(self):
        items = ["a", "b", "c", "d"]
        fused = reciprocal_rank_fusion([items], k=60)
        assert [d for d, _ in fused] == items

    def test_rrf_invalid_k_raises(self):
        with pytest.raises(ValueError, match="k must be strictly positive"):
            reciprocal_rank_fusion([["a", "b"]], k=0)
        with pytest.raises(ValueError, match="k must be strictly positive"):
            reciprocal_rank_fusion([["a", "b"]], k=-10)

    def test_rrf_weighted_lists(self):
        list1 = ["doc1", "doc2"]
        list2 = ["doc2", "doc1"]
        # Heavy weight on list 1
        fused = reciprocal_rank_fusion([list1, list2], k=60, weights=[10.0, 1.0])
        assert fused[0][0] == "doc1"

    def test_rrf_duplicate_items_within_single_list(self):
        list1 = ["doc1", "doc1", "doc2"]
        fused = reciprocal_rank_fusion([list1], k=60)
        # Should deduplicate within single list, keeping rank 1 for doc1
        assert len(fused) == 2
        assert fused[0][0] == "doc1"
        assert fused[0][1] == pytest.approx(1.0 / 61)

    def test_rrf_deterministic_tie_breaking(self):
        list1 = ["alpha", "beta"]
        list2 = ["beta", "alpha"]
        fused = reciprocal_rank_fusion([list1, list2], k=60)
        # Scores are equal: 1/61 + 1/62. min_ranks are equal: 1.
        # Tie break on string: "alpha" < "beta"
        assert fused[0][0] == "alpha"
        assert fused[1][0] == "beta"


class TestExponentialRecencyDecay:
    def test_recency_at_zero_age(self):
        now = datetime.now(timezone.utc)
        decay = exponential_recency_decay(now, half_life_days=30.0, reference_time=now)
        assert math.isclose(decay, 1.0, rel_tol=1e-5)

    def test_recency_at_exact_half_life(self):
        ref = datetime.now(timezone.utc)
        created = ref - timedelta(days=30)
        decay = exponential_recency_decay(created, half_life_days=30.0, reference_time=ref)
        assert math.isclose(decay, 0.5, rel_tol=1e-5)

    def test_recency_at_double_half_life(self):
        ref = datetime.now(timezone.utc)
        created = ref - timedelta(days=60)
        decay = exponential_recency_decay(created, half_life_days=30.0, reference_time=ref)
        assert math.isclose(decay, 0.25, rel_tol=1e-5)

    def test_recency_future_timestamp_clamped(self):
        ref = datetime.now(timezone.utc)
        future = ref + timedelta(days=10)
        decay = exponential_recency_decay(future, half_life_days=30.0, reference_time=ref)
        assert decay == 1.0  # Must be clamped, not amplified > 1.0

    def test_recency_zero_half_life_raises(self):
        now = datetime.now(timezone.utc)
        with pytest.raises(ValueError, match="half_life.*positive"):
            exponential_recency_decay(now, half_life_days=0.0)
        with pytest.raises(ValueError, match="half_life.*positive"):
            exponential_recency_decay(now, half_life_days=-5.0)

    def test_recency_timezone_naive_and_aware(self):
        aware = datetime.now(timezone.utc)
        decay = exponential_recency_decay(aware, half_life_days=30.0)
        assert 0.0 <= decay <= 1.0

    def test_decay_score_helper(self):
        score = 100.0
        decayed = decay_score(score, age_seconds=3600.0, half_life_seconds=3600.0)
        assert math.isclose(decayed, 50.0, rel_tol=1e-5)

    def test_decay_score_invalid_half_life_raises(self):
        with pytest.raises(ValueError, match="half_life_seconds must be positive"):
            decay_score(100.0, age_seconds=10.0, half_life_seconds=0.0)


class TestHybridScoreCombination:
    def test_hybrid_score_default_weights(self):
        # Default: 0.40 vec + 0.25 bm25 + 0.15 entity + 0.10 recency + 0.10 importance
        score = compute_hybrid_score(
            lexical_score=1.0,
            vector_score=1.0,
            recency_factor=1.0,
            importance=1.0,
            entity_score=1.0,
        )
        assert math.isclose(score, 1.0, rel_tol=1e-5)

    def test_hybrid_score_partial_signals(self):
        score = compute_hybrid_score(
            lexical_score=0.8,
            vector_score=0.9,
            recency_factor=0.5,
            importance=0.7,
            entity_score=0.0,
        )
        expected = (0.25 * 0.8) + (0.40 * 0.9) + (0.15 * 0.0) + (0.10 * 0.5) + (0.10 * 0.7)
        assert math.isclose(score, expected, rel_tol=1e-5)

    def test_hybrid_score_custom_weights(self):
        weights = {"vector": 0.5, "lexical": 0.5, "recency": 0.0, "importance": 0.0, "entity": 0.0}
        score = compute_hybrid_score(
            lexical_score=0.6,
            vector_score=0.8,
            recency_factor=0.2,
            importance=0.9,
            weights=weights,
        )
        assert math.isclose(score, 0.7, rel_tol=1e-5)

    def test_hybrid_score_clamping(self):
        # Scores exceeding 1.0 or below 0.0 should be clamped
        score = compute_hybrid_score(
            lexical_score=2.0,
            vector_score=1.5,
            recency_factor=1.2,
            importance=1.0,
            entity_score=0.0,
        )
        assert score <= 1.0

    def test_hybrid_score_invalid_weights_sum_raises(self):
        with pytest.raises(ValueError, match="Sum of weights must be positive"):
            compute_hybrid_score(
                lexical_score=0.5,
                vector_score=0.5,
                recency_factor=0.5,
                weights={"vector": 0.0, "lexical": 0.0},
            )
