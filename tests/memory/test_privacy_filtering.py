"""Tests for memory privacy filtering, credential detection, sanitization, and lattice rules."""

from __future__ import annotations

import pytest

from sunday.intelligence.task_classifier import PrivacyLevel, PRIVACY_RANKING
from sunday.memory.privacy import (
    PrivacyBoundaryError,
    classify_memory_sensitivity,
    detect_sensitive_content,
    filter_memories_for_model,
    get_allowed_sensitivities,
    is_memory_accessible,
    normalize_privacy_level,
    sanitize_memory_text,
    strictest_privacy_level,
    validate_sensitivity_transition,
)


def test_privacy_level_lattice_ordering():
    """Verify strict lattice order: PUBLIC < INTERNAL < SENSITIVE < PRIVATE."""
    assert PRIVACY_RANKING[PrivacyLevel.PUBLIC] == 0
    assert PRIVACY_RANKING[PrivacyLevel.INTERNAL] == 1
    assert PRIVACY_RANKING[PrivacyLevel.SENSITIVE] == 2
    assert PRIVACY_RANKING[PrivacyLevel.PRIVATE] == 3

    assert PRIVACY_RANKING[PrivacyLevel.PUBLIC] < PRIVACY_RANKING[PrivacyLevel.INTERNAL]
    assert PRIVACY_RANKING[PrivacyLevel.INTERNAL] < PRIVACY_RANKING[PrivacyLevel.SENSITIVE]
    assert PRIVACY_RANKING[PrivacyLevel.SENSITIVE] < PRIVACY_RANKING[PrivacyLevel.PRIVATE]


def test_get_allowed_sensitivities_for_offline_local_modes():
    """Local retrieval is strictly bounded by task privacy classification."""
    # PUBLIC task
    assert get_allowed_sensitivities(PrivacyLevel.PUBLIC, is_online_model=False) == {"public"}

    # INTERNAL task
    assert get_allowed_sensitivities(PrivacyLevel.INTERNAL, is_online_model=False) == {
        "public", "internal"
    }

    # SENSITIVE task
    assert get_allowed_sensitivities(PrivacyLevel.SENSITIVE, is_online_model=False) == {
        "public", "internal", "sensitive"
    }

    # PRIVATE task
    assert get_allowed_sensitivities(PrivacyLevel.PRIVATE, is_online_model=False) == {
        "public", "internal", "sensitive", "private"
    }


def test_get_allowed_sensitivities_for_online_models():
    """Online models must NEVER receive SENSITIVE or PRIVATE memories under any task classification."""
    # Even if task is classified as PRIVATE or SENSITIVE
    for task_priv in [PrivacyLevel.PUBLIC, PrivacyLevel.INTERNAL, PrivacyLevel.SENSITIVE, PrivacyLevel.PRIVATE]:
        allowed = get_allowed_sensitivities(task_priv, is_online_model=True)
        assert "sensitive" not in allowed
        assert "private" not in allowed

    # Public task for online model only receives public memories
    assert get_allowed_sensitivities(PrivacyLevel.PUBLIC, is_online_model=True) == {"public"}
    # Internal/sensitive/private task for online model only receives public and internal memories
    assert get_allowed_sensitivities(PrivacyLevel.PRIVATE, is_online_model=True) == {"public", "internal"}


def test_filter_memories_for_model():
    """filter_memories_for_model strips unsafe memories before online model prompt assembly."""
    memories = [
        {"content": "Python documentation", "sensitivity": "public"},
        {"content": "Project roadmap", "sensitivity": "internal"},
        {"content": "Customer contact list", "sensitivity": "sensitive"},
        {"content": "Encryption master key", "sensitivity": "private"},
    ]

    filtered = filter_memories_for_model(
        memories, task_privacy=PrivacyLevel.PRIVATE, is_online_model=True
    )
    sensitivities = [m["sensitivity"] for m in filtered]

    assert sensitivities == ["public", "internal"]
    assert len(filtered) == 2


