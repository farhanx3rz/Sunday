"""Entity and technical phrase extraction helpers for memory subsystem.

Dual-mode architecture:
1. Fast regex extraction: zero external NLP dependencies (zero spaCy/NLTK), sub-millisecond
   execution for synchronous query boosting and lexical candidate generation.
2. Structured ModelGateway extraction: typed Pydantic v2 schemas for asynchronous memory
   ingestion, with graceful, non-crashing fallback to regex extraction under any failure.
"""

from enum import Enum
import json
import logging
import re
from typing import Any, Dict, List, Optional, Set
from pydantic import BaseModel, Field

logger = logging.getLogger(__name__)

# Stopwords and sentence-initial common words filtered from entity extraction
FILTER_WORDS: Set[str] = frozenset({
    "a", "about", "above", "after", "again", "against", "all", "am", "an", "and",
    "any", "are", "aren't", "as", "at", "be", "because", "been", "before", "being",
    "below", "between", "both", "but", "by", "can", "can't", "cannot", "check",
    "could", "couldn't", "did", "didn't", "do", "does", "doesn't", "doing", "don't",
    "down", "during", "each", "few", "find", "for", "from", "further", "get", "give",
    "had", "hadn't", "has", "hasn't", "have", "haven't", "having", "he", "he'd",
    "he'll", "he's", "her", "here", "here's", "hers", "herself", "him", "himself",
    "his", "how", "how's", "i", "i'd", "i'll", "i'm", "i've", "if", "in", "into",
    "is", "isn't", "it", "it's", "its", "itself", "just", "let's", "list", "me",
    "more", "most", "mustn't", "my", "myself", "no", "nor", "not", "of", "off",
    "on", "once", "only", "or", "other", "ought", "our", "ours", "ourselves", "out",
    "over", "own", "please", "same", "search", "see", "shan't", "she", "she'd",
    "she'll", "she's", "should", "shouldn't", "show", "so", "some", "such", "tell",
    "than", "that", "that's", "the", "their", "theirs", "them", "themselves", "then",
    "there", "there's", "these", "they", "they'd", "they'll", "they're", "they've",
    "this", "those", "through", "to", "too", "under", "until", "up", "very", "was",
    "wasn't", "we", "we'd", "we'll", "we're", "we've", "were", "weren't", "what",
    "what's", "when", "when's", "where", "where's", "which", "while", "who", "who's",
    "whom", "why", "why's", "will", "with", "won't", "would", "wouldn't", "yes",
    "you", "you'd", "you'll", "you're", "you've", "your", "yours", "yourself", "yourselves",
    # Common sentence-initial action verbs so capitalized bullet starters are not misclassified as proper nouns
    "acts", "applies", "avoid", "avoids", "built", "combines", "communicates", "connects",
    "contains", "coordinates", "created", "defines", "designed", "dislikes", "enforces",
    "evaluates", "executes", "expects", "handles", "includes", "integrates", "intended",
    "maintains", "operates", "owns", "persists", "prefers", "prevents", "provides",
    "publishes", "reduces", "represents", "requires", "returns", "routes", "selects",
    "stores", "supports", "takes", "uses", "values", "wants", "classifies",
})

# Pre-compiled high-precision regex patterns
RE_QUOTED = re.compile(r'["\'\u201c\u201d]([^\'"\u201c\u201d]{2,100})["\'\u201c\u201d]')
RE_EMAIL = re.compile(r"\b[A-Za-z0-9._%+-]{1,64}@[A-Za-z0-9.-]{1,255}\.[A-Za-z]{2,}\b")
RE_URL = re.compile(r"https?://[^\s<>\"']+")
RE_UUID = re.compile(r"\b[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}\b")
RE_FILE = re.compile(r"\b[a-zA-Z0-9_\-\\/]{1,120}\.(?:py|md|json|yaml|yml|sql|toml|txt|env|sh|ps1|ts|js|log)\b")
RE_SCREAMING = re.compile(r"\b[A-Z][A-Z0-9_]{2,}\b")
RE_KEBAB_SNAKE = re.compile(r"\b[a-zA-Z0-9]+(?:[-_][a-zA-Z0-9]+)+\b")
RE_CAMEL_PASCAL = re.compile(
    r"\b[a-z]+[A-Z]+[a-zA-Z0-9]*\b|\b[A-Z][a-z0-9]+[A-Z]+[a-zA-Z0-9]*\b|\b[A-Z]{2,}[a-z0-9]+[a-zA-Z0-9]*\b"
)
RE_PROPER_NOUNS = re.compile(r"\b[A-Z][a-z]+(?:\s+[A-Z][a-z]+)*\b")
RE_ERROR_CODES = re.compile(
    r"\b(?:Error|Code|Bug|Ticket|Task)\s*#?([0-9]+)\b", re.IGNORECASE
)
RE_TICKET_ID = re.compile(r"(?<![-\w])[A-Z0-9]{3,}-[A-Z0-9]{2,}(?![-\w])")


class EntityCategory(str, Enum):
    GENERAL = "general"
    TECHNOLOGY = "technology"
    PERSON = "person"
    TOOL = "tool"
    CONCEPT = "concept"
    ORGANIZATION = "organization"
    LOCATION = "location"
    IDENTIFIER = "identifier"


