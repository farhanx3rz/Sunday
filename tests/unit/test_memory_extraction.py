"""Unit tests for memory entity extraction: regex heuristics and ModelGateway Pydantic extraction.

Verifies pattern recognition, stopword filtering, Pydantic validation,
ModelGateway integration, and graceful error fallback.
"""

from unittest.mock import AsyncMock
import json
import pytest

from sunday.intelligence.model_gateway import ModelGateway
from sunday.intelligence.types import GenerationResult
from sunday.memory.extraction import (
    EntityCategory,
    EntityItem,
    ExtractedEntities,
    ExtractedEntity,
    extract_entities_model,
    extract_entities_regex,
)


class TestRegexEntityExtraction:
    def test_extract_capitalized_proper_nouns(self):
        text = "PostgreSQL and Docker are used in San Francisco by Alice Smith."
        entities = extract_entities_regex(text)
        assert "PostgreSQL" in entities
        assert "Docker" in entities
        assert "San Francisco" in entities
        assert "Alice Smith" in entities

    def test_extract_technical_identifiers(self):
        text = "Check model_gateway.py and run test-pc-worker-boundary with MAX_RETRIES=5."
        entities = extract_entities_regex(text)
        assert any("model_gateway" in e for e in entities)
        assert any("test-pc-worker-boundary" in e for e in entities)
        assert any("MAX_RETRIES" in e for e in entities)

    def test_extract_quoted_phrases(self):
        text = 'Search for "production incident" and \'high priority task\'.'
        entities = extract_entities_regex(text)
        assert "production incident" in entities
        assert "high priority task" in entities

    def test_extract_emails_and_urls(self):
        text = "Contact support@sunday.ai or visit https://github.com/sunday/core for details."
        entities = extract_entities_regex(text)
        assert "support@sunday.ai" in entities
        assert "https://github.com/sunday/core" in entities

    def test_extract_uuids(self):
        text = "Failed task ID was 392b173a-66f1-42af-ac0c-ee50ca64b0cd."
        entities = extract_entities_regex(text)
        assert "392b173a-66f1-42af-ac0c-ee50ca64b0cd" in entities

    def test_stopwords_excluded_from_entities(self):
        text = "What is the best way to do this? Please show me."
        entities = extract_entities_regex(text)
        # Sentence starters like 'What', 'Please' must not be extracted as entities
        assert "What" not in entities
        assert "Please" not in entities
        assert "the" not in entities
        assert "this" not in entities

    def test_empty_and_noise_text(self):
        assert extract_entities_regex("") == []
        assert extract_entities_regex("   ... !!! ???   ") == []

    def test_deduplication_preserves_order(self):
        text = "PostgreSQL is great. We love PostgreSQL."
        entities = extract_entities_regex(text)
        assert entities.count("PostgreSQL") == 1

    def test_redos_resistance_and_performance(self):
        import time
        # Pathological alternating case (16k and 32k chars)
        t0 = time.perf_counter()
        res1 = extract_entities_regex("aA" * 8000)
        dur1 = (time.perf_counter() - t0) * 1000
        assert dur1 < 50.0, f"ReDoS on alternating case 16k chars: {dur1:.2f}ms"

        t0 = time.perf_counter()
        res2 = extract_entities_regex("aA" * 16000)
        dur2 = (time.perf_counter() - t0) * 1000
        assert dur2 < 50.0, f"ReDoS on alternating case 32k chars: {dur2:.2f}ms"

        # Pathological dotted and hyphenated strings (16k and 32k chars)
        t0 = time.perf_counter()
        res3 = extract_entities_regex("a." * 8000 + "x")
        dur3 = (time.perf_counter() - t0) * 1000
        assert dur3 < 50.0, f"ReDoS on dotted 16k chars: {dur3:.2f}ms"

        t0 = time.perf_counter()
        res4 = extract_entities_regex("a." * 16000 + "x")
        dur4 = (time.perf_counter() - t0) * 1000
        assert dur4 < 50.0, f"ReDoS on dotted 32k chars: {dur4:.2f}ms"

    def test_acronym_suffixed_camel_case(self):
        text = "Please call parseJSON, getUUID, and toXML in ModelGateway."
        entities = extract_entities_regex(text)
        assert "parseJSON" in entities
        assert "getUUID" in entities
        assert "toXML" in entities
        assert "ModelGateway" in entities

    def test_sentence_starter_stripping_and_fusion_prevention(self):
        # Multi-word proper nouns must strip sentence starters rather than fusing them
        text1 = "How Docker works"
        assert extract_entities_regex(text1) == ["Docker"]

        text2 = "Please Alice help us"
        assert extract_entities_regex(text2) == ["Alice"]

        text3 = "Why Python is awesome"
        assert extract_entities_regex(text3) == ["Python"]

        text4 = "Check Redis status"
        assert extract_entities_regex(text4) == ["Redis"]

        # Legitimate multi-word proper nouns preserved when prefixed with sentence starters
        text5 = "Please visit San Francisco next week"
        assert "San Francisco" in extract_entities_regex(text5)

    def test_error_code_and_ticket_isolation_no_slicing(self):
        # Lowercase UUIDs must not be sliced into partial error codes
        uuid_text = "Check 392b173a-66f1-42af-ac0c-ee50ca64b0cd please."
        uuid_entities = extract_entities_regex(uuid_text)
        assert uuid_entities == ["392b173a-66f1-42af-ac0c-ee50ca64b0cd"]
        assert "392b173a-66f1" not in uuid_entities
        assert "42af-ac0c" not in uuid_entities

        # Kebab-case identifiers must not be sliced into sub-tokens
        kebab_text = "Check test-pc-worker-boundary please."
        kebab_entities = extract_entities_regex(kebab_text)
        assert kebab_entities == ["test-pc-worker-boundary"]
        assert "worker-boundary" not in kebab_entities

        # Valid ticket IDs and error codes must still be extracted
        ticket_text = "Resolved JIRA-1234 and Error #404 and ERR-500."
        ticket_entities = extract_entities_regex(ticket_text)
        assert "JIRA-1234" in ticket_entities
        assert "Error #404" in ticket_entities
        assert "ERR-500" in ticket_entities


