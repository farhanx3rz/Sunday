"""Channel adapter contracts and normalizers for 24 messaging, team, social, and protocol channels."""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from typing import Any, Dict, Tuple


@dataclass(frozen=True)
class ChannelCapabilities:
    """Capability descriptor for a messaging channel adapter."""

    category: str  # "messaging" | "team" | "social" | "protocol"
    supports_threads: bool = True
    supports_voice_notes: bool = False
    supports_reactions: bool = True
    supports_approvals: bool = True

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


@dataclass
class InboundChannelMessage:
    """Normalized inbound message from an external messaging platform."""

    channel_id: str
    sender_id: str
    chat_id: str
    text: str
    message_id: str = ""
    timestamp: str = field(default_factory=lambda: datetime.now(timezone.utc).isoformat())
    metadata: Dict[str, Any] = field(default_factory=dict)


@dataclass
class OutboundChannelMessage:
    """Normalized outbound message to an external messaging platform."""

    channel_id: str
    chat_id: str
    text: str
    reply_to_message_id: str | None = None
    metadata: Dict[str, Any] = field(default_factory=dict)


class ChannelAdapter(ABC):
    """Platform adapter normalizing webhooks and outbound formatting."""

    channel_id: str
    display_name: str = ""
    capabilities: ChannelCapabilities = ChannelCapabilities(category="messaging")

    @abstractmethod
    def parse_inbound(self, payload: Dict[str, Any]) -> InboundChannelMessage:
        """Normalize a platform webhook payload into an InboundChannelMessage."""

    def format_outbound(self, msg: OutboundChannelMessage) -> Dict[str, Any]:
        """Serialize an OutboundChannelMessage for delivery."""
        return {
            "channel_id": self.channel_id,
            "chat_id": msg.chat_id,
            "text": msg.text,
            "reply_to_message_id": msg.reply_to_message_id,
            "metadata": dict(msg.metadata),
        }


class TelegramAdapter(ChannelAdapter):
    channel_id = "telegram"
    display_name = "Telegram"
    capabilities = ChannelCapabilities(category="messaging", supports_voice_notes=True)

    def parse_inbound(self, payload: Dict[str, Any]) -> InboundChannelMessage:
        cb = payload.get("callback_query") if isinstance(payload.get("callback_query"), dict) else {}
        cb_msg = cb.get("message") if isinstance(cb.get("message"), dict) else {}
        msg = payload.get("message") if isinstance(payload.get("message"), dict) else (cb_msg or payload)
        # For inline callback_query, the clicking user is callback_query["from"], whereas message["from"] is the bot
        sender_obj = (cb.get("from") if isinstance(cb.get("from"), dict) else None) or (
            msg.get("from") if isinstance(msg.get("from"), dict) else {}
        )
        sender = str(sender_obj.get("id") or payload.get("sender_id") or "")
        chat_obj = msg.get("chat") if isinstance(msg.get("chat"), dict) else {}
        chat = str(chat_obj.get("id") or payload.get("chat_id") or sender)
        text = str(cb.get("data") or msg.get("text") or payload.get("text") or "")
        return InboundChannelMessage(
            channel_id=self.channel_id,
            sender_id=sender,
            chat_id=chat,
            text=text.strip(),
            message_id=str(msg.get("message_id") or payload.get("update_id") or ""),
        )


class DiscordAdapter(ChannelAdapter):
    channel_id = "discord"
    display_name = "Discord"
    capabilities = ChannelCapabilities(category="team", supports_voice_notes=True)

    def parse_inbound(self, payload: Dict[str, Any]) -> InboundChannelMessage:
        member = payload.get("member") if isinstance(payload.get("member"), dict) else {}
        author = (
            payload.get("author")
            if isinstance(payload.get("author"), dict)
            else (member.get("user") if isinstance(member.get("user"), dict) else {})
        )
        sender = str(author.get("id") or payload.get("sender_id") or "")
        chat = str(payload.get("channel_id") or payload.get("chat_id") or sender)
        text = str(payload.get("content") or payload.get("text") or "")
        return InboundChannelMessage(
            channel_id=self.channel_id,
            sender_id=sender,
            chat_id=chat,
            text=text.strip(),
            message_id=str(payload.get("id") or ""),
        )