class EntityItem(BaseModel):
    name: str = Field(..., description="Canonical entity name")
    category: str = Field(default="general", description="Entity category")
    description: Optional[str] = Field(default=None, description="Contextual description")
    salience: float = Field(default=1.0, ge=0.0, le=1.0, description="Salience/confidence")


# Alias for backward and cross-spec compatibility
ExtractedEntity = EntityItem


class ExtractedEntities(BaseModel):
    entities: List[EntityItem] = Field(default_factory=list, description="Extracted named entities")
    keywords: List[str] = Field(default_factory=list, description="Salient keywords for lexical search")
    facts: List[str] = Field(default_factory=list, description="Discrete factual statements")
    source_length: int = Field(default=0, description="Character length of analyzed text")


def extract_entities_regex(text: str) -> List[str]:
    """Fast regex-based entity and technical identifier extraction.

    Extracts:
    - Quoted phrases
    - Emails and URLs
    - UUIDs and error codes
    - Files with extensions
    - CamelCase, PascalCase, snake_case, kebab-case, SCREAMING_SNAKE identifiers
    - Capitalized proper nouns and multi-word names

    Filters common stopwords and preserves order of appearance with deduplication.
    Zero external NLP dependencies.
    """
    if not text or not text.strip():
        return []

    extracted: List[str] = []
    seen: Set[str] = set()

    def add_candidate(val: str) -> None:
        cleaned = val.strip().strip(".,;:?!'\"()[]{}")
        if not cleaned or len(cleaned) < 2:
            return
        if cleaned.lower() in FILTER_WORDS:
            return
        lower_key = cleaned.lower()
        if lower_key not in seen:
            seen.add(lower_key)
            extracted.append(cleaned)

    # 1. Quoted phrases
    for match in RE_QUOTED.finditer(text):
        add_candidate(match.group(1))

    # 2. URLs
    for match in RE_URL.finditer(text):
        add_candidate(match.group(0))

    # 3. Emails
    for match in RE_EMAIL.finditer(text):
        add_candidate(match.group(0))

    # 4. UUIDs
    for match in RE_UUID.finditer(text):
        add_candidate(match.group(0))

    # 5. File paths / files with known extensions
    for match in RE_FILE.finditer(text):
        add_candidate(match.group(0))

    # 6. SCREAMING_SNAKE constants (e.g. MAX_RETRIES)
    for match in RE_SCREAMING.finditer(text):
        add_candidate(match.group(0))

    # 7. Kebab-case and snake_case identifiers (e.g. test-pc-worker-boundary, model_gateway)
    for match in RE_KEBAB_SNAKE.finditer(text):
        add_candidate(match.group(0))

    # 8. CamelCase / PascalCase identifiers (e.g. PostgreSQL, ModelGateway)
    for match in RE_CAMEL_PASCAL.finditer(text):
        add_candidate(match.group(0))

    # 9. Capitalized multi-word proper nouns & single Title Case (strip leading/trailing sentence starters)
    for match in RE_PROPER_NOUNS.finditer(text):
        phrase = match.group(0)
        words = phrase.split()
        while words and words[0].lower() in FILTER_WORDS:
            words = words[1:]
        while words and words[-1].lower() in FILTER_WORDS:
            words = words[:-1]
        if not words:
            continue
        cleaned_phrase = " ".join(words)
        add_candidate(cleaned_phrase)

    # 10. Error codes and ticket references
    for match in RE_ERROR_CODES.finditer(text):
        val = match.group(0)
        add_candidate(val)

    for match in RE_TICKET_ID.finditer(text):
        val = match.group(0)
        add_candidate(val)

    return extracted


def _parse_llm_json(response_text: str) -> Dict[str, Any]:
    """Parse JSON output from LLM, handling markdown code fences and preamble."""
    cleaned = response_text.strip()
    match = re.search(r"```(?:json)?\s*([\s\S]*?)\s*```", cleaned)
    if match:
        cleaned = match.group(1).strip()

    start = cleaned.find("{")
    end = cleaned.rfind("}")
    if start != -1 and end != -1 and end > start:
        return json.loads(cleaned[start:end + 1])
    return json.loads(cleaned)


