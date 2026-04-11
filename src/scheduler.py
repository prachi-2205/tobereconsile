"""
Scheduler for automated GST compliance checks.

Jobs:
  - Daily at 00:00  → GST Status check for all vendors
  - 10th of month   → Return filing check
  - 20th of month   → Return filing check
"""

import threading
from datetime import datetime

from apscheduler.schedulers.background import BackgroundScheduler
from apscheduler.triggers.cron import CronTrigger

from src.utils.logger import get_logger

logger = get_logger(__name__)

_scheduler: BackgroundScheduler | None = None
_tasks: dict = {}
_tasks_lock = threading.Lock()


def _set_task(task_id: str, status: str, message: str, result=None):
    with _tasks_lock:
        _tasks[task_id] = {"status": status, "message": message, "result": result}


def _scheduled_gst_status():
    """Daily 00:00 — check GST status for all vendors."""
    from src.integrations.gst_compliance import run_gst_status_check_job
    task_id = f"sched_gst_status_{datetime.utcnow().strftime('%Y%m%d')}"
    logger.info("Scheduler: starting GST status check job %s", task_id)
    try:
        run_gst_status_check_job(task_setter=_set_task, task_id=task_id)
    except Exception as exc:
        logger.exception("Scheduled GST status check failed: %s", exc)
        _set_task(task_id, "error", str(exc))


def _scheduled_return_filing():
    """10th and 20th of month — check return filing for all vendors."""
    from src.integrations.gst_compliance import run_return_filing_check_job
    task_id = f"sched_returns_{datetime.utcnow().strftime('%Y%m%d')}"
    logger.info("Scheduler: starting return filing check job %s", task_id)
    try:
        run_return_filing_check_job(task_setter=_set_task, task_id=task_id)
    except Exception as exc:
        logger.exception("Scheduled return filing check failed: %s", exc)
        _set_task(task_id, "error", str(exc))


def init_scheduler(app_tasks: dict, app_tasks_lock: threading.Lock):
    """
    Start the APScheduler background scheduler.
    Shares the app-level _tasks dict so status is visible to Flask routes.
    """
    global _scheduler, _tasks, _tasks_lock
    _tasks      = app_tasks
    _tasks_lock = app_tasks_lock

    _scheduler = BackgroundScheduler(timezone="Asia/Kolkata")

    # Daily at midnight for GST status
    _scheduler.add_job(
        _scheduled_gst_status,
        CronTrigger(hour=0, minute=0),
        id="daily_gst_status",
        replace_existing=True,
    )

    # 10th of each month at 09:00 for return filing
    _scheduler.add_job(
        _scheduled_return_filing,
        CronTrigger(day=10, hour=9, minute=0),
        id="monthly_returns_10th",
        replace_existing=True,
    )

    # 20th of each month at 09:00 for return filing
    _scheduler.add_job(
        _scheduled_return_filing,
        CronTrigger(day=20, hour=9, minute=0),
        id="monthly_returns_20th",
        replace_existing=True,
    )

    _scheduler.start()
    logger.info("Scheduler started: GST status daily at 00:00, returns on 10th & 20th at 09:00")


def get_scheduled_jobs():
    """Return list of scheduled jobs for display."""
    if not _scheduler:
        return []
    jobs = []
    for job in _scheduler.get_jobs():
        next_run = job.next_run_time
        jobs.append({
            "id":       job.id,
            "name":     job.name or job.id,
            "next_run": next_run.strftime("%d-%b-%Y %H:%M") if next_run else "—",
        })
    return jobs
