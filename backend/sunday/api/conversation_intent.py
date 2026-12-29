"""Deterministic & LLM-fallback intent classification and routing predicates for Sunday Chat."""
from __future__ import annotations

import asyncio
import difflib
import logging
import os
import re
import time
from typing import Any, Dict, List, Optional

from sunday.api import runtime

logger = logging.getLogger("sunday.api.conversation_intent")


_GREETING_SET = frozenset({
    "hi",
    "hey",
    "hello",
    "sup",
    "yo",
    "hola",
    "thanks",
    "thank you",
    "ok",
    "okay",
    "cool",
    "good morning",
    "good evening",
    "good afternoon",
    "how are you",
    "what's up",
    "whats up",
})

_CONCEPTUAL_PREFIXES = (
    "how does ",
    "how do ",
    "how did ",
    "how is ",
    "how are ",
    "how was ",
    "how can ",
    "how would ",
    "how to ",
    "why does ",
    "why do ",
    "why is ",
    "why are ",
    "why did ",
    "why would ",
    "what is ",
    "what are ",
    "what does ",
    "what do ",
    "what happens ",
    "what's the difference",
    "whats the difference",
    "what makes ",
    "what type of ",
    "what kind of ",
    "who is ",
    "who was ",
    "when did ",
    "when was ",
    "where does ",
    "which is ",
    "explain ",
    "define ",
    "describe ",
    "compare ",
    "contrast ",
    "tell me about ",
    "tell me a ",
    "teach me ",
    "walk me through ",
    "can you explain",
    "could you explain",
    "help me understand",
    "does a ",
    "is a ",
    "can a ",
)

_EXPLICIT_COMMAND_TOKENS = (
    "run pytest", "run test", "run tests", "run command", "execute command",
    "run diagnostics", "worker diagnostics", "system clock",
    "list files", "list all files", "list directory", "list the directory",
    "check my desktop", "check desktop", "check the desktop",
    "root of this directory", "root directory",
    "create a file", "create file", "write file", "write to file",
    "delete file", "remove file", "read file", "read the file",
    "search files", "find files", "parse document", "hash file",
    "debug yourself", "test yourself",
    "open the browser", "open browser", "launch browser",
    "open brave", "launch brave", "start brave",
    "open chrome", "launch chrome", "open edge", "launch edge",
    "open firefox", "launch firefox",
    "open cmd", "open powershell", "open task manager", "open paint",
    "open vscode", "open vs code",
    "open url", "open website", "open webpage",
    "browse to", "navigate to http", "go to http", "visit http", "open http",
    "search the web", "search online", "search wikipedia", "open wikipedia",
    "fill out the form", "fill in the form", "submit the form",
    "list windows", "list open windows", "show open windows", "open windows",
    "list processes", "running processes", "list running processes",
    "focus window", "open notepad", "launch notepad",
    "open calculator", "launch calculator", "open explorer", "inspect window",
    "click the button",
    "take a screenshot", "take screenshot", "capture screen",
    "capture screenshot", "capture the screen", "inspect my screen",
    "read text from screen", "read text on screen", "ocr screen", "ocr my screen",
    "srat", "connected devices", "remote device", "remote pc",
    "powershell silently", "in powershell", "uninstall app", "delete app", "remove app",
    "pc worker", "pc-worker", "paired device", "paired pc", "pairing code",
    "switch to local mode", "switch to online mode", "switch to auto mode",
    "local mode", "online mode", "auto mode",
    "offline lock", "full autonomy", "restricted mode",
    "list models", "use grok", "use gemini", "use deepseek", "use my gpu", "use ollama",
    "pending approval", "pending approvals", "cancel task", "pause task", "resume task",
    "create schedule", "pause schedule", "resume schedule", "delete schedule", "list schedules",
    "list channels", "list telegram channels", "list discord channels", "list slack channels", "list whatsapp channels",
    "telegram channels", "discord channels", "slack channels", "whatsapp channels",
    "send telegram", "send discord", "send slack", "send whatsapp",
    "coding workspace", "list workspaces", "voice status",
)

# Imperative clause boundary + optional polite lead-in (prevents matching nouns in conceptual questions)
_IMPERATIVE_LEAD = (
    r"(?:^|(?:,|;|\band\b|\bthen\b)\s*)"
    r"(?:(?:please|can\s+you|could\s+you|would\s+you|go\s+ahead\s+and|check)\s+)?"
)

_EXPLICIT_CMD_RE = re.compile(
    _IMPERATIVE_LEAD + r"(?:" + "|".join(re.escape(t) for t in _EXPLICIT_COMMAND_TOKENS) + r")\b"
    + r"|\b(?:in\s+powershell|powershell\s+silently)\b",
    re.IGNORECASE,
)