async def extract_entities_model(
    text: str,
    gateway: Optional[Any] = None,
    model: Optional[str] = None,
    provider: Optional[str] = None,
    *,
    prefer_fast: bool = False,
) -> ExtractedEntities:
    """Extract structured entities, keywords, and facts using ModelGateway.

    Gracefully falls back to pure-Python regex extraction if gateway is None,
    times out, fails, returns malformed JSON, or encounters an offline lock error.
    Never raises an exception to callers.
    """
    if not text or not text.strip():
        return ExtractedEntities(source_length=0)

    # Fallback routine
    def make_fallback() -> ExtractedEntities:
        regex_matches = extract_entities_regex(text)
        items = [
            EntityItem(name=m, category="regex", salience=1.0)
            for m in regex_matches
        ]
        return ExtractedEntities(
            entities=items,
            keywords=regex_matches,
            facts=[],
            source_length=len(text),
        )

    if gateway is None or (prefer_fast and len(text) <= 240):
        return make_fallback()

    prompt = (
        "Extract named entities, keywords, and discrete facts from the following text.\n"
        "Return ONLY a valid JSON object matching this schema:\n"
        "{\n"
        '  "entities": [{"name": "string", "category": "technology|person|tool|concept|organization|location|identifier", "description": "optional string"}],\n'
        '  "keywords": ["string"],\n'
        '  "facts": ["string"]\n'
        "}\n\n"
        f"Text:\n{text}\n"
    )

    try:
        kwargs: Dict[str, Any] = {"prompt": prompt}
        if model is not None:
            kwargs["model"] = model
        if provider is not None:
            kwargs["provider"] = provider

        result = await gateway.generate(**kwargs)
        raw_text = result.text if hasattr(result, "text") else str(result)
        parsed = _parse_llm_json(raw_text)

        if not isinstance(parsed, dict):
            logger.warning("Model output is not a JSON object; falling back to regex")
            return make_fallback()

        raw_entities = parsed.get("entities")
        # If model returned JSON without entities or keywords, or returned an error payload, fall back to regex
        if "error" in parsed or (raw_entities is None and "keywords" not in parsed):
            logger.warning("Model output missing expected schema keys; falling back to regex")
            return make_fallback()

        if not isinstance(raw_entities, list):
            raw_entities = []

        entities: List[EntityItem] = []
        for e in raw_entities:
            if isinstance(e, dict) and "name" in e:
                entities.append(EntityItem(
                    name=str(e["name"]),
                    category=str(e.get("category", "general")),
                    description=e.get("description"),
                    salience=float(e.get("salience", 1.0)),
                ))
            elif isinstance(e, str):
                entities.append(EntityItem(name=e, category="general"))

        keywords = [str(k) for k in parsed.get("keywords", []) if isinstance(k, (str, int, float))]
        facts = [str(f) for f in parsed.get("facts", []) if isinstance(f, (str, int, float))]

        return ExtractedEntities(
            entities=entities,
            keywords=keywords,
            facts=facts,
            source_length=len(text),
        )
    except Exception as exc:
        logger.warning("Model entity extraction failed; falling back to regex: %s", exc)
        return make_fallback()


# ---------------------------------------------------------------------------
# Conversational Memory & Feedback Extraction
# ---------------------------------------------------------------------------

class ConversationalMemoryCandidate(BaseModel):
    """Structured memory candidate extracted from a conversation turn."""

    memory_type: str = Field(
        default="semantic",
        description="episodic | semantic | preference | procedural | working",
    )
    content: str = Field(..., min_length=3, max_length=1000)
    confidence: float = Field(default=0.75, ge=0.0, le=1.0)
    importance: float = Field(default=0.6, ge=0.0, le=1.0)
    project_tag: Optional[str] = Field(default=None)
    is_temporary: bool = Field(default=False)
    is_explicit: bool = Field(default=True)
    is_correction: bool = Field(default=False)
    resolves_topic: Optional[str] = Field(default=None)
    profile_bucket: Optional[str] = Field(default=None)
    evidence: str = Field(default="")


class ConversationalExtractionResult(BaseModel):
    """Result of evaluating a conversation turn for durable or working memories."""

    meaningful: bool = Field(default=False)
    candidates: List[ConversationalMemoryCandidate] = Field(default_factory=list)
    used_model: bool = Field(default=False)


_TEMPORARY_PATTERNS = [
    re.compile(r"\b(right now|at the moment|today i'm|currently feeling|in \d+ minutes|having a headache|tired today|busy right now|stepping away)\b", re.I),
]
_PROCEDURAL_PREF_PATTERNS = [
    re.compile(r"\b(?:i prefer|always|make sure you|please always|from now on|next time|going forward|in the future)\s+(?:that\s+you\s+)?(.{6,180})", re.I),
    re.compile(r"\b(test everything before|run tests before|verify before|step by step|show me the diff)\b", re.I),
    re.compile(r"\binstead\s+of\s+[^,.\n]{2,80},?\s+(?:use|do|run|show|give|keep|open|reply|answer|format)\s+[^.\n]{2,120}", re.I),
]
_STYLE_PREF_PATTERNS = [
    re.compile(r"\b(?:i\s+(?:usually\s+)?prefer|i\s+like|i\s+don't\s+like|i\s+dislike|please\s+be|keep\s+answers?)\s+(.{4,180})", re.I),
]
_CORRECTION_PATTERNS = [
    re.compile(r"\b(that's not how i wanted|no,?\s+i\s+meant|actually,?\s+i\s+prefer|don't do it like that|stop repeating|wrong approach)\b", re.I),
    re.compile(r"^\s*(?:please\s+)?(?:don'?t|do\s+not|never|stop|avoid)\s+(?!forget\b)(?!delete\s+anything\b)(?!do\s+it\b)([a-z][^.?!\n]{4,180})", re.I),
    re.compile(r"\b(?:no\s+need\s+to|you\s+don'?t\s+need\s+to|i\s+don'?t\s+want\s+you\s+to|please\s+don'?t\s+ever)\s+([a-z][^.?!\n]{4,180})", re.I),
]

