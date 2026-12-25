"""IndexJob M1：持久化任务、幂等防重、失败上限与启动恢复。"""

from __future__ import annotations

import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from backend.jobs import tasks as job_tasks
from backend.knowledge.embedding import MockEmbeddingProvider
from backend.knowledge.job import IndexJob, JobStatus
from backend.knowledge.job_store import (
    DuplicateActiveJobError,
    InMemoryJobStore,
    SqlAlchemyJobStore,
)
from backend.knowledge.repo import Repo, RepoStatus
from backend.knowledge.repo_store import InMemoryRepoStore
from backend.knowledge.retrieval.rerank import MockReranker
from backend.knowledge.service import (
    KnowledgeError,
    KnowledgeService,
    _is_transient_error,
)


class _UpstreamError(RuntimeError):
    """带 HTTP 状态码的上游 API 错误（模拟 embedding SDK）。"""

    status_code = 503


class _FlakyEmbedding:
    """索引阶段 embedding 持续失败（上游 503，瞬时错误）。"""

    def embed_texts(self, texts: list[str]) -> list[list[float]]:
        raise _UpstreamError("upstream 503")

    def embed_query(self, text: str) -> list[float]:
        return self.embed_texts([text])[0]


class _FailingVectorStore:
    """写入层持续 502：embedding 成功但向量保存失败（本次修复的目标场景）。"""

    def list_paths(self) -> set[str]:
        return set()

    def delete_paths(self, rel_paths: list[str]) -> None:
        return None

    def delete_chunk_ids(self, chunk_ids: list[str]) -> None:
        raise _UpstreamError("qdrant 502")

    def save_chunks(self, chunks: list[dict]) -> None:
        raise _UpstreamError("qdrant 502")

    def update_metadata(self, chunk_ids: list[str], rows: list[dict]) -> None:
        raise _UpstreamError("qdrant 502")


class _FakeQdrantClient:
    """模拟 qdrant client：可配置前 N 次删除失败。"""

    def __init__(self, fail_times: int = 0) -> None:
        self.fail_times = fail_times
        self.calls = 0

    def delete_collection(self, collection_name: str, timeout: int = 10) -> None:
        self.calls += 1
        if self.calls <= self.fail_times:
            raise _UpstreamError("qdrant 502")


class _ListingQdrantClient:
    def __init__(self, names: list[str]) -> None:
        self.names = names
        self.deleted: list[str] = []

    def get_collections(self) -> SimpleNamespace:
        return SimpleNamespace(
            collections=[
                SimpleNamespace(name=name) for name in self.names
            ]
        )

    def delete_collection(self, collection_name: str, timeout: int = 10) -> None:
        self.deleted.append(collection_name)


def _make_service(
    tmp_path: Path,
    *,
    job_store=None,
    job_max_attempts: int = 2,
    repo_path: str | None = None,
    embedding=None,
    retry_backoff: float = 0.0,
) -> tuple[KnowledgeService, InMemoryRepoStore, Repo]:
    if repo_path is None:
        root = tmp_path / "repo"
        root.mkdir()
        (root / "mod.py").write_text(
            "def alpha():\n    return 'alpha_marker'\n",
            encoding="utf-8",
        )
    else:
        root = Path(repo_path)
    store = InMemoryRepoStore()
    service = KnowledgeService(
        repo_store=store,
        embedding=embedding or MockEmbeddingProvider(dim=16),
        reranker=MockReranker(),
        knowledge_root=tmp_path / "knowledge",
        job_store=job_store or InMemoryJobStore(),
        job_max_attempts=job_max_attempts,
        retry_backoff=retry_backoff,
    )
    repo = Repo(user_id="alice", name="demo", repo_path=str(root))
    store.create(repo)
    return service, store, repo


def _wait_for_job(job_store, timeout: float = 8.0) -> IndexJob:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        for job in job_store.list_by_status(JobStatus.SUCCESS):
            return job
        for job in job_store.list_by_status(JobStatus.FAILED):
            return job
        time.sleep(0.05)
    raise AssertionError("job 未在超时时间内结束")


def test_submit_runs_job_and_marks_success(tmp_path: Path) -> None:
    service, _, repo = _make_service(tmp_path)

    service.submit_index(repo)
    job = _wait_for_job(service._job_store)

    assert job.status is JobStatus.SUCCESS
    assert job.attempts >= 1
    assert job.finished_at is not None
    assert repo.status is RepoStatus.READY


def test_duplicate_active_job_rejected(tmp_path: Path) -> None:
    job_store = InMemoryJobStore()
    service, _, repo = _make_service(tmp_path, job_store=job_store)
    first = IndexJob(repo_id=repo.id, owner="alice")
    job_store.create(first)

    service.submit_index(repo)

    active = job_store.find_active_by_repo(repo.id)
    assert active is not None and active.id == first.id
    assert len(job_store.list_by_status(JobStatus.QUEUED)) == 1


