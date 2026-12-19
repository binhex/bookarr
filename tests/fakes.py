from collections import deque
from collections.abc import Callable

from bookarr.events import IrcEvent


class FakeIrcGateway:
    def __init__(self, channels: list[tuple[str, str]], script: Callable[[str, str, str], None] | None = None):
        self.channels = list(channels)
        self.sent: list[tuple[str, str, str]] = []
        self.events: deque[IrcEvent] = deque()
        self.script = script
        self.closed = False

    def connect_all(self) -> None:
        pass

    def available_channels(self) -> list[tuple[str, str]]:
        return list(self.channels)

    def connected_networks(self) -> set[str]:
        return {network for network, _ in self.channels}

    def send_message(self, network: str, target: str, text: str) -> None:
        self.sent.append((network, target, text))
        if self.script is not None:
            self.script(network, target, text)

    def get_event(self, timeout: float | None = None) -> IrcEvent | None:
        return self.events.popleft() if self.events else None

    def close(self) -> None:
        self.closed = True
