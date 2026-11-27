"""Evidence-based Emotional Intelligence & Response Adaptation for Sunday.

Detects conversational emotional cues using linguistic signals, historical context,
and explicit user feedback — without claiming consciousness or treating temporary
emotions as permanent personality traits.

Emotional adaptation never overrides factual accuracy, user instructions, or safety.
"""

from __future__ import annotations

from datetime import datetime, timezone
import re
from typing import Any, Dict, List, Optional
from pydantic import BaseModel, Field


class ResponseStrategy(BaseModel):
    """Communication adaptation strategy derived from emotional signals."""

    tone: str = Field(default="calm", description="calm | warm | focused | encouraging | neutral")
    verbosity: str = Field(default="balanced", description="concise | balanced | structured")
    approach: str = Field(default="direct", description="direct | step_by_step | clarifying | collaborative")
    guidance_notes: List[str] = Field(default_factory=list)


class EmotionalAssessment(BaseModel):
    """Bounded, uncertainty-aware representation of inferred conversational signals."""

    signals: Dict[str, float] = Field(default_factory=dict)
    confidence: float = Field(default=0.0, ge=0.0, le=1.0)
    is_ambiguous: bool = Field(default=True)
    dominant_signal: Optional[str] = Field(default=None)
    evidence: List[str] = Field(default_factory=list)
    response_strategy: ResponseStrategy = Field(default_factory=ResponseStrategy)
    assessed_at: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))
    enabled: bool = Field(default=True)


# Weighted phrase cues: (pattern, weight, evidence_label)
_SIGNAL_PATTERNS: Dict[str, List[tuple[re.Pattern[str], float, str]]] = {
    "frustration": [
        (re.compile(r"\b(still not working|again\?|nothing works|broken again|keeps failing|sick of|fed up|annoying|frustrat\w*|useless|garbage|terrible)\b", re.I), 0.45, "Explicit frustration or repeated failure language"),
        (re.compile(r"\b(why won't|why doesn't|tried everything|already tried|i didn't even|not how i wanted)\b", re.I), 0.32, "Repeated unsuccessful attempt or correction cue"),
        (re.compile(r"(!{2,}|\bwtf\b|\bugh\b)", re.I), 0.25, "Emphatic punctuation or interjection"),
    ],
    "excitement": [
        (re.compile(r"\b(awesome|amazing|finally works|it works|nailed it|love this|excited|brilliant|great job|fantastic|hell yeah|woohoo)\b", re.I), 0.45, "Positive achievement or enthusiasm cue"),
        (re.compile(r"\b(can't wait|let's go|this is huge)\b", re.I), 0.30, "Forward-looking excitement"),
    ],
    "stress": [
        (re.compile(r"\b(overwhelmed|too much|burned out|stressed|panic|deadline|running out of time|falling behind)\b", re.I), 0.45, "Stress or overload indicator"),
        (re.compile(r"\b(everything is breaking|can't keep up|drowning in)\b", re.I), 0.35, "High-pressure situation cue"),
    ],
    "uncertainty": [
        (re.compile(r"\b(not sure|unsure|maybe|i think|might be|don't know if|confused about|which one|should i)\b", re.I), 0.32, "Hedging or decision uncertainty"),
        (re.compile(r"\b(no idea|lost|unclear|hard to tell)\b", re.I), 0.28, "Explicit uncertainty"),
    ],
    "confusion": [
        (re.compile(r"\b(makes no sense|don't understand|what does that mean|how does this even|wait what|confused)\b", re.I), 0.42, "Comprehension or clarity gap"),
    ],
    "disappointment": [
        (re.compile(r"\b(disappoint\w*|expected better|unfortunately|let down|sadly|missed the mark)\b", re.I), 0.40, "Unmet expectation cue"),
    ],
    "satisfaction": [
        (re.compile(r"\b(worked great|looks good|clean|perfect|exactly what i needed|thank you|thanks, that fixed)\b", re.I), 0.38, "Resolution or satisfaction cue"),
    ],
    "curiosity": [
        (re.compile(r"\b(curious|wondering|how does|why does|what happens if|tell me more|explore|deep dive)\b", re.I), 0.36, "Exploratory or learning intent"),
    ],
    "urgency": [
        (re.compile(r"\b(asap|right now|urgent|immediately|quickly|prod is down|blocking|critical)\b", re.I), 0.45, "Time-critical urgency cue"),
    ],
    "motivation": [
        (re.compile(r"\b(let's build|ready to|determined|focused on|want to ship|let's tackle|keep going)\b", re.I), 0.38, "Action-oriented motivation cue"),
    ],
}