_POWER_ACTION_RE = re.compile(
    _IMPERATIVE_LEAD
    + r"(?:shut\s*down|shutdown|shuttdown|power\s*off|turn\s+off|restart|reboot|hibernate|sleep|lock)"
    + r"(?:\s+(?:my|the|this))?"
    + r"\s+(?:pc|computer|laptop|desktop|machine|device|screen|windows|system)\b",
    re.IGNORECASE,
)
_BARE_POWER_ACTION_RE = re.compile(
    r"^(?:please\s+)?(?:shut\s*down|shutdown|shuttdown|power\s*off|restart|reboot|hibernate|lock\s+screen)"
    r"(?:\s+(?:my|the)\s+(?:pc|computer|laptop|desktop|machine|device|system))?[.!?]*$",
    re.IGNORECASE,
)
_APP_CONTROL_RE = re.compile(
    _IMPERATIVE_LEAD
    + r"(?:open|launch|start|close|kill|quit|terminate|switch\s+to|focus|minimize|maximize)"
    + r"\s+(?:(?:a|an|another|the|my)\s+)?(?:new\s+)?"
    + r"(?:browser|brave|chrome|edge|firefox|notepad|calculator|spotify|discord|vscode|vs\s+code|"
    + r"steam|slack|telegram|whatsapp|terminal|powershell|cmd|explorer|task\s+manager|tab|tabs|window|windows)\b",
    re.IGNORECASE,
)
_KNOWN_SITE_NAV_RE = re.compile(
    _IMPERATIVE_LEAD
    + r"(?:(?:open|go\s+to|visit|navigate\s+to|browse\s+to|launch)\s+(?:(?:a|the|my)\s+)?"
    + r"(?:youtube|gmail|github|reddit|netflix|wikipedia|chatgpt|whatsapp|google|hacker\s*news)\b"
    + r"|(?:in|on)\s+(?:brave|chrome|edge|firefox)\b.{0,24}\b(?:open|launch|start|go\s+to|visit|navigate\s+to)\b)",
    re.IGNORECASE,
)
_WINDOW_PROCESS_RE = re.compile(
    _IMPERATIVE_LEAD
    + r"(?:list|show|get|check|inspect|focus|close|kill|terminate)"
    + r"\s+(?:all\s+|my\s+|the\s+|currently\s+)?"
    + r"(?:open\s+windows|windows|running\s+processes|processes)\b",
    re.IGNORECASE,
)
_INPUT_MEDIA_CLIPBOARD_RE = re.compile(
    _IMPERATIVE_LEAD
    + r"(?:press\s+(?:ctrl|alt|shift|win|enter|esc|escape|tab|space|f\d+)"
    + r"|volume\s+(?:up|down)"
    + r"|(?:mute|unmute)\s+(?:my\s+|the\s+)?(?:pc|volume|audio|sound|mic)"
    + r"|(?:read|get|clear|copy\s+to)\s+(?:my\s+|the\s+)?clipboard"
    + r"|(?:play|pause|resume)\s+(?:the\s+|my\s+)?(?:music|audio|sound)"
    + r"|click\s+(?:on\s+)?(?:the\s+)?button)\b",
    re.IGNORECASE,
)
_SCREENSHOT_OCR_RE = re.compile(
    _IMPERATIVE_LEAD
    + r"(?:(?:take|capture)\s+(?:a\s+|the\s+|my\s+)?(?:screenshot|screen)"
    + r"|(?:inspect|read\s+text\s+(?:from|on)|ocr)\s+(?:my\s+|the\s+)?screen)\b",
    re.IGNORECASE,
)
_SYSTEM_TELEMETRY_RE = re.compile(
    _IMPERATIVE_LEAD
    + r"(?:check|show|get|display|inspect)\s+(?:my\s+|the\s+)?(?:current\s+)?"
    + r"(?:cpu|ram|memory|battery|disk|storage|wifi|wi-fi|ip\s+address|uptime|system\s+info|running\s+processes)\b"
    + r"|\bwhat(?:'s| is)\s+my\s+(?:current\s+)?"
    + r"(?:cpu|ram|memory|battery|disk|storage|wifi|wi-fi|ip\s+address|uptime|system\s+info)\b",
    re.IGNORECASE,
)
_FILE_FOLDER_ACTION_RE = re.compile(
    _IMPERATIVE_LEAD
    + r"(?:check|list|show|inspect|open|read|delete|remove|create|write|edit|search|find|parse|hash|empty|clear|clean|wipe|purge|copy|move|rename|count|tell|chk|shw|lst)"
    + r"\s+(?:all\s+|a\s+|the\s+|my\s+)?"
    + r"(?:files?|documents?|director(?:y|ies)|desktop|downloads|root\s+(?:of\s+this\s+)?directory|\.[a-z0-9]+)\b"
    + r"|\bwhat(?:'s| is)\s+(?:on|in)\s+my\s+(?:desktop|downloads|documents)\b",
    re.IGNORECASE,
)
_WIN_PATH_ACTION_RE = re.compile(
    r"\b(?:list|read|create|write|delete|remove|search|check|look\s+at|inspect|summari[sz]e|scan|clone|sort|move|copy|open|git|"
    r"empty|clear|clean|wipe|purge|run|execute|count|add|append|edit|modify|rename|backup|archive|zip|unzip|show|find|tell|"
    r"chk|shw|lst|del|dlt|delte|cpy|opn)\b.{0,80}[A-Za-z]:\\",
    re.IGNORECASE,
)
_SERVER_PORT_PROCESS_RE = re.compile(
    r"(?:\bport\s+\d{2,5}\b.{0,80}\b(?:find|check|stop|kill|busy|using|what'?s\s+using|start|restart|listen)\b"
    r"|\b(?:find|check|stop|kill|what'?s\s+using)\b.{0,60}\bport\s+\d{2,5}\b"
    r"|\bstart\s+(?:the\s+|my\s+)?(?:server|backend|service)\s+and\s+confirm\b)",
    re.IGNORECASE,
)
_REPO_BATCH_FILE_ACTION_RE = re.compile(
    r"(?:\b(?:check|scan|inspect|search)\s+(?:this|my|the)\s+(?:repo|repository|codebase|git\s+history)\b"
    r"|\bsummari[sz]e\s+(?:every|all|the)\s+(?:documents?|files?)\s+in\b"
    r"|\b(?:sort|organi[sz]e)\s+(?:the\s+|my\s+|only\s+the\s+)?(?:pdfs?|files?|folders?|[a-z0-9_.-]+)\s+(?:into|by)\b"
    r"|\bonly\s+sort\s+(?:the\s+)?[a-z0-9_.-]+\b"
    r"|\bput\s+(?:everything\s+else|the\s+rest|them|other\s+files?)\s+back\b"
    r"|\b(?:restore|move)\s+(?:all\s+other|the\s+other|remaining|other|all)\s+files?\s+(?:back|to\s+(?:their\s+)?original)\b"
    r"|\bclone\s+(?:my|the|this)\s+(?:project|repo|repository)\b)",
    re.IGNORECASE,
)
_URL_RE = re.compile(r"https?://[^\s'\"<>]+", re.IGNORECASE)
_BARE_DOMAIN_RE = re.compile(
    r"(?<![@\w/.-])(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+"
    r"(?:com|org|net|io|dev|gov|edu|ai|co|news|app|in|uk|de|fr|jp|xyz|me|tv|gg|info|biz)\b",
    re.IGNORECASE,
)
_URL_ACTION_VERB_RE = re.compile(
    r"\b(?:open|go\s+to|navigate|visit|browse|load|fetch|check|inspect|scrape|extract|find|read|summarize|summarise|"
    r"fill|click|submit|download|screenshot|capture|search|look\s+(?:at|up|across|through|on)|crawl|scan|compare|"
    r"catalog(?:ue)?|cheapest|lowest[- ]priced|highest[- ]rated|listings?|openings?)\b",
    re.IGNORECASE,
)
_DOMAIN_NAV_RE = re.compile(
    _IMPERATIVE_LEAD
    + r"(?:go\s+to|open|visit|navigate\s+to|browse\s+to)\s+(?:https?://)?[a-z0-9.-]+\.(?:com|org|net|io|dev|gov|edu|ai|co|news|app)\b",
    re.IGNORECASE,
)
_CREATIVE_OR_CODING_HELP_RE = re.compile(
    r"^\s*(?:please\s+|can\s+you\s+|could\s+you\s+)?"
    r"(?:write|draft|compose|generate|give\s+me|show\s+me|create)\s+"
    r"(?:a|an|some|me(?:\s+a|\s+an)?)?\s*"
    r"(?:python|javascript|typescript|rust|go|bash|sql|html|css|code|script|function|class|regex|query|"
    r"poem|story|essay|email|letter|message|recipe|plan|summary|joke|list|ideas|example|snippet|template)\b",
    re.IGNORECASE,
)
_EXPLICIT_LOCAL_TARGET_RE = re.compile(
    r"(?:[A-Za-z]:\\|\b(?:on\s+(?:my\s+)?desktop|in\s+(?:my\s+)?(?:folder|directory|downloads|documents)|"
    r"on\s+my\s+pc|to\s+disk|save\s+(?:it|this)\s+to\s+(?:a\s+)?file)\b)",
    re.IGNORECASE,
)
_COMPUTER_ACTION_CUE_RE = re.compile(
    r"\b(?:files?|folders?|director(?:y|ies)|desktop|downloads|documents|browser|brave|chrome|edge|firefox|"
    r"tabs?|windows?|apps?|screen|screenshot|ocr|click|press|hotkey|clipboard|volume|mute|music|audio|"
    r"process(?:es)?|cpu|ram|battery|disk|wifi|wi-fi|uptime|shut\s*down|shutdown|restart|reboot|hibernate|sleep|lock|"
    r"terminal|powershell|cmd|pytest|command|scripts?|run|execute|open|launch|close|kill|delete|remove|move|rename|"
    r"empty|clear|clean|backup|count|biggest|largest|smallest|junction|symlink|"
    r"uninstall|schedules?|telegram|discord|slack|whatsapp|srat|devices?|worker|pairing|"
    r"emails?|inbox|gmail|outlook|newsletters?|unsubscribe|calendars?|reminders?|cart|vs\s*code|vscode|git\s+pull|recycle\s+bin|"
    r"port\s+\d+|localhost|repo(?:sitory)?|commits?|\bgit\b|github|readme|notepad|\bcsv\b|pdfs?|project|server|backend|daemon|"
    r"local\s+mode|online\s+mode|auto\s+mode|offline\s+lock|autonomy|restricted|approvals?|workspace)\b"
    r"|[A-Za-z]:\\|https?://|www\.|\.[a-z0-9]{2,4}\b",
    re.IGNORECASE,
)
_ABBREV_ACTION_TOKENS = frozenset({
    "chk", "chck", "shw", "lst", "fl", "fls", "fil", "fils", "fldr", "fldrs",
    "dir", "dirs", "bigst", "bgst", "delte", "dlt", "bkp", "cnt", "opn", "cpy", "rmv",
})
_FUZZY_ACTION_VOCAB = (
    "delete", "remove", "empty", "files", "folder", "directory", "desktop",
    "downloads", "biggest", "largest", "smallest", "search", "backup", "count",
    "browser", "terminal", "script", "window", "process", "screenshot", "resume",
    "summarize", "summarise",
)


