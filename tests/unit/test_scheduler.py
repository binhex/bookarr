import pytest

from bookarr.scheduler import build_backlog_scheduler, run_scheduled_backlog

pytestmark = pytest.mark.unit


def test_build_backlog_scheduler_creates_cron_job():
    scheduler = build_backlog_scheduler("0 4 * * *", lambda: None)
    jobs = scheduler.get_jobs()
    assert len(jobs) == 1
    trigger_text = str(jobs[0].trigger)
    assert "hour='4'" in trigger_text and "minute='0'" in trigger_text


def test_run_scheduled_backlog_starts_blocking_scheduler(monkeypatch):
    events: list[str | tuple[str, bool]] = []

    class FakeScheduler:
        def start(self):
            events.append("started")

    def fake_build(cron, job):
        events.append((cron, callable(job)))
        return FakeScheduler()

    monkeypatch.setattr("bookarr.scheduler.build_backlog_scheduler", fake_build)
    run_scheduled_backlog("0 4 * * *", lambda: None)
    assert events == [("0 4 * * *", True), "started"]