def test_credential_detection():
    """Regex detectors catch API keys, bearer tokens, passwords, and private keys."""
    assert detect_sensitive_content("My OpenAI key is sk-abcdef123456789012345678") is True
    assert detect_sensitive_content("Found user key: sk-ant-api03-abcdefghijklmnopqrstuvwxyz123456") is True
    assert detect_sensitive_content("AWS account access key: AKIAIOSFODNN7EXAMPLE") is True
    assert detect_sensitive_content("api key: super_secret_api_key_value_123") is True
    assert detect_sensitive_content("access token = access_token_secret_value_123") is True
    assert detect_sensitive_content("secret key: secret_key_value_123456") is True
    assert detect_sensitive_content("GitHub token: ghp_123456789012345678901234567890123456") is True
    assert detect_sensitive_content("Authorization: Bearer my_jwt_token_secret_1234567890") is True
    assert detect_sensitive_content("password = SuperSecretPass123") is True
    assert detect_sensitive_content("-----BEGIN RSA PRIVATE KEY-----") is True

    # Snake-case, kebab-case, and spaced credential variations
    assert detect_sensitive_content("api_key = secret1234") is True
    assert detect_sensitive_content("api-key = secret1234") is True
    assert detect_sensitive_content("secret_key = secret1234") is True
    assert detect_sensitive_content("secret-key = secret1234") is True
    assert detect_sensitive_content("access_token = secret1234") is True
    assert detect_sensitive_content("access-token = secret1234") is True
    assert detect_sensitive_content("client_secret = secret1234") is True
    assert detect_sensitive_content("client-secret = secret1234") is True

    # Benign content
    assert detect_sensitive_content("This is an ordinary sentence about Sunday architecture.") is False


def test_filter_memories_for_model_enum_coercion():
    """filter_memories_for_model handles PrivacyLevel enum instances without false drops."""
    class DummyMemory:
        def __init__(self, content: str, sensitivity: Any) -> None:
            self.content = content
            self.sensitivity = sensitivity

    memories = [
        DummyMemory("Public docs", PrivacyLevel.PUBLIC),
        DummyMemory("Internal roadmap", PrivacyLevel.INTERNAL),
        DummyMemory("Sensitive data", PrivacyLevel.SENSITIVE),
        DummyMemory("Private secret", PrivacyLevel.PRIVATE),
        {"content": "Dict public", "sensitivity": PrivacyLevel.PUBLIC},
        {"content": "Dict sensitive", "sensitivity": PrivacyLevel.SENSITIVE},
    ]

    filtered = filter_memories_for_model(
        memories, task_privacy=PrivacyLevel.INTERNAL, is_online_model=True
    )
    assert len(filtered) == 3
    assert filtered[0].content == "Public docs"
    assert filtered[1].content == "Internal roadmap"
    assert filtered[2]["content"] == "Dict public"


def test_classify_memory_sensitivity_escalation():
    """If sensitive content is detected, sensitivity escalates to at least SENSITIVE."""
    # Benign request
    assert classify_memory_sensitivity("Normal meeting minutes") == PrivacyLevel.INTERNAL

    # Detected secret escalates even if caller requested public
    escalated = classify_memory_sensitivity(
        "Service credentials: sk-abcdef123456789012345678", requested_sensitivity="public"
    )
    assert escalated == PrivacyLevel.SENSITIVE

    # Explicit private request with detected secret stays private (strictest)
    assert classify_memory_sensitivity(
        "sk-abcdef123456789012345678", requested_sensitivity="private"
    ) == PrivacyLevel.PRIVATE


def test_sanitize_memory_text():
    """Secrets are replaced with ***REDACTED*** placeholder."""
    raw = (
        "Deploy server using sk-1234567890abcdef1234567890 and password: MyPassword123. "
        "Also anthropic key sk-ant-api03-abcdefghijklmnopqrstuvwxyz123456 and "
        "aws key AKIAIOSFODNN7EXAMPLE with api key: custom_key_123456 and "
        "api_key = my_snake_key_12345 and api-key = my_kebab_key_12345 and "
        "secret_key = my_secret_key_12345 and access_token = my_access_token_12345 and "
        "client_secret = my_client_secret_12345"
    )
    sanitized = sanitize_memory_text(raw)

    assert "sk-1234567890abcdef1234567890" not in sanitized
    assert "sk-ant-api03-abcdefghijklmnopqrstuvwxyz123456" not in sanitized
    assert "AKIAIOSFODNN7EXAMPLE" not in sanitized
    assert "custom_key_123456" not in sanitized
    assert "MyPassword123" not in sanitized
    assert "my_snake_key_12345" not in sanitized
    assert "my_kebab_key_12345" not in sanitized
    assert "my_secret_key_12345" not in sanitized
    assert "my_access_token_12345" not in sanitized
    assert "my_client_secret_12345" not in sanitized
    assert "***REDACTED***" in sanitized


