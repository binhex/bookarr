# Search discovery via channel search bots

Bookarr discovers books by sending a per-channel configurable search command to a channel search
bot and parsing its replies into candidates, falling back to auto-detecting the search bot when no
per-channel command is configured. External web indexers are not used.

## Considered Options

- **XDCC pack lists from each bot**: more channel traffic and requires enumerating bots.
- **External pack-list indexers**: fewer channel messages, but depends on third-party sites.
- **Search bot plus indexer fallback**: extra code path to maintain.
