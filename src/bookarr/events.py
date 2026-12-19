"""IRC event types for Bookarr's IRC interface."""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class IrcMessage:
    """A message received from an IRC user or channel."""

    network: str
    sender: str
    target: str
    text: str


@dataclass(frozen=True)
class ChannelKick:
    """A notice that the client was kicked or banned from a channel."""

    network: str
    channel: str


IrcEvent = IrcMessage | ChannelKick