def test_snake_kebab_spaced_credential_variants_detection_and_redaction():
    """Exhaustively verify snake_case, kebab-case, and spaced credential variations.

    Ensures detection, classification escalation to SENSITIVE, and redaction with ***REDACTED***.
    """
    variants = [
        ("api_key = secret1234", "secret1234"),
        ("api_key: 'secret1234'", "secret1234"),
        ("api-key = secret1234", "secret1234"),
        ("api-key: \"secret1234\"", "secret1234"),
        ("api key = secret1234", "secret1234"),
        ("api key: secret1234", "secret1234"),
        ("secret_key = secret1234", "secret1234"),
        ("secret_key: 'secret1234'", "secret1234"),
        ("secret-key = secret1234", "secret1234"),
        ("secret key: secret1234", "secret1234"),
        ("access_token = secret1234", "secret1234"),
        ("access-token = secret1234", "secret1234"),
        ("access token = secret1234", "secret1234"),
        ("client_secret = secret1234", "secret1234"),
        ("client-secret = secret1234", "secret1234"),
        ("client secret = secret1234", "secret1234"),
        ("password = secret1234", "secret1234"),
        ("passwd = secret1234", "secret1234"),
        ("pwd = secret1234", "secret1234"),
    ]

    for payload, secret_val in variants:
        assert detect_sensitive_content(payload) is True, f"Failed detection on {payload}"
        assert classify_memory_sensitivity(payload) == PrivacyLevel.SENSITIVE, f"Failed classification on {payload}"
        sanitized = sanitize_memory_text(payload)
        assert "***REDACTED***" in sanitized, f"Expected ***REDACTED*** in {sanitized}"
        assert secret_val not in sanitized, f"Secret leaked in {sanitized}"


def test_walrus_assignment_and_triple_quotes_credentials():
    """Verify walrus operator := and triple quotes \"\"\"/''' are detected and cleanly redacted."""
    walrus_and_triple_cases = [
        # Walrus assignments
        ("api_key := 'secret1234'", "secret1234"),
        ('api_key := "secret1234"', "secret1234"),
        ("api_key := secret1234", "secret1234"),
        ("api_key:= secret1234", "secret1234"),
        ("api_key:='secret1234'", "secret1234"),
        ('api_key:="secret1234"', "secret1234"),
        ("secret_key := 'secret1234'", "secret1234"),
        ("access_token := 'secret1234'", "secret1234"),
        ("client_secret := 'secret1234'", "secret1234"),
        ("password := 'secret1234'", "secret1234"),
        ("pass_word := 'secret1234'", "secret1234"),
        ("pwd := 'secret1234'", "secret1234"),
        # Triple quote assignments
        ('api_key = """secret1234"""', "secret1234"),
        ("api_key = '''secret1234'''", "secret1234"),
        ('api_key="""secret1234"""', "secret1234"),
        ("api_key='''secret1234'''", "secret1234"),
        ('api_key : """secret1234"""', "secret1234"),
        ('api_key := """secret1234"""', "secret1234"),
        ("api_key := '''secret1234'''", "secret1234"),
        ('password = """secret1234"""', "secret1234"),
        ("pass_word = '''secret1234'''", "secret1234"),
        ('secret_key = """secret1234"""', "secret1234"),
        ('access_token := """secret1234"""', "secret1234"),
        ('client_secret := """secret1234"""', "secret1234"),
    ]

    for payload, secret_val in walrus_and_triple_cases:
        assert detect_sensitive_content(payload) is True, f"Failed detection on {payload}"
        assert classify_memory_sensitivity(payload) == PrivacyLevel.SENSITIVE, f"Failed classification on {payload}"
        sanitized = sanitize_memory_text(payload)
        assert "***REDACTED***" in sanitized, f"Expected ***REDACTED*** in {sanitized}"
        assert secret_val not in sanitized, f"Secret leaked in {sanitized}"

    # Embedded in surrounding text
    surrounded_walrus = "Configure service with api_key := 'secret1234' on boot."
    sanitized_walrus = sanitize_memory_text(surrounded_walrus)
    assert sanitized_walrus == "Configure service with ***REDACTED*** on boot."

    surrounded_triple = 'Set credentials api_key = """secret1234""" before connecting.'
    sanitized_triple = sanitize_memory_text(surrounded_triple)
    assert sanitized_triple == "Set credentials ***REDACTED*** before connecting."