def test_permanent_failure_marks_failed_without_wasted_retries(
    tmp_path: Path,
) -> None:
    missing = tmp_path / "missing"
    service, _, repo = _make_service(
        tmp_path,
        job_max_attempts=3,
        repo_path=str(missing),
    )

    service.submit_index(repo)
    job = _wait_for_job(service._job_store)

    assert job.status is JobStatus.FAILED
    assert job.attempts == 1  # 永久失败（目录不存在）不浪费重试
    assert repo.status is RepoStatus.FAILED
    assert job.error


def test_transient_failure_retries_until_exhausted(tmp_path: Path) -> None:
    service, _, repo = _make_service(
        tmp_path,
        job_max_attempts=2,
        embedding=_FlakyEmbedding(),
    )

    service.submit_index(repo)
    job = _wait_for_job(service._job_store)

    assert job.status is JobStatus.FAILED
    assert job.attempts == 2  # 瞬时失败退避重试到上限
    assert repo.status is RepoStatus.FAILED
    assert "503" in job.error


def test_storage_write_failure_marks_job_failed_not_success(
    tmp_path: Path,
    monkeypatch,
) -> None:
    """回归：向量写入层失败（502）时 job 不得标 SUCCESS，应重试后 FAILED。"""
    service, _, repo = _make_service(
        tmp_path,
        job_max_attempts=2,
        retry_backoff=0.0,
    )
    failing = _FailingVectorStore()
    monkeypatch.setattr(service, "_vector_store", lambda current_repo: failing)

    service.submit_index(repo)
    job = _wait_for_job(service._job_store)

    assert job.status is JobStatus.FAILED
    assert job.attempts == 2  # 写入层 502 视为瞬时错误，退避重试到上限
    assert repo.status is RepoStatus.FAILED
    assert "502" in job.error
    assert "文件索引失败" in job.error


def test_cleanup_job_retries_transient_then_succeeds(tmp_path: Path) -> None:
    service, _, repo = _make_service(
        tmp_path,
        job_max_attempts=3,
        retry_backoff=0.0,
    )
    qdrant = _FakeQdrantClient(fail_times=1)
    service._qdrant_client = qdrant
    job = IndexJob(repo_id=repo.id, owner="alice", kind="cleanup")
    service._job_store.create(job)

    service.run_cleanup_job(job.id)

    refreshed = service._job_store.get(job.id)
    assert refreshed.status is JobStatus.SUCCESS
    assert refreshed.attempts == 2  # 第一次 502 → 重试第二次成功
    assert qdrant.calls == 2


def test_cleanup_job_fails_after_retry_exhausted(tmp_path: Path) -> None:
    service, _, repo = _make_service(
        tmp_path,
        job_max_attempts=2,
        retry_backoff=0.0,
    )
    qdrant = _FakeQdrantClient(fail_times=99)
    service._qdrant_client = qdrant
    job = IndexJob(repo_id=repo.id, owner="alice", kind="cleanup")
    job.max_attempts = 2
    service._job_store.create(job)

    service.run_cleanup_job(job.id)

    refreshed = service._job_store.get(job.id)
    assert refreshed.status is JobStatus.FAILED
    assert refreshed.attempts == 2
    assert "清理失败" in refreshed.error


def test_failed_cleanup_revives_after_delay_with_cap(tmp_path: Path) -> None:
    service, _, repo = _make_service(tmp_path)
    job = IndexJob(repo_id=repo.id, owner="alice", kind="cleanup")
    job.status = JobStatus.FAILED
    job.attempts = 3
    job.updated_at = time.time() - 600  # 超过复活延迟
    service._job_store.create(job)
    dispatched: list[str] = []
    service._dispatcher_cleanup = dispatched.append

    assert service.revive_failed_cleanups() == 1
    refreshed = service._job_store.get(job.id)
    assert refreshed.status is JobStatus.QUEUED
    assert refreshed.revives == 1
    assert refreshed.attempts == 0
    assert dispatched == [job.id]

    # 复活后立刻再检查：未到延迟不复活
    refreshed.status = JobStatus.FAILED
    refreshed.attempts = 3
    refreshed.touch()
    service._job_store.update(refreshed)
    assert service.revive_failed_cleanups() == 0

    # 到达上限后不再复活
    refreshed.updated_at = time.time() - 600
    refreshed.revives = 3
    service._job_store.update(refreshed)
    assert service.revive_failed_cleanups() == 0


def test_reconcile_collections_deletes_only_orphans(tmp_path: Path) -> None:
    service, _, repo = _make_service(tmp_path)
    active_cleanup = IndexJob(repo_id="repo_cleaning", owner="alice", kind="cleanup")
    service._job_store.create(active_cleanup)
    qdrant = _ListingQdrantClient(
        [
            f"alice_{repo.id}",      # 仍有 repos 行：保留
            "alice_repo_cleaning",   # 有活跃 cleanup job：保留
            "alice_orphan_old",      # 孤儿：删除
        ]
    )
    service._qdrant_client = qdrant

    assert service.reconcile_collections() == 1
    assert qdrant.deleted == ["alice_orphan_old"]


