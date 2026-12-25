"""Celery 应用：RabbitMQ broker，队列带死信（DLX）配置。

消费形态（企业式）：主 worker 只订阅业务队列 codeforge.index；
codeforge.index.dlx 由独立死信消费者进程消费（backend/jobs/dead_letter.py，
可选启用），主 worker 不碰死信队列。
"""

from __future__ import annotations

import logging
from typing import Any

from celery import Celery
from celery.signals import worker_ready
from kombu import Exchange, Queue

from backend.config import get_settings

_settings = get_settings()
logger = logging.getLogger("codeforge.jobs")

# 死信保留期：7 天（毫秒）。DLX 消息只是"异常现场提醒"，PG index_jobs
# 才是真相源，过期自动清理不损失审计与重试入口。
_DLQ_MESSAGE_TTL_MS = 604_800_000

celery_app = Celery("codeforge", broker=_settings.rabbitmq_url)

index_queue = Queue(
    "codeforge.index",
    exchange=Exchange("codeforge"),
    routing_key="index",
    queue_arguments={
        "x-dead-letter-exchange": "codeforge.dlx",
        "x-dead-letter-routing-key": "dead",
    },
)
dead_letter_queue = Queue(
    "codeforge.index.dlx",
    exchange=Exchange("codeforge.dlx"),
    routing_key="dead",
    queue_arguments={
        "x-message-ttl": _DLQ_MESSAGE_TTL_MS,
    },
)

celery_app.conf.update(
    include=["backend.jobs.tasks"],
    task_acks_late=True,
    task_reject_on_worker_lost=True,
    task_time_limit=900,
    task_soft_time_limit=840,
    broker_connection_retry_on_startup=True,
    task_queues=[index_queue],
    task_default_queue="codeforge.index",
    task_default_exchange="codeforge",
    task_default_routing_key="index",
    # recover 周期调度：每 30s 扫描 lease 过期的 RUNNING job 并重投。
    # beat 必须是单实例（企业单独起 beat 进程，worker 可多开）。
    beat_schedule={
        "recover-stale-index-jobs": {
            "task": "codeforge.recover_stale_jobs",
            "schedule": 30.0,
        },
        "scan-repo-index-changes": {
            "task": "codeforge.scan_repo_changes",
            "schedule": 300.0,
        },
        "cleanup-maintenance": {
            "task": "codeforge.cleanup_maintenance",
            "schedule": 60.0,
        },
        "reap-task-workspaces": {
            "task": "codeforge.reap_task_workspaces",
            "schedule": 3600.0,
        },
        "memory-maintenance": {
            "task": "codeforge.memory_maintenance",
            "schedule": 3600.0,
        },
    },
    # 显式声明断线取消策略（acks_late 任务断线后自动重投），消除弃用提示
    worker_cancel_long_running_tasks_on_connection_loss=True,
)


def run_startup_recovery() -> None:
    """worker 启动兜底：恢复 lease 过期 job + 回收残留任务工作区（幂等）。"""
    try:
        from backend.jobs.tasks import recover_stale_jobs_task

        recovered = recover_stale_jobs_task.run()
        if recovered:
            logger.info("worker 启动恢复: 重投 %s 个过期 job", recovered)
    except Exception:  # 启动恢复失败不阻断 worker
        logger.exception("worker 启动恢复失败")
    try:
        from backend.jobs.tasks import reap_task_workspaces_task

        result = reap_task_workspaces_task.run()
        if isinstance(result, dict) and (
            result.get("failed_cleaned") or result.get("pending_expired")
        ):
            logger.info("worker 启动回收: %s", result)
    except Exception:  # 启动回收失败不阻断 worker
        logger.exception("worker 启动回收任务工作区失败")


@worker_ready.connect
def _on_worker_ready(**kwargs: Any) -> None:
    del kwargs
    run_startup_recovery()


__all__ = [
    "celery_app",
    "dead_letter_queue",
    "index_queue",
    "run_startup_recovery",
]