def _has_fuzzy_computer_cue(text: str) -> bool:
    if _COMPUTER_ACTION_CUE_RE.search(text or ""):
        return True
    tokens = re.findall(r"[a-z0-9]+", (text or "").lower())
    if any(t in _ABBREV_ACTION_TOKENS for t in tokens):
        return True
    return any(
        len(t) >= 4 and bool(difflib.get_close_matches(t, _FUZZY_ACTION_VOCAB, n=1, cutoff=0.78))
        for t in tokens
    )


def _is_informal_local_folder_action(text: str) -> bool:
    """Detect misspelled/abbreviated/Hinglish local folder or file commands without over-triggering on chat."""
    raw = (text or "").strip()
    if not raw:
        return False
    low = raw.lower()
    if low.startswith(("how does ", "how do ", "what is a ", "explain ", "define ", "compare ", "interview me", "act as an interviewer")):
        return False
    tokens = re.findall(r"[a-z0-9]+", low)
    has_action_cue = bool(
        any(t in _ABBREV_ACTION_TOKENS for t in tokens)
        or re.search(r"\b(?:check|list|show|tell|find|delete|remove|empty|clear|copy|move|count|biggest|largest|smallest|heaviest|lightest|item|items|wipe|files?)\b", low)
        or any(len(t) >= 4 and bool(difflib.get_close_matches(t, ("delete", "biggest", "largest", "smallest", "files", "folder", "empty", "check", "show"), n=1, cutoff=0.78)) for t in tokens)
    )
    if not has_action_cue:
        return False
    has_local_target = bool(
        re.search(r"[A-Za-z]:\\", raw)
        or re.search(r"(?:^|\s)[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+", raw)
        or re.search(r"\b(?:in|inside|from|on)\s+[A-Za-z0-9_.-]*(?:[-_][A-Za-z0-9_.-]+|desktop|downloads|documents)\b", low)
        or re.search(r"\b(?:chk|chck|check|shw|show|lst|list|empty|clear|clean|open|opn|delete|delte|dlt|count)\s+[A-Za-z0-9_.-]*[-_][A-Za-z0-9_.-]+\b", low)
    )
    return has_local_target
