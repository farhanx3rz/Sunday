"""Sunday Phase 1 E2E Test Suite and Harness.

This package contains the end-to-end testing infrastructure and test suites for
Sunday Phase 1 (Cognitive Core + Memory Subsystem), conforming to
Sunday_Hybrid_Architecture_Blueprint_v2.2.md (Milestone 02D) and the
four-tier opaque-box testing methodology:
  - Tier 1: Feature Coverage (Category-Partition equivalence classes, >=5 tests per feature)
  - Tier 2: Boundary & Corner Cases (Boundary Value Analysis, limits, invalid inputs, error handling)
  - Tier 3: Cross-Feature Combinations (Pairwise Combinatorial interaction suites)
  - Tier 4: Real-World Application Scenarios (Realistic multi-step end-to-end workflows)
  - Tier 5: Adversarial Hardening (White-box adversarial edge cases)

The harness operates deterministically via DeterministicCognitiveProvider,
ConfigurableExecutionPolicy, and a dual-mode database engine (PostgreSQL+pgvector
if available, local hermetic SQLite fallback).
"""
