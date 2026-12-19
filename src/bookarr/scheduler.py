"""Scheduled backlog runs for Bookarr."""

from __future__ import annotations

from typing import TYPE_CHECKING

from apscheduler.schedulers.blocking import BlockingScheduler
from apscheduler.triggers.cron import CronTrigger

if TYPE_CHECKING:
    from collections.abc import Callable


def build_backlog_scheduler(cron_expression: str, job: Callable[[], None]) -> BlockingScheduler:
    """Create a blocking scheduler with the backlog job on a cron trigger."""
    scheduler = BlockingScheduler()
    scheduler.add_job(job, CronTrigger.from_crontab(cron_expression))
    return scheduler


def run_scheduled_backlog(cron_expression: str, job: Callable[[], None]) -> None:
    """Run the backlog job on a schedule, blocking until interrupted."""
    build_backlog_scheduler(cron_expression, job).start()
