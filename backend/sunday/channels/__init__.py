"""Multi-channel messaging adapters & gateway for Sunday (24 channels + DM pairing)."""

from .adapters import (
    CHANNEL_ADAPTER_SPECS,
    ChannelAdapter,
    ChannelCapabilities,
    DiscordAdapter,
    GenericChannelAdapter,
    InboundChannelMessage,
    OutboundChannelMessage,
    SlackAdapter,
    TelegramAdapter,
    WhatsAppAdapter,
    build_default_adapters,
)
from .gateway import ChannelGateway, get_channel_gateway

__all__ = [
    "CHANNEL_ADAPTER_SPECS",
    "ChannelAdapter",
    "ChannelCapabilities",
    "ChannelGateway",
    "DiscordAdapter",
    "GenericChannelAdapter",
    "InboundChannelMessage",
    "OutboundChannelMessage",
    "SlackAdapter",
    "TelegramAdapter",
    "WhatsAppAdapter",
    "build_default_adapters",
    "get_channel_gateway",
]
