"""死信消费者：消息解析与 PG 对照处置决策。"""

from __future__ import annotations

import base64
import json

from backend.jobs.dead_letter import (
    _extract_job_id,
    _parse_payload,
    resolve_dead_letter,
)
from backend.knowledge.job import IndexJob, JobStatus
from backend.knowledge.job_store import InMemoryJobStore


def test_parse_celery_payload_and_extract_job_id() -> None:
    payload = {
        "task": "codeforge.index_repo",
        "id": "49e65357-bb62-4942-84b5-63a1368d66fa",
        "args": ["job_abc"],
        "kwargs": {},
        "retries": 0,
    }
    encoded = base64.b64encode(json.dumps(payload).encode("utf-8")).decode("utf-8")

    parsed = _parse_payload(encoded)
    assert parsed is not None
    assert _extract_job_id(parsed) == "job_abc"
    assert _extract_job_id(payload) == "job_abc"


def test_parse_rejects_garbage() -> None:
    assert _parse_payload("not-json-not-base64!") is None
    assert _parse_payload(b"\x00\x01\x02") is None


def test_resolve_orphan_when_job_missing() -> None:
    store = InMemoryJobStore()
    assert resolve_dead_letter("missing", store, lambda _: None) == "orphan"


def test_resolve_redelivers_queued_job() -> None:
    store = InMemoryJobStore()
    job = IndexJob(repo_id="repo_1", owner="alice")
    store.create(job)
    dispatched: list[str] = []

    action = resolve_dead_letter(job.id, store, dispatched.append)

    assert action == "redeliver"
    assert dispatched == [job.id]


def test_resolve_archives_running_and_terminal_jobs() -> None:
    store = InMemoryJobStore()
    running = IndexJob(
        repo_id="repo_2",
        owner="alice",
        status=JobStatus.RUNNING,
    )
    done = IndexJob(
        repo_id="repo_3",
        owner="alice",
        status=JobStatus.FAILED,
    )
    store._jobs[running.id] = running
    store._jobs[done.id] = done

    assert resolve_dead_letter(running.id, store, lambda _: None) == "archive"
    assert resolve_dead_letter(done.id, store, lambda _: None) == "archive"