_DEICTIC_CORRECTION_REF_RE = re.compile(r"\b(?:for\s+that|like\s+that|for\s+this|doing\s+that|for\s+those|instead\s+of\s+that)\b", re.I)
_BARE_REJECTION_RE = re.compile(r"^\s*(?:no|nope|nah|stop|don'?t|cancel|never\s*mind|wait|hold\s+on)[.!?\s]*$", re.I)


def extract_behavioral_correction_text(
    message: str,
    history: Optional[List[Dict[str, Any]]] = None,
) -> Optional[str]:
    """Extract a general behavioral correction/preference (zero app-specific rules) with optional deictic context."""
    from sunday.memory.privacy import detect_sensitive_content, sanitize_memory_text

    raw = (message or "").strip()
    if not raw or len(raw) < 8 or len(raw) > 360 or raw.endswith("?"):
        return None
    if _BARE_REJECTION_RE.match(raw):
        return None
    if re.search(r"\b(?:don'?t|do\s+not|never)\s+forget\b", raw, re.I):
        return None
    if detect_sensitive_content(raw):
        return None

    matched = any(p.search(raw) for p in _CORRECTION_PATTERNS) or bool(
        re.search(
            r"\b(?:instead\s+of\s+[^,.\n]{2,80},?\s+(?:use|do|run|show|give|keep|open|reply|answer|format)\b|"
            r"(?:next\s+time|from\s+now\s+on|going\s+forward|in\s+the\s+future)\b)",
            raw,
            re.I,
        )
    )
    if not matched:
        return None

    clean = sanitize_memory_text(raw).strip().rstrip(".")
    if not clean:
        return None

    if _DEICTIC_CORRECTION_REF_RE.search(clean) and history:
        for turn in reversed(list(history)[-6:]):
            role = str((turn.get("role") if isinstance(turn, dict) else getattr(turn, "role", "")) or "").lower()
            content = str((turn.get("content") if isinstance(turn, dict) else getattr(turn, "content", "")) or "").strip()
            if role == "user" and content and content.strip() != raw:
                ctx_snip = re.sub(r"\s+", " ", sanitize_memory_text(content))[:140]
                if ctx_snip:
                    clean = f"{clean} (context: {ctx_snip})"
                break

    return clean[:320]
_PROJECT_PATTERNS = [
    re.compile(r"\b(?:building|working on|developing|creating)\s+([A-Z][A-Za-z0-9_-]{1,40})\s+(?:using|with)\s+(.{3,160})", re.I),
    re.compile(r"\b(?:building|working on|developing)\s+(.{4,160})", re.I),
]
_RESOLUTION_PATTERNS = [
    re.compile(r"\b(?:finally\s+fixed|fixed\s+the|resolved\s+the|solved\s+the|completed\s+the)\s+(.{4,140})", re.I),
]
_PERSONAL_FACT_PATTERNS = [
    re.compile(r"\b(?:my name is|i'm called|call me)\s+([A-Z][a-zA-Z'-]{1,40})\b", re.I),
    re.compile(r"\b(?:i live in|i'm based in|i am from)\s+([A-Za-z\s,]{2,60})", re.I),
    re.compile(r"\b(?:my goal is|i want to|i'm aiming to|i plan to)\s+(.{5,160})", re.I),
]


def _detect_project_tag(text: str) -> Optional[str]:
    if re.search(r"\b(?:created\s+sunday|sunday\s*[—\-:]|project\s+sunday|building\s+sunday|working\s+on\s+sunday)\b", text, re.I):
        return "Sunday"
    m = re.search(r"\b(?:project|app|system)\s+([A-Z][A-Za-z0-9_-]{1,30})\b", text)
    if m:
        return m.group(1)
    if re.search(r"\b(pc worker|worker reconnect|cognitive brain|memory integration|device worker)\b", text, re.I):
        return "Sunday"
    return None


def _classify_section_heading(heading: str) -> Optional[Dict[str, Any]]:
    """Map structured section titles (personal profiles & system architecture docs) to memory metadata."""
    low = (heading or "").lower().strip()
    if not low:
        return None
    if any(k in low for k in ("working preference", "workflow", "working style", "security and autonomy")):
        return {
            "memory_type": "procedural",
            "profile_bucket": "preferred_workflows",
            "project_tag": "Sunday" if "security and autonomy" in low else None,
            "importance": 0.86,
        }
    if any(k in low for k in ("design preference", "ui preference", "visual preference", "communication preference", "aesthetic")):
        return {"memory_type": "preference", "profile_bucket": "communication_preferences", "project_tag": None, "importance": 0.84}
    if any(
        k in low
        for k in (
            "memory architecture",
            "model intelligence",
            "tool and execution",
            "pc device worker",
            "data and persistence",
            "tech stack",
            "tools",
            "expertise",
            "skills",
        )
    ):
        is_sunday_arch = any(
            k in low
            for k in ("architecture", "model intelligence", "execution", "device worker", "persistence")
        )
        return {
            "memory_type": "semantic",
            "profile_bucket": "technical_expertise",
            "project_tag": "Sunday" if is_sunday_arch else None,
            "importance": 0.85,
        }
    if any(
        k in low
        for k in (
            "core architecture",
            "system overview",
            "client architecture",
            "architecture relationships",
            "architecture evolution",
            "future architecture",
            "architecture knowledge",
            "main project",
            "project",
        )
    ) or ("personal ai" in low and "sunday" in low):
        ptag = "Sunday" if ("sunday" in low or "architecture" in low or "overview" in low) else _detect_project_tag(heading)
        return {"memory_type": "semantic", "profile_bucket": "active_projects", "project_tag": ptag, "importance": 0.88}
    if any(k in low for k in ("technical interest", "interest", "hobby", "hobbies")):
        return {"memory_type": "semantic", "profile_bucket": "explicit_interests", "project_tag": None, "importance": 0.80}
    if any(k in low for k in ("core identity", "identity", "creator", "owner", "about me")) or low in {"personal", "personal info", "personal details"}:
        return {"memory_type": "semantic", "profile_bucket": "explicit_facts", "project_tag": None, "importance": 0.90}
    if any(k in low for k in ("goal", "roadmap", "objective")):
        return {"memory_type": "working", "profile_bucket": "long_term_goals", "project_tag": None, "importance": 0.85}
    if any(k in low for k in ("academic", "education", "study", "semester")):
        return {"memory_type": "semantic", "profile_bucket": "frequent_topics", "project_tag": None, "importance": 0.78}
    return None