def test_password_delimiter_variations_detection_and_redaction():
    """Verify delimiter variations for password keywords (pass_word, pass-word, pass word, pass_wd)."""
    delimiter_cases = [
        ("pass_word = secret1234", "secret1234"),
        ("pass-word = secret1234", "secret1234"),
        ("pass word = secret1234", "secret1234"),
        ("pass__word = secret1234", "secret1234"),
        ("pass_wd = secret1234", "secret1234"),
        ("pass-wd = secret1234", "secret1234"),
        ("pass wd = secret1234", "secret1234"),
        ("password = secret1234", "secret1234"),
        ("passwd = secret1234", "secret1234"),
        ("pwd = secret1234", "secret1234"),
        ("pass_word: 'secret1234'", "secret1234"),
        ("pass-word: \"secret1234\"", "secret1234"),
        ("pass_word := 'secret1234'", "secret1234"),
        ("pass-word := 'secret1234'", "secret1234"),
    ]

    for payload, secret_val in delimiter_cases:
        assert detect_sensitive_content(payload) is True, f"Failed detection on {payload}"
        assert classify_memory_sensitivity(payload) == PrivacyLevel.SENSITIVE, f"Failed classification on {payload}"
        sanitized = sanitize_memory_text(payload)
        assert "***REDACTED***" in sanitized, f"Expected ***REDACTED*** in {sanitized}"
        assert secret_val not in sanitized, f"Secret leaked in {sanitized}"


def test_benign_sentences_no_false_positives():
    """Verify benign natural language sentences and short tokens do not trigger false positive detections."""
    benign_sentences = [
        "How do I use my api key in Sunday?",
        "Enter your password to continue",
        "pwd command prints current directory",
        "keyboard shortcuts for desktop app",
        "word count is 42",
        "pass word boundaries to regex engine",
        "Check client secret documentation online",
        "Temporary token expired yesterday morning",
        "Run passwd command on Linux terminal",
        "access token header should be Bearer",
        "api_key = '12345'",  # Under 6 chars length threshold
        "password: 1234",     # Under 6 chars length threshold
        "pwd = 12",           # Under 6 chars length threshold
    ]

    for sentence in benign_sentences:
        assert detect_sensitive_content(sentence) is False, f"False positive detected on: {sentence}"
        assert classify_memory_sensitivity(sentence) == PrivacyLevel.INTERNAL, f"Wrong classification on: {sentence}"
        assert sanitize_memory_text(sentence) == sentence, f"Unexpected redaction on benign sentence: {sentence}"



def test_strictest_privacy_level():
    """Combines privacy levels and returns the highest/strictest."""
    assert strictest_privacy_level("public", "internal") == PrivacyLevel.INTERNAL
    assert strictest_privacy_level("public", "sensitive", "internal") == PrivacyLevel.SENSITIVE
    assert strictest_privacy_level("public", "private", "sensitive") == PrivacyLevel.PRIVATE


def test_validate_sensitivity_transition():
    """Non-downgrade lattice: cannot downgrade sensitivity from sensitive/private to public."""
    # Valid upgrades or lateral moves
    validate_sensitivity_transition("public", "internal")
    validate_sensitivity_transition("internal", "sensitive")
    validate_sensitivity_transition("sensitive", "private")
    validate_sensitivity_transition("internal", "internal")

    # Invalid downgrades raise PrivacyBoundaryError
    with pytest.raises(PrivacyBoundaryError):
        validate_sensitivity_transition("sensitive", "public")

    with pytest.raises(PrivacyBoundaryError):
        validate_sensitivity_transition("private", "internal")