_CONVERSATION_FIRST_RE = re.compile(
    r"\b(?:talk\s+(?:it|this)\s+through\s+with\s+me\s+first|let'?s\s+talk\s+(?:it|this)\s+through\s+first|"
    r"talk\s+to\s+me\s+first|chat\s+with\s+me\s+first)\b",
    re.IGNORECASE,
)
_ACTION_CLAUSE_IN_QUESTION_RE = re.compile(
    r"\b(?:add\s+(?:the\s+(?:\w+\s+){1,3}|it\s+|this\s+|that\s+)?to\s+(?:my\s+)?cart|"
    r"save\s+(?:a\s+|the\s+)?(?:\w+\s+){0,4}to\s+(?:my\s+)?desktop|"
    r"fill\s+(?:out|in|each)\s+(?:the\s+|each\s+)?(?:form|application)|"
    r"unsubscribe\s+(?:me\s+)?from|"
    r"draft\s+repl(?:y|ies)|"
    r"add\s+(?:each|it|them)\s+to\s+(?:my\s+)?calendar|"
    r"pull\s+the\s+latest|"
    r"run\s+the\s+tests|"
    r"check\s+my\s+(?:unread\s+)?emails?|"
    r"go\s+through\s+(?:the\s+)?newsletters?\s+in\s+my\s+inbox|"
    r"open\s+(?:my\s+current\s+project|the\s+top\s+\w+\s+listings?)|"
    r"send\s+it\s+to\s+(?:the\s+)?recycle\s+bin|"
    r"delete\s+(?:only\s+what|the\s+old))\b"
    r"|^\s*(?:please\s+)?remember\s+that\b.*\bcalendar\b",
    re.IGNORECASE,
)