class SlackAdapter(ChannelAdapter):
    channel_id = "slack"
    display_name = "Slack"
    capabilities = ChannelCapabilities(category="team")

    def parse_inbound(self, payload: Dict[str, Any]) -> InboundChannelMessage:
        ev = payload.get("event") if isinstance(payload.get("event"), dict) else payload
        sender = str(ev.get("user") or payload.get("sender_id") or "")
        chat = str(ev.get("channel") or payload.get("chat_id") or sender)
        text = str(ev.get("text") or payload.get("text") or "")
        return InboundChannelMessage(
            channel_id=self.channel_id,
            sender_id=sender,
            chat_id=chat,
            text=text.strip(),
            message_id=str(ev.get("ts") or payload.get("event_id") or ""),
        )


class WhatsAppAdapter(ChannelAdapter):
    channel_id = "whatsapp"
    display_name = "WhatsApp"
    capabilities = ChannelCapabilities(category="messaging", supports_voice_notes=True)

    def parse_inbound(self, payload: Dict[str, Any]) -> InboundChannelMessage:
        sender = str(payload.get("from") or payload.get("sender_id") or "")
        chat = str(payload.get("chat_id") or sender)
        body = payload.get("text", {})
        text = str(body.get("body") if isinstance(body, dict) else (body or payload.get("body") or ""))
        return InboundChannelMessage(
            channel_id=self.channel_id,
            sender_id=sender,
            chat_id=chat,
            text=text.strip(),
            message_id=str(payload.get("id") or ""),
        )


def _extract_first(payload: Dict[str, Any], keys: Tuple[str, ...]) -> str:
    for key in keys:
        cur: Any = payload
        for part in key.split("."):
            if isinstance(cur, dict):
                cur = cur.get(part)
            else:
                cur = None
                break
        if cur is not None and str(cur).strip():
            return str(cur).strip()
    return ""


class GenericChannelAdapter(ChannelAdapter):
    """Configurable webhook normalizer supporting diverse chat, social, and protocol payloads."""

    def __init__(
        self,
        channel_id: str,
        display_name: str,
        capabilities: ChannelCapabilities,
        *,
        sender_keys: Tuple[str, ...] = ("sender_id", "from", "author.id", "user_id", "user", "pubkey", "handle"),
        chat_keys: Tuple[str, ...] = ("chat_id", "channel_id", "room_id", "thread_id", "conversation_id"),
        text_keys: Tuple[str, ...] = ("text", "content", "body", "message", "subject"),
        id_keys: Tuple[str, ...] = ("message_id", "id", "event_id", "ts"),
    ) -> None:
        self.channel_id = channel_id
        self.display_name = display_name
        self.capabilities = capabilities
        self._sender_keys = sender_keys
        self._chat_keys = chat_keys
        self._text_keys = text_keys
        self._id_keys = id_keys

    def parse_inbound(self, payload: Dict[str, Any]) -> InboundChannelMessage:
        sender = _extract_first(payload, self._sender_keys)
        chat = _extract_first(payload, self._chat_keys) or sender
        text = _extract_first(payload, self._text_keys)
        msg_id = _extract_first(payload, self._id_keys)
        return InboundChannelMessage(
            channel_id=self.channel_id,
            sender_id=sender,
            chat_id=chat,
            text=text,
            message_id=msg_id,
        )


