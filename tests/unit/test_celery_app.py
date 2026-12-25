"""Celery/RabbitMQ 投递层：acks_late、DLX 队列、任务注册与 L3 入口兜底。"""

from __future__ import annotations

import pytest

from backend.jobs import tasks
from backend.jobs.celery_app import (
    celery_app,
    dead_letter_queue,
    index_queue,
    run_startup_recovery,
)
from backend.knowledge.job import IndexJob, JobStatus
from backend.knowledge.job_store import SqlAlchemyJobStore


def test_celery_app_acks_late_and_has_dlx_queue() -> None:
    assert celery_app.conf.task_acks_late is True
    assert celery_app.conf.task_reject_on_worker_lost is True
    arguments = index_queue.queue_arguments or {}
    assert arguments["x-dead-letter-exchange"] == "codeforge.dlx"
    assert arguments["x-dead-letter-routing-key"] == "dead"
    assert dead_letter_queue.name == "codeforge.index.dlx"


def test_index_task_registered_without_auto_retry() -> None:
    assert "codeforge.index_repo" in celery_app.tasks
    task = celery_app.tasks["codeforge.index_repo"]
    assert task.max_retries == 0


def test_default_task_queue_points_to_index_queue() -> None:
    assert celery_app.conf.task_default_queue == "codeforge.index"
    assert celery_app.conf.task_default_routing_key == "index"


def test_main_worker_only_subscribes_index_queue() -> None:
    queues = [queue.name for queue in celery_app.conf.task_queues]
    assert queues == ["codeforge.index"]  # DLQ 由独立死信消费者订阅


def test_beat_schedule_recovers_stale_jobs_every_30s() -> None:
    schedule = celery_app.conf.beat_schedule
    entry = schedule["recover-stale-index-jobs"]
    assert entry["task"] == "codeforge.recover_stale_jobs"
    assert entry["schedule"] == 30.0


def test_beat_schedule_reaps_task_workspaces_hourly() -> None:
    schedule = celery_app.conf.beat_schedule
    entry = schedule["reap-task-workspaces"]
    assert entry["task"] == "codeforge.reap_task_workspaces"
    assert entry["schedule"] == 3600.0
    assert "codeforge.reap_task_workspaces" in celery_app.tasks


def test_worker_startup_recovery_runs_recover_task(monkeypatch) -> None:
    calls: list[str] = []
    monkeypatch.setattr(
        tasks.recover_stale_jobs_task,
        "run",
        lambda: calls.append("recovered") or 0,
    )
    monkeypatch.setattr(
        tasks.reap_task_workspaces_task,
        "run",
        lambda: calls.append("reaped")
        or {"failed_cleaned": 0, "pending_expired": 0, "errors": 0},
    )
    run_startup_recovery()
    assert calls == ["recovered", "reaped"]


def test_dlq_has_seven_day_retention_ttl() -> None:
    arguments = dead_letter_queue.queue_arguments or {}
    assert arguments["x-message-ttl"] == 604_800_000  # 7 天


def test_mark_unexpected_failure_lands_failed_terminal(tmp_path) -> None:
    store = SqlAlchemyJobStore(f"sqlite:///{tmp_path / 'jobs.db'}")
    job = IndexJob(repo_id="repo_x", owner="alice", status=JobStatus.RUNNING)
    store.create(job)

    marked = tasks._mark_job_unexpected_failure(
        job.id, RuntimeError("boom: worker 构造失败"),
        database_url=f"sqlite:///{tmp_path / 'jobs.db'}",
    )

    assert marked is True
    refreshed = store.get(job.id)
    assert refreshed.status is JobStatus.FAILED
    assert "boom: worker 构造失败" in refreshed.error
    assert refreshed.attempts >= 1
    assert refreshed.lease_until is None
    assert refreshed.finished_at is not None


def test_task_unexpected_failure_is_absorbed(monkeypatch, tmp_path) -> None:
    def boom():
        raise RuntimeError("service 构造失败")

    monkeypatch.setattr(tasks, "_create_worker_service", boom)
    monkeypatch.setattr(tasks, "_mark_job_unexpected_failure", lambda *_: True)

    # 兜底成功落库：函数正常返回（Celery 层 ack），异常不冒到任务框架
    assert tasks.index_repo_task.run("job_1") == "job_1"


def test_task_unexpected_failure_reraised_when_db_unavailable(
    monkeypatch,
) -> None:
    def boom():
        raise RuntimeError("service 构造失败")

    monkeypatch.setattr(tasks, "_create_worker_service", boom)
    monkeypatch.setattr(tasks, "_mark_job_unexpected_failure", lambda *_: False)

    # PG 不可用：不 ack，交给 broker 重投等待基础设施恢复
    with pytest.raises(RuntimeError, match="service 构造失败"):
        tasks.index_repo_task.run("job_1")


def test_task_normal_path_calls_run_job(monkeypatch) -> None:
    called: list[str] = []

    class FakeService:
        def run_job(self, job_id: str) -> None:
            called.append(job_id)

    monkeypatch.setattr(tasks, "_create_worker_service", lambda: FakeService())
    assert tasks.index_repo_task.run("job_ok") == "job_ok"
    assert called == ["job_ok"]