def classify_chat_intent_deterministic(message: str) -> Optional[bool]:
    """Deterministically classify a chat message as actionable (True), conversational (False), or ambiguous (None).

    Evaluates conceptual/interrogative guards BEFORE imperative action rules and uses
    bounded-proximity clause grammar instead of unbounded ``verb .* noun`` wildcards so
    technical questions such as "How does a lock work in an operating system?" never
    misfire as power/OS commands.
    """
    from sunday.cognition.introspection import IntrospectionEngine

    text = (message or "").strip()
    if not text:
        return False
    lower = text.lower()

    _has_control_bypass = any(
        tok in lower
        for tok in (
            "srat",
            "pc worker",
            "pc-worker",
            "paired device",
            "paired pc",
            "pairing code",
            "switch to ",
            "local mode",
            "online mode",
            "auto mode",
            "set mode",
            "offline lock",
            "full autonomy",
            "restricted mode",
            "create schedule",
            "pause schedule",
            "resume schedule",
            "delete schedule",
            "send telegram",
            "send discord",
            "send slack",
            "coding workspace",
            "cancel task",
            "pause task",
            "resume task",
            "pending approval",
            "list models",
            "use grok",
            "use gemini",
            "use deepseek",
            "use my gpu",
            "use ollama",
        )
    )
    if not _has_control_bypass and IntrospectionEngine.is_introspection_query(text):
        return False

    normalized = lower.rstrip("?!., ")
    if normalized in _GREETING_SET:
        return False

    if _CONVERSATION_FIRST_RE.search(lower):
        return False

    has_explicit_cmd = bool(_EXPLICIT_CMD_RE.search(lower))
    has_explicit_win_path = bool(_WIN_PATH_ACTION_RE.search(text))
    has_explicit_url = bool(_URL_RE.search(text) or _BARE_DOMAIN_RE.search(text))
    has_url_action = bool(has_explicit_url and _URL_ACTION_VERB_RE.search(lower))
    has_action_domain = bool(_DOMAIN_NAV_RE.search(lower))
    has_action_clause = bool(_ACTION_CLAUSE_IN_QUESTION_RE.search(lower))
    has_possessive_telemetry = bool(
        re.search(
            r"\bwhat(?:'s| is)\s+my\s+(?:current\s+)?(?:cpu|ram|memory|battery|disk|storage|wifi|wi-fi|ip\s+address|uptime|system\s+info)\b"
            r"|\bwhat(?:'s| is)\s+(?:on|in)\s+my\s+(?:desktop|downloads|documents|screen)\b",
            lower,
        )
    )

    # Layer 1: Conceptual / knowledge questions stay chat unless paired with an explicit executable target.
    is_conceptual = lower.startswith(_CONCEPTUAL_PREFIXES) or bool(
        re.match(r"^(?:can|could|would|do|does|is|are)\s+(?:a|an|the)\s+", lower)
    )
    has_informal_local = _is_informal_local_folder_action(text)
    if is_conceptual and not (
        has_explicit_win_path
        or has_url_action
        or has_action_domain
        or has_action_clause
        or has_possessive_telemetry
        or has_informal_local
    ):
        return False

    if (
        _CREATIVE_OR_CODING_HELP_RE.search(text)
        and not _EXPLICIT_LOCAL_TARGET_RE.search(text)
        and not has_explicit_cmd
        and not has_url_action
        and not has_action_domain
    ):
        return False

    # Layer 2: Imperative, bounded-proximity computer/tool action grammar.
    has_power_action = bool(
        not re.search(r"\boperating\s+system\b", lower)
        and (_POWER_ACTION_RE.search(lower) or _BARE_POWER_ACTION_RE.match(lower))
    )
    has_desktop_vision_action = bool(
        _APP_CONTROL_RE.search(lower)
        or _WINDOW_PROCESS_RE.search(lower)
        or _INPUT_MEDIA_CLIPBOARD_RE.search(lower)
        or _SCREENSHOT_OCR_RE.search(lower)
        or _SYSTEM_TELEMETRY_RE.search(lower)
    )
    has_browser_site_action = bool(_KNOWN_SITE_NAV_RE.search(lower))
    has_file_action = bool(_FILE_FOLDER_ACTION_RE.search(lower))
    has_server_port_action = bool(_SERVER_PORT_PROCESS_RE.search(lower))
    has_repo_batch_action = bool(_REPO_BATCH_FILE_ACTION_RE.search(lower))

    if (
        _has_control_bypass
        or has_explicit_cmd
        or has_explicit_win_path
        or has_url_action
        or has_action_domain
        or has_action_clause
        or has_desktop_vision_action
        or has_browser_site_action
        or has_power_action
        or has_file_action
        or has_server_port_action
        or has_repo_batch_action
        or has_informal_local
    ):
        return True

    if len(text.split()) <= 1:
        return False

    return None


