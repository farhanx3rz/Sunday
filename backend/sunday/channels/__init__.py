"""OpenClaw-inspired multi-channel messaging adapters & gateway for Sunday."""

from .adapters import (
    ChannelAdapter,
    DiscordAdapter,
    InboundChannelMessage,
    OutboundChannelMessage,
    SlackAdapter,
    TelegramAdapter,
    WhatsAppAdapter,
)
from .gateway import ChannelGateway, get_channel_gateway

__all__ = [
    "ChannelAdapter",
    "ChannelGateway",
    "DiscordAdapter",
    "InboundChannelMessage",
    "OutboundChannelMessage",
    "SlackAdapter",
    "TelegramAdapter",
    "WhatsAppAdapter",
    "get_channel_gateway",
]