def _extract_structured_section_candidates(text: str) -> List[ConversationalMemoryCandidate]:
    """Parse structured headings, bold component blocks, and bullet lists into distinct memory candidates."""
    from sunday.memory.privacy import detect_sensitive_content, sanitize_memory_text

    lines = [ln.strip() for ln in (text or "").splitlines() if ln.strip()]
    if len(lines) < 3:
        return []

    bullet_count = sum(1 for ln in lines if re.match(r"^(?:[-*\u2022]|\d+[\.\)])\s+", ln))
    section_count = sum(
        1
        for ln in lines
        if _classify_section_heading(ln.lstrip("#0123456789.) ").strip()) is not None
    )
    bold_subhead_count = sum(
        1 for ln in lines if re.fullmatch(r"\*\*[^*]{2,64}\*\*", ln.strip())
    )
    if bullet_count < 2 and section_count < 2 and bold_subhead_count < 2:
        return []

    candidates: List[ConversationalMemoryCandidate] = []
    cur_meta: Dict[str, Any] = {
        "memory_type": "semantic",
        "profile_bucket": "explicit_facts",
        "project_tag": None,
        "importance": 0.80,
    }
    cur_subject = ""
    group_by_component = bold_subhead_count >= 2
    comp_name: Optional[str] = None
    comp_parts: List[str] = []
    comp_meta: Dict[str, Any] = dict(cur_meta)

    def _emit_candidate(
        content_raw: str,
        meta_src: Dict[str, Any],
        *,
        explicit_subject: Optional[str] = None,
    ) -> None:
        clean_txt = sanitize_memory_text(content_raw.strip())
        if len(clean_txt) < 8 or detect_sensitive_content(clean_txt):
            return
        bucket = meta_src["profile_bucket"]
        mtype = meta_src["memory_type"]
        ptag = meta_src.get("project_tag")
        low_b = clean_txt.lower()
        if bucket == "explicit_interests" and any(
            k in low_b for k in ("python", "react", "typescript", "fastapi", "apis", "backend engineering", "model orchestration", "tool calling")
        ):
            bucket = "technical_expertise"
        elif bucket == "active_projects" and not ptag:
            ptag = _detect_project_tag(clean_txt)

        if explicit_subject:
            formatted = f"{explicit_subject}: {clean_txt}"
        elif cur_subject and cur_subject.split("—")[0].strip().lower() not in low_b:
            subj_prefix = cur_subject.split("—")[0].strip()
            formatted = f"{subj_prefix}: {clean_txt}" if len(subj_prefix) <= 24 else clean_txt
        else:
            formatted = clean_txt

        is_goal = bool(re.search(r"\b(should become|my goal|goal is|aims to)\b", low_b))
        if is_goal and bucket == "explicit_facts":
            bucket = "long_term_goals"

        candidates.append(
            ConversationalMemoryCandidate(
                memory_type=mtype,
                content=formatted[:500],
                confidence=0.90,
                importance=float(meta_src.get("importance", 0.82)),
                project_tag=ptag,
                is_temporary=False,
                is_explicit=True,
                profile_bucket=bucket,
                evidence="Structured section statement",
            )
        )

    def _flush_component() -> None:
        nonlocal comp_name, comp_parts
        if comp_name and comp_parts:
            combined = " ".join(p.rstrip(".") + "." for p in comp_parts[:5])
            _emit_candidate(combined, comp_meta, explicit_subject=comp_name)
        comp_name = None
        comp_parts = []

    for raw_ln in lines:
        ln = raw_ln.strip().strip('"').strip()
        if not ln or detect_sensitive_content(ln):
            continue
        if ln.lower().startswith("**knowledge type:**"):
            continue

        sec_match = re.match(r"^(?:#{1,4}\s*(?:\d+[\.\)]\s*)?|\d+[\.\)]\s*)(.+)$", ln)
        if sec_match:
            _flush_component()
            heading_txt = sec_match.group(1).strip()
            mapped = _classify_section_heading(heading_txt)
            if mapped is not None:
                cur_meta = dict(mapped)
                cur_subject = ""
                if group_by_component and "system overview" in heading_txt.lower():
                    comp_name = "System Overview"
                    comp_parts = []
                    comp_meta = dict(cur_meta)
                continue

        bold_sub = re.fullmatch(r"\*\*([^*]{2,64})\*\*", ln)
        if bold_sub:
            _flush_component()
            comp_name = bold_sub.group(1).strip()
            comp_parts = []
            comp_meta = dict(cur_meta)
            continue

        bullet_match = re.match(r"^(?:[-*\u2022])\s+(.+)$", ln)
        if not bullet_match:
            mapped_plain = _classify_section_heading(ln)
            if mapped_plain is not None and len(ln) <= 70:
                _flush_component()
                cur_meta = dict(mapped_plain)
                cur_subject = ""
                continue
            if len(ln) <= 64 and ("—" in ln or " - " in ln):
                _flush_component()
                cur_subject = ln
                subj_proj = _detect_project_tag(ln)
                if cur_meta.get("profile_bucket") == "active_projects" and subj_proj:
                    cur_meta["project_tag"] = subj_proj
                continue
            if group_by_component:
                if comp_name is not None:
                    comp_parts.append(ln)
                elif len(ln) >= 16 and not ln.endswith(":"):
                    _emit_candidate(ln, cur_meta)
            continue

        bullet_body = bullet_match.group(1).strip()
        if len(bullet_body) < 8:
            continue

        # In component-grouped docs (e.g. architecture specs), keep individual bullets if not inside a **Component**
        # (e.g. Section 10 relationships, Section 11 Version 2.x, Section 12 Future components)
        if group_by_component and comp_name is not None:
            comp_parts.append(bullet_body)
        else:
            _emit_candidate(bullet_body, cur_meta)

    _flush_component()
    return candidates[:80]