_PUSHBACK_CHALLENGE_RE = re.compile(
    r"(?:^\s*(?:no|nope|nah|actually|wrong|incorrect)\b[,.\s]"
    r"|\b(?:double\s+that|triple\s+that|half\s+that|that'?s\s+(?:wrong|incorrect|not\s+right)|"
    r"not\s+right|are\s+you\s+sure|check\s+again|recount|count\s+again|verify\s+again|"
    r"look\s+again|you\s+missed|wrong\s+(?:count|number|answer)|actually\s+there\s+(?:are|is|were)|"
    r"aren'?t\s+there|isn'?t\s+(?:it|there)|didn'?t\s+you\s+miss|shouldn'?t\s+(?:it|there))\b)",
    re.IGNORECASE,
)


def is_verifiable_pushback_followup(message: str, history: Optional[List[Any]]) -> bool:
    """Return True when a short pushback challenges a recent verifiable tool/filesystem/web turn."""
    txt = (message or "").strip()
    if not txt or len(txt) > 160 or not history:
        return False
    if not _PUSHBACK_CHALLENGE_RE.search(txt):
        return False
    for turn in history[-4:]:
        role = str(getattr(turn, "role", None) or (turn.get("role") if isinstance(turn, dict) else "")).lower()
        content = str(getattr(turn, "content", None) or (turn.get("content") if isinstance(turn, dict) else "")).strip()
        if not content:
            continue
        if role == "user" and classify_chat_intent_deterministic(content) is True:
            return True
        if role == "assistant" and (
            re.search(r"[A-Za-z]:\\", content)
            or any(
                tok in content.lower()
                for tok in ("files.list_directory", "full autonomy", "listed ", "entries in ", "browser.")
            )
        ):
            return True
    return False