class TestModelGatewayStructuredExtraction:
    @pytest.mark.asyncio
    async def test_successful_model_extraction(self):
        mock_payload = {
            "entities": [
                {"name": "PostgreSQL", "category": "technology", "description": "Relational database"},
                {"name": "Alice", "category": "person", "description": "Lead engineer"}
            ],
            "keywords": ["database", "storage", "migration"],
            "facts": ["Alice deployed PostgreSQL 16 migration"]
        }
        mock_gateway = AsyncMock(spec=ModelGateway)
        mock_gateway.generate.return_value = GenerationResult(
            text=json.dumps(mock_payload),
            model="ollama:llama3",
            provider="ollama"
        )

        result = await extract_entities_model("Alice deployed PostgreSQL 16 migration", gateway=mock_gateway)
        assert isinstance(result, ExtractedEntities)
        assert len(result.entities) == 2
        assert result.entities[0].name == "PostgreSQL"
        assert result.entities[0].category == "technology"
        assert "database" in result.keywords
        assert len(result.facts) == 1

    @pytest.mark.asyncio
    async def test_model_extraction_with_markdown_codeblock(self):
        mock_payload = {
            "entities": [{"name": "Alembic", "category": "tool", "description": "Migration tool"}],
            "keywords": ["alembic"],
            "facts": []
        }
        wrapped_text = f"```json\n{json.dumps(mock_payload)}\n```"
        mock_gateway = AsyncMock(spec=ModelGateway)
        mock_gateway.generate.return_value = GenerationResult(
            text=wrapped_text,
            model="test-model",
            provider="ollama"
        )

        result = await extract_entities_model("Using Alembic migrations", gateway=mock_gateway)
        assert len(result.entities) == 1
        assert result.entities[0].name == "Alembic"

    @pytest.mark.asyncio
    async def test_model_gateway_exception_falls_back_to_regex(self):
        mock_gateway = AsyncMock(spec=ModelGateway)
        mock_gateway.generate.side_effect = TimeoutError("Ollama service timed out")

        # Must not raise; must gracefully fallback to regex extraction
        result = await extract_entities_model("Check PostgreSQL configuration", gateway=mock_gateway)
        assert isinstance(result, ExtractedEntities)
        assert any(e.name == "PostgreSQL" for e in result.entities)

    @pytest.mark.asyncio
    async def test_invalid_json_falls_back_to_regex(self):
        mock_gateway = AsyncMock(spec=ModelGateway)
        mock_gateway.generate.return_value = GenerationResult(
            text="Sorry, I am unable to parse this request into JSON.",
            model="test-model",
            provider="ollama"
        )

        result = await extract_entities_model("Check PostgreSQL configuration", gateway=mock_gateway)
        assert isinstance(result, ExtractedEntities)
        assert any(e.name == "PostgreSQL" for e in result.entities)

    @pytest.mark.asyncio
    async def test_none_gateway_falls_back_to_regex(self):
        result = await extract_entities_model("Check PostgreSQL configuration", gateway=None)
        assert isinstance(result, ExtractedEntities)
        assert any(e.name == "PostgreSQL" for e in result.entities)

    @pytest.mark.asyncio
    async def test_model_gateway_schema_missing_expected_keys_falls_back_to_regex(self):
        # Model returns JSON error payload like {"error": "...", "status": 503}
        mock_gateway = AsyncMock(spec=ModelGateway)
        mock_gateway.generate.return_value = GenerationResult(
            text=json.dumps({"error": "Too many requests", "status": 503}),
            model="test-model",
            provider="ollama"
        )

        result = await extract_entities_model("Configure PostgreSQL and Redis store", gateway=mock_gateway)
        assert isinstance(result, ExtractedEntities)
        entity_names = [e.name for e in result.entities]
        assert "PostgreSQL" in entity_names
        assert "Redis" in entity_names

    @pytest.mark.asyncio
    async def test_model_gateway_schema_lacking_entities_and_keywords_falls_back(self):
        # Model returns JSON without entities or keywords keys
        mock_gateway = AsyncMock(spec=ModelGateway)
        mock_gateway.generate.return_value = GenerationResult(
            text=json.dumps({"status": "unexpected_payload", "info": "no recognized keys"}),
            model="test-model",
            provider="ollama"
        )

        result = await extract_entities_model("Configure PostgreSQL and Redis store", gateway=mock_gateway)
        assert isinstance(result, ExtractedEntities)
        entity_names = [e.name for e in result.entities]
        assert "PostgreSQL" in entity_names
        assert "Redis" in entity_names

    def test_entity_model_schemas(self):
        entity = EntityItem(name="Redis", category=EntityCategory.TECHNOLOGY, salience=0.9)
        assert entity.name == "Redis"
        assert entity.category == "technology"
        assert entity.salience == 0.9

        # Test alias
        alias_entity = ExtractedEntity(name="FastAPI")
        assert alias_entity.name == "FastAPI"

        container = ExtractedEntities(
            entities=[entity],
            keywords=["cache", "in-memory"],
            facts=["Redis stores working sessions"],
            source_length=42
        )
        assert len(container.entities) == 1
        assert container.source_length == 42