def test_is_transient_error_classification() -> None:
    class _Status429(Exception):
        status_code = 429

    class _Status500(Exception):
        status_code = 500

    class _Status401(Exception):
        status_code = 401

    assert _is_transient_error(_Status429()) is True
    assert _is_transient_error(_Status500()) is True
    assert _is_transient_error(_Status401()) is False
    assert _is_transient_error(RuntimeError("unknown")) is False
    assert _is_transient_error(TimeoutError("timeout")) is True
    wrapped = KnowledgeError("wrap")
    wrapped.__cause__ = _UpstreamError()
    assert _is_transient_error(wrapped) is True


def test_recover_stale_running_job(tmp_path: Path) -> None:
    job_store = InMemoryJobStore()
    dispatched: list[str] = []
    service, _, repo = _make_service(tmp_path, job_store=job_store)
    service._dispatcher = dispatched.append
    stale = IndexJob(repo_id=repo.id, owner="alice", status=JobStatus.RUNNING)
    stale.lease_until = time.time() - 60
    job_store.create(stale)

    recovered = service.recover_stale_jobs()

    assert recovered == 1
    refreshed = job_store.get(stale.id)
    assert refreshed is not None
    assert refreshed.status is JobStatus.QUEUED
    assert refreshed.lease_until is None
    assert dispatched == [stale.id]


def test_recover_task_redispatches_stale_job(
    tmp_path: Path,
    monkeypatch,
) -> None:
    job_store = InMemoryJobStore()
    stale = IndexJob(
        repo_id="repo_stale",
        owner="alice",
        status=JobStatus.RUNNING,
    )
    stale.lease_until = time.time() - 60
    job_store.create(stale)
    dispatched: list[str] = []
    service, _, _ = _make_service(tmp_path, job_store=job_store)
    service._dispatcher = dispatched.append

    monkeypatch.setattr(
        job_tasks,
        "_create_worker_service",
        lambda dispatcher=None, dispatcher_cleanup=None: service,
    )
    recovered = job_tasks.recover_stale_jobs_task.run()

    assert recovered == 1
    refreshed = job_store.get(stale.id)
    assert refreshed is not None
    assert refreshed.status is JobStatus.QUEUED
    assert refreshed.lease_until is None
    assert dispatched == [stale.id]


def test_sql_job_store_unique_active_repo(tmp_path: Path) -> None:
    store = SqlAlchemyJobStore(f"sqlite:///{tmp_path / 'jobs.db'}")
    first = IndexJob(repo_id="repo_1", owner="alice")
    store.create(first)

    with pytest.raises(DuplicateActiveJobError):
        store.create(IndexJob(repo_id="repo_1", owner="alice"))

    first.status = JobStatus.SUCCESS
    first.touch()
    store.update(first)
    store.create(IndexJob(repo_id="repo_1", owner="alice"))


def test_submit_uses_dispatcher_and_run_job_executes(tmp_path: Path) -> None:
    dispatched: list[str] = []
    service, _, repo = _make_service(
        tmp_path,
        job_store=InMemoryJobStore(),
    )
    service._dispatcher = dispatched.append

    service.submit_index(repo)

    assert len(dispatched) == 1
    job = service._job_store.get(dispatched[0])
    assert job is not None
    assert job.status is JobStatus.QUEUED

    service.run_job(job.id)
    refreshed = service._job_store.get(job.id)
    assert refreshed is not None
    assert refreshed.status is JobStatus.SUCCESS


def test_cancel_repo_jobs_marks_active_as_cancelled(tmp_path: Path) -> None:
    job_store = InMemoryJobStore()
    service, _, repo = _make_service(tmp_path, job_store=job_store)
    queued = IndexJob(repo_id=repo.id, owner="alice")
    running = IndexJob(
        repo_id=repo.id,
        owner="alice",
        status=JobStatus.RUNNING,
    )
    done = IndexJob(
        repo_id=repo.id,
        owner="alice",
        status=JobStatus.SUCCESS,
    )
    # 内存 store 的防重约束不允许同仓库两个活跃任务共存，直接插入模拟历史态
    job_store._jobs[queued.id] = queued
    job_store._jobs[running.id] = running
    job_store._jobs[done.id] = done

    cancelled = service.cancel_repo_jobs(repo)

    assert cancelled == 2
    assert job_store.get(queued.id).status is JobStatus.CANCELLED
    assert job_store.get(running.id).status is JobStatus.CANCELLED
    assert job_store.get(done.id).status is JobStatus.SUCCESS
    # 已取消任务即使被消息重投也不会执行
    service.run_job(queued.id)
    assert job_store.get(queued.id).status is JobStatus.CANCELLED