async def _classify_actionable_task_request_in_chat(
    message: str,
    history: Optional[List[Any]] = None,
) -> bool:
    """Classify whether a Sunday Chat message requests actionable execution on the computer."""
    deterministic = classify_chat_intent_deterministic(message)
    if deterministic is not None:
        return deterministic
    if is_verifiable_pushback_followup(message, history):
        return True

    text = (message or "").strip()
    if not _has_fuzzy_computer_cue(text):
        return False

    # Layer 3: Cognitive LLM Intent Classification Fallback for genuinely ambiguous prompts
    try:
        gw = runtime.get_model_gateway()
        local_provider = "ollama"
        selected_model: Optional[str] = None
        if hasattr(gw, "catalog"):
            enabled_local = [
                m for m in gw.catalog.list_local()
                if getattr(m, "enabled", True) and m.id != "ollama:default"
            ]
            ollama_qwen = [
                m for m in enabled_local
                if m.provider == "ollama" and m.name.lower().startswith("qwen")
            ]
            if ollama_qwen:
                local_provider = "ollama"
                selected_model = ollama_qwen[0].name
            elif enabled_local:
                local_provider = enabled_local[0].provider
                selected_model = enabled_local[0].name

        op_mode = str(getattr(runtime.settings, "operating_mode", "local") or "local").lower()
        lock_val = str(getattr(runtime.settings, "offline_lock", "unlocked") or "unlocked").lower()
        cls_targets: List[tuple[str, Optional[str], float]] = []

        online_prov: Optional[str] = None
        online_mod: Optional[str] = None
        if op_mode in {"online", "auto"} and lock_val != "locked":
            try:
                from sunday.api.routers import system_modes

                routing_info = system_modes._resolve_mode_routing_status()
                online_route = (routing_info.get("mode_routing") or {}).get("online") or {}
                online_prov = online_route.get("provider") or routing_info.get("online_active_provider")
                online_mod = online_route.get("model") or routing_info.get("online_active_model")
            except Exception as route_exc:
                logger.debug("Online route lookup for intent classification skipped: %s", route_exc)
                online_prov = None
            if not online_prov and hasattr(gw, "preferences"):
                online_prov = (
                    getattr(gw.preferences, "online_preferred_provider", None)
                    or getattr(gw.preferences, "preferred_provider", None)
                )
                online_mod = (
                    getattr(gw.preferences, "online_preferred_model", None)
                    or getattr(gw.preferences, "preferred_model", None)
                )

        if op_mode == "online" and lock_val != "locked" and online_prov:
            cls_targets.append((str(online_prov), online_mod, 5.0))
        elif op_mode == "auto" and lock_val != "locked":
            prefer_local = bool(getattr(getattr(gw, "preferences", None), "prefer_local", True))
            if not prefer_local and online_prov:
                cls_targets.append((str(online_prov), online_mod, 5.0))
                cls_targets.append((local_provider, selected_model, 2.5))
            else:
                cls_targets.append((local_provider, selected_model, 2.5))
                if online_prov:
                    cls_targets.append((str(online_prov), online_mod, 5.0))
        else:
            cls_targets.append((local_provider, selected_model, 4.0))

        prompt = (
            "Analyze the user message. Does it ask the assistant to take an action on the computer "
            "(e.g. read/write/list/delete/search files or folders, open a browser or navigate to websites/URLs, "
            "scrape/extract web pages, interact with Windows desktop apps/windows/processes, take screenshots/OCR, "
            "or run commands/tests/diagnostics) or is it general conversational talk / knowledge question?\n\n"
            f"User message: {text}\n\n"
            'Respond with ONLY "ACTION" if it asks to perform an action on the computer, or "CONVERSATION" if it is chat or general information.\nResponse:'
        )
        for cls_prov, cls_mod, cls_timeout in cls_targets:
            try:
                gen_kwargs: Dict[str, Any] = {
                    "prompt": prompt,
                    "provider": cls_prov,
                    "temperature": 0.0,
                    "max_tokens": 8,
                }
                if cls_mod:
                    gen_kwargs["model"] = cls_mod
                if cls_prov == "ollama":
                    gen_kwargs["think"] = False
                elif cls_prov in {"sensenova", "bonsai_local"}:
                    gen_kwargs["enable_thinking"] = False
                res = await asyncio.wait_for(gw.generate(**gen_kwargs), timeout=cls_timeout)
                ans = (res.text if hasattr(res, "text") else str(res)).strip().upper()
                return bool(re.match(r"^\s*ACTION\b", ans)) and not bool(re.search(r"\b(?:NOT|NO)\s+ACTION\b", ans))
            except Exception as inner_exc:
                logger.debug("Intent classification attempt (%s/%s) failed: %s", cls_prov, cls_mod, inner_exc)
        return False
    except Exception as exc:
        logger.debug("Cognitive intent classification fallback bypassed: %s", exc)
        return False


def _is_actionable_task_request_in_chat(message: str) -> bool:
    """Synchronous fast check fallback for non-async callers."""
    return bool(classify_chat_intent_deterministic(message))


def _infer_chat_task_type(message: str) -> Any:
    """Infer TaskType for an actionable chat command."""
    from sunday.core.task_models import TaskType

    lower = (message or "").lower()
    if any(
        tok in lower
        for tok in (
            "compare ", "research ", "internship", "openings", "newsletters",
            "summarise ", "summarize ",
        )
    ) and "cart" not in lower and "unsubscribe" not in lower:
        return TaskType.RESEARCH
    if re.search(r"https?://", lower) or any(
        tok in lower
        for tok in (
            "browser", "website", "webpage", "url", "wikipedia", "hacker news",
            "screenshot", "ocr", "window", "windows", "process", "processes",
            "notepad", "calculator", "click", "form", "application", "listings",
            "cart", "email", "emails", "inbox", "calendar", "unsubscribe",
        )
    ):
        return TaskType.AUTOMATION
    if any(tok in lower for tok in ("parse document", "generate document", "document outline")):
        return TaskType.DOCUMENT
    return TaskType.SYSTEM


def _chat_team_analysis_eligible(message: str, attachments: List[Any]) -> bool:
    lower = (message or "").lower()
    if any(tok in lower for tok in ("code", "bug", "error", "debug", "fix", "patch", "traceback", "refactor", "failing", "analyze")):
        return True
    return any(getattr(att, "text_content", None) for att in attachments)


def _message_needs_screen_context(message: str, *, has_cached_highlight: bool = False) -> bool:
    """Return True when a user prompt references on-screen content, active context, code/errors, or short deictic asks."""
    txt = (message or "").strip()
    if not txt:
        return False
    if re.match(
        r"^(?:hi|hello|hey|thanks?|thank\s+you|clear(?:\s+(?:screen|canvas|drawings?|annotations?))?|bye|ok(?:ay)?|stop)[.!?]*$",
        txt,
        re.IGNORECASE,
    ):
        return False
    if re.search(
        r"\b(?:this|that|these|those|here|it|screen|page|window|tab|app|browser|editor|ide|terminal|pdf|doc|slide|"
        r"code|function|class|method|variable|line|file|error|bug|warning|exception|traceback|log|output|"
        r"selected|highlighted|selection|above|below|left|right|looking\s+at|reading|open|visible|current|"
        r"on\s+my|what\s+am\s+i|summarize|review|debug|fix|refactor|translate|solve|answer\s+(?:question|q\d*))\b",
        txt,
        re.IGNORECASE,
    ):
        return True
    words = txt.split()
    if has_cached_highlight and len(words) <= 6:
        return True
    if len(words) <= 3 and re.match(
        r"^(?:explain|why|how|help|break\s+down|meaning|what\s+next)[?!.]*$",
        txt,
        re.IGNORECASE,
    ):
        return True
    return False


