# Persistent download queue and pack history

Bookarr keeps its planned and attempted downloads in the project's SQLAlchemy/SQLite database:
each pack is recorded with bot, pack number, book title, destination and status, plus a pending
queue. This makes runs resumable after a crash and prevents the same pack being requested twice.

## Considered Options

- **History-only, in-memory queue**: no crash recovery.
- **Stateless**: dedupe from the filesystem and logs only.
