# IRC connectivity library: jaraco/irc

Bookarr uses `irc` (jaraco, PyPI `irc`) for IRC protocol connectivity. It is the most widely used
Python IRC library and its synchronous callback model fits the click/APScheduler stack. The XDCC
pack request and DCC transfer are implemented directly on raw sockets because `irc` has no DCC
support.

## Considered Options

- **`irc3`**: asyncio client with built-in DCC, rejected because it is less widely adopted and
  would pull the whole app into an async runtime.
- **`pydle`**: IRCv3 async client with no XDCC/DCC support and a smaller user base.
- **Raw sockets**: full control but unnecessary IRC protocol maintenance.