def _resolve_visual_gemini_model(gateway: Any) -> Optional[str]:
    """Resolve the active Gemini model name from catalog/config, preferring active flash models."""
    gem_entries = (
        [e for e in gateway.catalog.list() if getattr(e, "provider", "") == "gemini"]
        if hasattr(gateway, "catalog")
        else []
    )
    enabled_names = [e.name for e in gem_entries if getattr(e, "enabled", True)]
    if gem_entries and not enabled_names:
        return None

    def _is_cooling(name: str) -> bool:
        return (
            not os.environ.get("PYTEST_CURRENT_TEST")
            and runtime._UNREACHABLE_STREAM_TARGETS.get(("gemini", name), 0.0) > time.monotonic()
        )

    env_configured = (os.environ.get("SUNDAY_GEMINI_MODEL") or "").strip()
    configured = (env_configured or getattr(runtime.settings, "gemini_model", "") or "").strip()
    if (
        not os.environ.get("PYTEST_CURRENT_TEST")
        and env_configured
        and (env_configured in enabled_names or not gem_entries)
        and not _is_cooling(env_configured)
    ):
        return env_configured

    for pref in (
        "gemini-3.5-flash-lite",
        "gemini-3.5-flash",
        "gemini-4-hydrogen",
        "gemini-3.8-flash",
        "gemini-2.5-flash",
        "gemini-2.5-pro",
        "gemini-auto",
    ):
        if pref in enabled_names and not _is_cooling(pref):
            return pref

    base_url = str(getattr(runtime.settings, "gemini_base_url", "") or os.environ.get("SUNDAY_GEMINI_BASE_URL") or "").lower()
    is_local_proxy = any(host in base_url for host in ("127.0.0.1", "localhost", "::1"))
    if not gem_entries and not is_local_proxy:
        return configured or "gemini-3.5-flash-lite"

    if configured and configured in enabled_names and not _is_cooling(configured):
        return configured
    for name in enabled_names:
        if not _is_cooling(name):
            return name
    if enabled_names:
        return enabled_names[0]
    return configured or "gemini-3.5-flash-lite"


def _is_visual_generation_request(message: str, *, enable_drawing: bool = False) -> bool:
    """Return True when a user prompt asks to generate or refine an image, 3D model, diagram, or visual drawing."""
    txt = (message or "").strip()
    if not txt:
        return False
    if re.search(
        r"\b(?:draw|sketch|sculpt|visuali[sz]e|illustrate|diagram|flowchart|wireframe|blueprint|doodle|3d\s+(?:model|object|scene|figure|suit)|render)\b",
        txt,
        re.IGNORECASE,
    ):
        return True
    if re.search(
        r"\b(?:generate|create|make|build|paint|design)\s+(?:an?\s+|me\s+(?:an?\s+)?)?(?:image|picture|photo|illustration|artwork|diagram|visual|3d)\b",
        txt,
        re.IGNORECASE,
    ):
        return True
    if re.search(
        r"\b(?:explain|show|teach|break\s+down|walk\s+through)\b.*\b(?:visual(?:ly)?|with\s+(?:a\s+)?(?:diagram|drawing|3d|sketch|board))\b",
        txt,
        re.IGNORECASE,
    ):
        return True
    if enable_drawing and re.search(
        r"\b(?:more\s+detailed|add\s+.{1,40}\s+to\s+(?:the\s+)?(?:model|drawing|diagram|board|scene)|redesign|recolor|re-?draw)\b",
        txt,
        re.IGNORECASE,
    ):
        return True
    if (
        enable_drawing
        and not re.match(r"^\s*(?:open|click|press|close|switch\s+tab|go\s+to|navigate|scroll)\b", txt, re.IGNORECASE)
        and re.search(
            r"\b(?:explain(?:\s+this)?|break\s+(?:this|it)\s+down|walk\s+me\s+through|teach\s+me|help\s+me\s+understand|how\s+does\b.*\bwork|what\s+is\s+this|(?:on\s+)?my\s+screen|summarize\s+this|design\s+(?:a|an|me)\b|show\s+(?:its|how|the)\b.*\b(?:working|works|anatomy|output|structure|parts))\b",
            txt,
            re.IGNORECASE,
        )
    ):
        return True
    return False
