# Backlog scheduling: built-in APScheduler daemon

Backlog mode uses an internal APScheduler daemon taking a cron expression (`--schedule`) rather
than relying on an external cron job. `bookarr backlog` without `--schedule` performs a single
immediate pass and exits, so manual or external-cron runs remain possible while scheduled runs
keep schedule and library paths in one place.

## Considered Options

- **External cron invoking a one-shot run only**: simpler process model and no daemon lifecycle,
  but requires cron configuration outside the app.
- **Always daemon**: no on-demand single pass.