CHANNEL_ADAPTER_SPECS: Tuple[Tuple[str, str, ChannelCapabilities, Dict[str, Tuple[str, ...]]], ...] = (
    ("signal", "Signal", ChannelCapabilities("messaging", supports_voice_notes=True), {"sender_keys": ("source", "envelope.source", "sender_id", "from")}),
    ("imessage", "iMessage", ChannelCapabilities("messaging", supports_voice_notes=True), {"sender_keys": ("handle", "sender_id", "from")}),
    ("teams", "Microsoft Teams", ChannelCapabilities("team"), {"sender_keys": ("from.id", "sender_id", "user"), "chat_keys": ("conversation.id", "chat_id", "channel_id")}),
    ("google_chat", "Google Chat", ChannelCapabilities("team"), {"sender_keys": ("user.name", "sender.name", "sender_id"), "chat_keys": ("space.name", "chat_id")}),
    ("matrix", "Matrix", ChannelCapabilities("protocol", supports_voice_notes=True), {"sender_keys": ("sender", "sender_id"), "chat_keys": ("room_id", "chat_id"), "text_keys": ("content.body", "text", "body")}),
    ("nostr", "Nostr", ChannelCapabilities("protocol", supports_reactions=False), {"sender_keys": ("pubkey", "sender_id"), "chat_keys": ("pubkey", "chat_id"), "text_keys": ("content", "text")}),
    ("irc", "IRC", ChannelCapabilities("protocol", supports_threads=False, supports_reactions=False), {"sender_keys": ("nick", "sender_id", "from"), "chat_keys": ("channel", "chat_id")}),
    ("email_imap", "Email (IMAP/SMTP)", ChannelCapabilities("protocol", supports_reactions=False), {"sender_keys": ("from", "sender_id"), "chat_keys": ("thread_id", "message_id", "from"), "text_keys": ("body", "text", "subject")}),
    ("sms_twilio", "SMS (Twilio)", ChannelCapabilities("messaging", supports_threads=False, supports_reactions=False), {"sender_keys": ("From", "from", "sender_id"), "chat_keys": ("From", "chat_id"), "text_keys": ("Body", "body", "text"), "id_keys": ("MessageSid", "id")}),
    ("line", "LINE", ChannelCapabilities("messaging", supports_voice_notes=True), {"sender_keys": ("source.userId", "sender_id"), "chat_keys": ("source.groupId", "source.userId", "chat_id"), "text_keys": ("message.text", "text")}),
    ("wechat", "WeChat", ChannelCapabilities("messaging", supports_voice_notes=True), {"sender_keys": ("FromUserName", "sender_id", "from"), "chat_keys": ("FromUserName", "chat_id"), "text_keys": ("Content", "text")}),
    ("feishu", "Feishu / Lark", ChannelCapabilities("team"), {"sender_keys": ("sender.sender_id.open_id", "sender_id"), "chat_keys": ("message.chat_id", "chat_id"), "text_keys": ("message.content", "text")}),
    ("mattermost", "Mattermost", ChannelCapabilities("team"), {"sender_keys": ("user_id", "user_name", "sender_id"), "chat_keys": ("channel_id", "chat_id")}),
    ("zulip", "Zulip", ChannelCapabilities("team"), {"sender_keys": ("message.sender_email", "sender_id"), "chat_keys": ("message.stream_id", "chat_id"), "text_keys": ("message.content", "content", "text")}),
    ("rocketchat", "Rocket.Chat", ChannelCapabilities("team"), {"sender_keys": ("user_id", "user_name", "sender_id"), "chat_keys": ("channel_id", "chat_id")}),
    ("webchat", "WebChat", ChannelCapabilities("messaging"), {}),
    ("bluesky", "Bluesky", ChannelCapabilities("social"), {"sender_keys": ("author.did", "author.handle", "sender_id"), "chat_keys": ("uri", "chat_id")}),
    ("mastodon", "Mastodon", ChannelCapabilities("social"), {"sender_keys": ("account.acct", "account.id", "sender_id"), "chat_keys": ("id", "chat_id")}),
    ("reddit", "Reddit", ChannelCapabilities("social"), {"sender_keys": ("author", "sender_id"), "chat_keys": ("subreddit", "link_id", "chat_id"), "text_keys": ("body", "text", "title")}),
    ("twitch", "Twitch", ChannelCapabilities("social", supports_threads=False), {"sender_keys": ("user_id", "username", "sender_id"), "chat_keys": ("channel", "broadcaster_user_id", "chat_id")}),
)


def build_default_adapters() -> Dict[str, ChannelAdapter]:
    """Instantiate all 24 built-in messaging, team, social, and protocol channel adapters."""
    adapters: Dict[str, ChannelAdapter] = {
        "telegram": TelegramAdapter(),
        "discord": DiscordAdapter(),
        "slack": SlackAdapter(),
        "whatsapp": WhatsAppAdapter(),
    }
    for cid, name, caps, kwargs in CHANNEL_ADAPTER_SPECS:
        adapters[cid] = GenericChannelAdapter(cid, name, caps, **kwargs)
    return adapters