_QUESTION_CUES_RE = re.compile(
    r"\b(?:remember|note that|keep in mind|don't forget|save this|store this|"
    r"i prefer|i like|i dislike|my name is|i live in|i'm based in)\b",
    re.IGNORECASE,
)


def _is_pure_question(text: str) -> bool:
    """Return True for pure information-seeking questions that should not be stored as memories."""
    s = (text or "").strip()
    if not s or not s.rstrip().endswith("?"):
        return False
    if _QUESTION_CUES_RE.search(s):
        return False
    sentences = [seg for seg in re.split(r"[.!?\n]+", s) if seg.strip()]
    return len(sentences) <= 1


def extract_conversational_memories_rules(
    user_message: str,
    assistant_message: str = "",
) -> ConversationalExtractionResult:
    """Deterministic, zero-dependency extractor for conversational facts, preferences, and goals."""
    from sunday.memory.privacy import detect_sensitive_content, sanitize_memory_text

    text = (user_message or "").strip()
    if len(text) < 6 or _is_pure_question(text):
        return ConversationalExtractionResult(meaningful=False, candidates=[], used_model=False)
    if detect_sensitive_content(text):
        # Strip multi-line PEM private key blocks and lines carrying sensitive tokens/credentials
        text_no_pem = re.sub(
            r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----[\s\S]*?-----END [A-Z0-9 ]*PRIVATE KEY-----",
            "",
            text,
            flags=re.MULTILINE,
        )
        safe_lines = [ln for ln in text_no_pem.splitlines() if not detect_sensitive_content(ln)]
        text = "\n".join(safe_lines).strip()
        if len(text) < 6 or detect_sensitive_content(text):
            return ConversationalExtractionResult(meaningful=False, candidates=[], used_model=False)

    # Multi-section / multi-bullet structured inputs get dedicated per-section extraction
    structured_cands = _extract_structured_section_candidates(text)
    if structured_cands:
        seen_s: Set[str] = set()
        uniq_s: List[ConversationalMemoryCandidate] = []
        for c in structured_cands:
            k = c.content.lower().strip()
            if k not in seen_s:
                seen_s.add(k)
                uniq_s.append(c)
        return ConversationalExtractionResult(
            meaningful=True,
            candidates=uniq_s[:80],
            used_model=False,
        )

    candidates: List[ConversationalMemoryCandidate] = []
    project_tag = _detect_project_tag(text)

    # 1. Temporary context (must NOT become permanent personality/semantic fact)
    for pat in _TEMPORARY_PATTERNS:
        if pat.search(text):
            clean = sanitize_memory_text(text[:240])
            candidates.append(
                ConversationalMemoryCandidate(
                    memory_type="working",
                    content=f"Temporary context: {clean}",
                    confidence=0.80,
                    importance=0.45,
                    project_tag=project_tag,
                    is_temporary=True,
                    is_explicit=True,
                    profile_bucket="temporary_context",
                    evidence="Explicit short-lived situational statement",
                )
            )
            break

    # 2. Corrections / feedback
    is_correction = any(p.search(text) for p in _CORRECTION_PATTERNS)
    if is_correction:
        clean = sanitize_memory_text(text[:260])
        is_style_pref = any(p.search(text) for p in _STYLE_PREF_PATTERNS) and not re.search(
            r"\b(test|verify|diff|command|check|run|open|use)\b", text, re.I
        )
        candidates.append(
            ConversationalMemoryCandidate(
                memory_type="preference",
                content=f"{'User communication preference' if is_style_pref else 'User preference (correction)'}: {clean}",
                confidence=0.92,
                importance=0.88,
                project_tag=project_tag,
                is_temporary=False,
                is_explicit=True,
                is_correction=True,
                profile_bucket="communication_preferences" if is_style_pref else "preferred_workflows",
                evidence="Explicit user correction",
            )
        )

    # 3. Procedural preferences (how the user wants Sunday to work)
    for pat in _PROCEDURAL_PREF_PATTERNS:
        m = pat.search(text)
        if m:
            snippet = sanitize_memory_text(m.group(0).strip()[:240])
            candidates.append(
                ConversationalMemoryCandidate(
                    memory_type="preference",
                    content=f"User preference: {snippet}",
                    confidence=0.90,
                    importance=0.85,
                    project_tag=project_tag,
                    is_explicit=True,
                    is_correction=is_correction,
                    profile_bucket="preferred_workflows",
                    evidence="Explicit procedural/workflow statement",
                )
            )
            break

    # 4. Communication style preferences
    if not any(c.memory_type in {"preference", "procedural"} for c in candidates):
        for pat in _STYLE_PREF_PATTERNS:
            m = pat.search(text)
            if m:
                snippet = sanitize_memory_text(text[:240])
                candidates.append(
                    ConversationalMemoryCandidate(
                        memory_type="preference",
                        content=f"User communication preference: {snippet}",
                        confidence=0.88,
                        importance=0.80,
                        project_tag=project_tag,
                        is_explicit=True,
                        is_correction=is_correction,
                        profile_bucket="communication_preferences",
                        evidence="Explicit preference statement",
                    )
                )
                break

    # 5. Project context
    for pat in _PROJECT_PATTERNS:
        m = pat.search(text)
        if m:
            snippet = sanitize_memory_text(text[:260])
            candidates.append(
                ConversationalMemoryCandidate(
                    memory_type="semantic",
                    content=f"Project context: {snippet}",
                    confidence=0.86,
                    importance=0.80,
                    project_tag=(
                        (project_tag or (m.group(1).strip() if m.lastindex and m.lastindex >= 1 else None)) or None
                    )[:120]
                    if (project_tag or (m.lastindex and m.lastindex >= 1 and m.group(1).strip()))
                    else None,
                    is_explicit=True,
                    profile_bucket="active_projects",
                    evidence="Explicit project description",
                )
            )
            break

    # 6. Project event / issue resolution
    for pat in _RESOLUTION_PATTERNS:
        m = pat.search(text)
        if m:
            resolved_desc = sanitize_memory_text(m.group(1).strip()[:160])
            candidates.append(
                ConversationalMemoryCandidate(
                    memory_type="episodic",
                    content=f"Milestone/Resolution: {sanitize_memory_text(text[:240])}",
                    confidence=0.88,
                    importance=0.82,
                    project_tag=project_tag,
                    is_explicit=True,
                    resolves_topic=resolved_desc,
                    evidence="Explicit completion or bug resolution report",
                )
            )
            break

    # 7. Personal facts & goals
    for pat in _PERSONAL_FACT_PATTERNS:
        m = pat.search(text)
        if m:
            snippet = sanitize_memory_text(text[:240])
            is_goal = bool(re.search(r"\b(goal|want to|aiming|plan to)\b", text, re.I))
            candidates.append(
                ConversationalMemoryCandidate(
                    memory_type="working" if is_goal else "semantic",
                    content=f"{'User goal' if is_goal else 'User fact'}: {snippet}",
                    confidence=0.88,
                    importance=0.80 if is_goal else 0.78,
                    project_tag=project_tag,
                    is_temporary=False,
                    is_explicit=True,
                    profile_bucket="long_term_goals" if is_goal else "explicit_facts",
                    evidence="Explicit personal statement",
                )
            )
            break

    # Deduplicate candidates within same turn
    seen_contents: Set[str] = set()
    unique: List[ConversationalMemoryCandidate] = []
    for c in candidates:
        key = c.content.lower().strip()
        if key not in seen_contents:
            seen_contents.add(key)
            unique.append(c)

    return ConversationalExtractionResult(
        meaningful=len(unique) > 0,
        candidates=unique[:4],
        used_model=False,
    )