_TECHNICAL_DEPTH_PATTERN = re.compile(
    r"\b(architecture|deep dive|internals|protocol|sql|pgvector|async|schema|benchmark|trace|stack|exact|detailed|why)\b",
    re.I,
)


class EmotionalIntelligenceEngine:
    """Practical, evidence-based conversational signal analyzer and strategy selector."""

    DECAY_HOURS = 4.0

    def analyze(
        self,
        message: str,
        *,
        history: Optional[List[Dict[str, Any]]] = None,
        prior_state: Optional[Dict[str, Any]] = None,
        voice_mode: bool = False,
        enabled: bool = True,
    ) -> EmotionalAssessment:
        """Analyze current message and recent context for emotional/conversational cues."""
        if not enabled:
            return EmotionalAssessment(
                signals={},
                confidence=0.0,
                is_ambiguous=True,
                evidence=["Emotional inference disabled by user preference."],
                response_strategy=ResponseStrategy(
                    tone="calm",
                    verbosity="concise" if voice_mode else "balanced",
                    approach="direct",
                ),
                enabled=False,
            )

        text = (message or "").strip()
        if not text:
            return EmotionalAssessment(is_ambiguous=True, enabled=True)

        signals: Dict[str, float] = {}
        evidence: List[str] = []

        for signal_name, patterns in _SIGNAL_PATTERNS.items():
            score = 0.0
            for pat, weight, label in patterns:
                if pat.search(text):
                    score += weight
                    if label not in evidence:
                        evidence.append(label)
            if score > 0:
                signals[signal_name] = round(min(0.95, score), 2)

        # Incorporate bounded historical context (repeated failures across recent user turns)
        if history:
            recent_user_turns = [
                str(t.get("content", ""))
                for t in history[-6:]
                if str(t.get("role", "")).lower() == "user"
            ]
            failure_mentions = sum(
                1
                for t in recent_user_turns
                if re.search(r"\b(fail|error|broken|still|not working|wrong|issue)\b", t, re.I)
            )
            if failure_mentions >= 2 and re.search(r"\b(still|again|fail|error|not working|wrong)\b", text, re.I):
                signals["frustration"] = round(min(0.95, signals.get("frustration", 0.0) + 0.30), 2)
                if "Repeated references to unresolved issue across turns" not in evidence:
                    evidence.append("Repeated references to unresolved issue across turns")

        # Decay prior emotional state: never treat old emotions (> DECAY_HOURS) as current
        if prior_state and isinstance(prior_state, dict):
            recorded_raw = prior_state.get("assessed_at")
            if isinstance(recorded_raw, str):
                try:
                    recorded_dt = datetime.fromisoformat(recorded_raw.replace("Z", "+00:00"))
                    if recorded_dt.tzinfo is None:
                        recorded_dt = recorded_dt.replace(tzinfo=timezone.utc)
                    age_hours = (datetime.now(timezone.utc) - recorded_dt).total_seconds() / 3600.0
                    if 0 <= age_hours < self.DECAY_HOURS and not signals:
                        decay = max(0.0, 1.0 - (age_hours / self.DECAY_HOURS)) * 0.4
                        for k, v in (prior_state.get("signals") or {}).items():
                            if isinstance(v, (int, float)) and v * decay >= 0.2:
                                signals[k] = round(float(v) * decay, 2)
                        if signals:
                            evidence.append("Decayed recent-session context (within 4h window)")
                except ValueError:
                    pass

        # Ensure negative technical words alone don't over-trigger frustration
        if (
            "frustration" in signals
            and signals["frustration"] < 0.35
            and not any(w in text.lower() for w in ("again", "still", "frustrat", "annoy", "broken", "useless", "not how"))
        ):
            signals["frustration"] = round(signals["frustration"] * 0.6, 2)

        # Prune negligible signals
        signals = {k: v for k, v in signals.items() if v >= 0.2}

        dominant: Optional[str] = None
        top_score = 0.0
        if signals:
            dominant, top_score = max(signals.items(), key=lambda kv: kv[1])

        confidence = round(min(0.92, top_score * 0.95 + (0.05 * min(len(evidence), 3))), 2) if signals else 0.15
        is_ambiguous = not signals or top_score < 0.35

        wants_technical_depth = bool(_TECHNICAL_DEPTH_PATTERN.search(text))
        strategy = self._select_strategy(
            signals=signals,
            dominant=dominant,
            is_ambiguous=is_ambiguous,
            wants_technical_depth=wants_technical_depth,
            voice_mode=voice_mode,
        )

        return EmotionalAssessment(
            signals=signals,
            confidence=confidence,
            is_ambiguous=is_ambiguous,
            dominant_signal=dominant,
            evidence=evidence,
            response_strategy=strategy,
            enabled=True,
        )

    def _select_strategy(
        self,
        *,
        signals: Dict[str, float],
        dominant: Optional[str],
        is_ambiguous: bool,
        wants_technical_depth: bool,
        voice_mode: bool,
    ) -> ResponseStrategy:
        notes: List[str] = []
        tone = "calm"
        verbosity = "concise" if voice_mode else "balanced"
        approach = "direct"

        if not is_ambiguous and dominant:
            if dominant in {"frustration", "disappointment"}:
                tone = "calm"
                verbosity = "concise"
                approach = "step_by_step"
                notes.append(
                    "Acknowledge difficulty briefly without over-apologizing; avoid repeating failed suggestions; focus on concrete root-cause resolution."
                )
            elif dominant == "stress" or signals.get("stress", 0.0) >= 0.45:
                tone = "calm"
                verbosity = "concise"
                approach = "step_by_step"
                notes.append("Reduce unnecessary detail and break next actions into small, manageable steps.")
            elif dominant == "urgency":
                tone = "focused"
                verbosity = "concise"
                approach = "direct"
                notes.append("Prioritize immediate actionable fix first, explanations second.")
            elif dominant in {"excitement", "motivation", "satisfaction"}:
                tone = "warm"
                approach = "collaborative"
                notes.append("Match positive momentum naturally, recognize progress, and suggest the next productive step.")
            elif dominant in {"uncertainty", "confusion"}:
                tone = "calm"
                approach = "clarifying"
                notes.append("Separate confirmed facts from assumptions and lay out clear options.")
            elif dominant == "curiosity":
                tone = "encouraging"
                verbosity = "concise" if voice_mode else "structured"
                approach = "collaborative"
                notes.append("Provide clear technical insight and invite deeper exploration.")

        if wants_technical_depth:
            if not voice_mode:
                verbosity = "structured"
            notes.append("User requested technical depth; do not oversimplify technical details.")

        if voice_mode:
            verbosity = "concise"
            notes.append("Voice conversation active: keep sentences natural, spoken-friendly, and concise.")

        return ResponseStrategy(
            tone=tone,
            verbosity=verbosity,
            approach=approach,
            guidance_notes=notes,
        )

    @staticmethod
    def format_prompt_guidance(assessment: EmotionalAssessment) -> str:
        """Render bounded guidance for the model prompt without exposing raw internal scoring."""
        if not assessment.enabled:
            return ""
        lines: List[str] = []
        if not assessment.is_ambiguous and assessment.dominant_signal:
            lines.append(
                f"Inferred conversational signal (uncertain estimate, confidence={assessment.confidence:.2f}): {assessment.dominant_signal}."
            )
        strat = assessment.response_strategy
        lines.append(
            f"Communication strategy: tone={strat.tone}, verbosity={strat.verbosity}, approach={strat.approach}."
        )
        for note in strat.guidance_notes:
            lines.append(f"- {note}")
        lines.append("Never override factual accuracy, user instructions, or safety policies.")
        return "\n".join(lines)
