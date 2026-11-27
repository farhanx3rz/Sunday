"""Channel adapter contracts and normalizers for Telegram, Discord, Slack, and WhatsApp."""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Dict, Optional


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
    reply_to_message_id: Optional[str] = None
    metadata: Dict[str, Any] = field(default_factory=dict)


class ChannelAdapter(ABC):
    """Platform adapter normalizing webhooks and outbound formatting."""

    channel_id: str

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

    def parse_inbound(self, payload: Dict[str, Any]) -> InboundChannelMessage:
        msg = payload.get("message") or payload.get("callback_query", {}).get("message") or payload
        sender = str((msg.get("from") or {}).get("id") or payload.get("sender_id") or "")
        chat = str((msg.get("chat") or {}).get("id") or payload.get("chat_id") or sender)
        text = str(payload.get("callback_query", {}).get("data") or msg.get("text") or payload.get("text") or "")
        return InboundChannelMessage(
            channel_id=self.channel_id,
            sender_id=sender,
            chat_id=chat,
            text=text.strip(),
            message_id=str(msg.get("message_id") or payload.get("update_id") or ""),
        )


class DiscordAdapter(ChannelAdapter):
    channel_id = "discord"

    def parse_inbound(self, payload: Dict[str, Any]) -> InboundChannelMessage:
        author = payload.get("author") or payload.get("member", {}).get("user") or {}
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

    def parse_inbound(self, payload: Dict[str, Any]) -> InboundChannelMessage:
        ev = payload.get("event") or payload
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