async def extract_conversational_memories(
    user_message: str,
    assistant_message: str = "",
    *,
    gateway: Optional[Any] = None,
    prefer_local: bool = True,
    prefer_fast: bool = False,
) -> ConversationalExtractionResult:
    """Extract structured conversational memories using local ModelGateway when available, with rule fallback."""
    from sunday.memory.privacy import detect_sensitive_content, sanitize_memory_text

    rule_result = extract_conversational_memories_rules(user_message, assistant_message)
    text = (user_message or "").strip()
    if detect_sensitive_content(text):
        text_no_pem = re.sub(
            r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----[\s\S]*?-----END [A-Z0-9 ]*PRIVATE KEY-----",
            "",
            text,
            flags=re.MULTILINE,
        )
        text = "\n".join(ln for ln in text_no_pem.splitlines() if not detect_sensitive_content(ln)).strip()
    if len(text) < 8 or detect_sensitive_content(text):
        return rule_result

    if gateway is None or not hasattr(gateway, "generate"):
        return rule_result

    # Deterministic fast path: when prefer_fast is active or deterministic rules already captured explicit facts/preferences on short turns
    if prefer_fast or (rule_result.meaningful and len(text) <= 200):
        return rule_result

    # Skip LLM call for trivial greetings/acknowledgements or pure information-seeking questions
    if len(text.split()) <= 3 and not rule_result.meaningful:
        return rule_result

    if not rule_result.meaningful and _is_pure_question(text):
        return rule_result

    prompt = (
        "Analyze the user message for durable memories worth remembering across conversations.\n"
        "Categories:\n"
        "- preference: communication style, likes/dislikes\n"
        "- procedural: how the user wants tasks/workflows done\n"
        "- semantic: stable personal or project facts\n"
        "- episodic: significant events, milestones, bug fixes\n"
        "- working: temporary situational state or active short-term goal\n\n"
        "Rules:\n"
        "- Never store passwords, tokens, or secrets.\n"
        "- Never store questions, lookups, or inquiries (e.g. 'The user is asking/inquiring about...') as memories.\n"
        "- Never store temporary emotions as permanent traits (mark is_temporary=true, memory_type='working').\n"
        "- If nothing meaningful is present, return {\"meaningful\": false, \"candidates\": []}.\n"
        "Return ONLY JSON:\n"
        "{\"meaningful\": true/false, \"candidates\": [{\"memory_type\": \"...\", \"content\": \"...\", "
        "\"confidence\": 0.0-1.0, \"importance\": 0.0-1.0, \"project_tag\": null|\"...\", "
        "\"is_temporary\": false, \"is_correction\": false, \"resolves_topic\": null|\"...\"}]}\n\n"
        f"User message: {text[:3200]}\n"
    )
    try:
        kwargs: Dict[str, Any] = {"prompt": prompt, "temperature": 0.1}
        if prefer_local:
            local_provider = "ollama"
            if hasattr(gateway, "catalog"):
                from sunday.intelligence.model_catalog import ModelCapability

                enabled_local = [
                    m for m in gateway.catalog.list_local()
                    if getattr(m, "enabled", True)
                    and getattr(m, "id", "") != "ollama:default"
                    and ModelCapability.TEXT_GENERATION in (getattr(m, "capabilities", None) or [])
                    and not (getattr(m, "metadata", None) or {}).get("gui_grounding")
                ]
                ollama_qwen = [m for m in enabled_local if m.provider == "ollama" and m.name.lower().startswith("qwen")]
                if ollama_qwen:
                    local_provider = "ollama"
                    kwargs["model"] = ollama_qwen[0].name
                elif enabled_local:
                    local_provider = enabled_local[0].provider
                    kwargs["model"] = enabled_local[0].name
            kwargs["provider"] = local_provider
            if local_provider == "ollama":
                kwargs["think"] = False
        if len(rule_result.candidates) >= 6:
            return rule_result
        res = await gateway.generate(**kwargs)
        raw = res.text if hasattr(res, "text") else str(res)
        parsed = _parse_llm_json(raw)
        if not isinstance(parsed, dict) or not isinstance(parsed.get("candidates"), list):
            return rule_result

        model_candidates: List[ConversationalMemoryCandidate] = []
        for item in parsed["candidates"][:16]:
            if not isinstance(item, dict) or not item.get("content"):
                continue
            content = sanitize_memory_text(str(item["content"]).strip())
            if len(content) < 4 or detect_sensitive_content(content):
                continue
            if re.match(
                r"^(?:the\s+)?user\s+(?:is\s+)?(?:asking|inquiring|wondering|wanting\s+to\s+know|asked|inquired)\b",
                content,
                re.IGNORECASE,
            ):
                continue
            mtype = str(item.get("memory_type", "semantic")).lower()
            if mtype not in {"episodic", "semantic", "preference", "procedural", "working"}:
                mtype = "semantic"
            model_candidates.append(
                ConversationalMemoryCandidate(
                    memory_type=mtype,
                    content=content[:800],
                    confidence=min(1.0, max(0.1, float(item.get("confidence", 0.75)))),
                    importance=min(1.0, max(0.1, float(item.get("importance", 0.6)))),
                    project_tag=str(item["project_tag"])[:120] if item.get("project_tag") else _detect_project_tag(content),
                    is_temporary=bool(item.get("is_temporary", mtype == "working")),
                    is_explicit=True,
                    is_correction=bool(item.get("is_correction", False)),
                    resolves_topic=str(item["resolves_topic"])[:120] if item.get("resolves_topic") else None,
                    evidence="Extracted via local ModelGateway",
                )
            )
        if not model_candidates and rule_result.meaningful:
            return rule_result
        # Merge any high-confidence rule candidates missed by model
        existing_lower = {c.content.lower() for c in model_candidates}
        for rc in rule_result.candidates:
            if rc.content.lower() not in existing_lower:
                model_candidates.append(rc)
        return ConversationalExtractionResult(
            meaningful=len(model_candidates) > 0,
            candidates=model_candidates[:48],
            used_model=True,
        )
    except Exception:
        return rule_result
