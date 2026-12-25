"""KnowledgeService：注册仓库的索引与检索编排（增量/对账/异步，用户隔离）。

索引策略（阶段 A，单机企业式）：
- 文件内容指纹 manifest 驱动“文件级增量”：未变跳过、变更重写、删除清理；
- 双存储（Chroma + BM25）无法原子，采用“按文件幂等重写 + 对账自愈”：
  先写存储、后写 manifest；崩溃后指纹不匹配会在下次触发重写；
- 每仓库一把进程内写锁；异步经线程池提交（阶段 B 换队列 + Redis 锁）。
"""

from __future__ import annotations

import logging
import shutil
import threading
import time
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

from backend.knowledge.embedding.base import EmbeddingProvider
from backend.knowledge.evidence_cache import EvidenceCache
from backend.knowledge.indexing.chroma_store import ChromaVectorStore
from backend.knowledge.indexing.engine import (
    chunk_rel_path,
    fingerprint_rel_path,
    read_text_file,
    scan_files,
)
from backend.knowledge.indexing.git_diff import detect_changes
from backend.knowledge.indexing.keyword import Bm25KeywordStore
from backend.knowledge.indexing.manifest import STORE_VERSION, ManifestStore
from backend.knowledge.indexing.symbols import SymbolStore, extract_symbols
from backend.knowledge.job import IndexJob, JobStatus
from backend.knowledge.job_store import (
    DuplicateActiveJobError,
    JobStore,
)
from backend.knowledge.repo import Repo, RepoStatus
from backend.knowledge.repo_store import RepoStore
from backend.knowledge.retrieval.analyzer import tokenize_text
from backend.knowledge.retrieval.hybrid import merge_hybrid
from backend.knowledge.retrieval.rerank.base import Reranker

_RECALL_K = 20
_CLEANUP_REVIVE_DELAY_S = 300  # FAILED cleanup 至少等 5 分钟再复活，避免抖动风暴
_CLEANUP_MAX_REVIVES = 3  # 复活上限；超限留给对账 GC / 告警

logger = logging.getLogger("codeforge.knowledge")

_RETRY_BACKOFF_MAX = 8.0


def _is_transient_error(exc: BaseException) -> bool:
    """错误是否值得退避重试：5xx/429/超时/网络层视为瞬时，4xx/未知视为永久。

    沿 __cause__/__context__ 链查找原始异常：embedding SDK 的 API 异常带
    status_code；httpx 网络异常靠类型名与 response 状态识别。
    """
    seen: set[int] = set()
    current: BaseException | None = exc
    while current is not None and id(current) not in seen:
        seen.add(id(current))
        status = getattr(current, "status_code", None)
        if isinstance(status, int):
            return status == 429 or status >= 500
        response = getattr(current, "response", None)
        response_status = getattr(response, "status_code", None)
        if isinstance(response_status, int):
            return response_status == 429 or response_status >= 500
        name = type(current).__name__
        if any(key in name for key in ("Timeout", "Connection", "ConnectError")):
            return True
        current = current.__cause__ or current.__context__
    return False


class KnowledgeError(Exception):
    """知识库领域异常基类。"""


class RepoNotIndexedError(KnowledgeError):
    """目标仓库尚未建立索引。"""


class KnowledgeService:
    def __init__(
        self,
        repo_store: RepoStore,
        embedding: EmbeddingProvider,
        reranker: Reranker | None = None,
        knowledge_root: str | Path = ".knowledge",
        index_workers: int = 2,
        auto_index_on_register: bool = True,
        vector_store_backend: str = "chroma",
        qdrant_url: str | None = None,
        qdrant_api_key: str | None = None,
        qdrant_client: Any | None = None,
        job_store: JobStore | None = None,
        job_max_attempts: int = 3,
        dispatcher: Callable[[str], None] | None = None,
        dispatcher_cleanup: Callable[[str], None] | None = None,
        evidence_cache: EvidenceCache | None = None,
        retry_backoff: float = 1.0,
    ) -> None:
        self._repo_store = repo_store
        self._embedding = embedding
        self._reranker = reranker
        self._root = Path(knowledge_root).expanduser()
        self.auto_index_on_register = auto_index_on_register
        self._vector_store_backend = vector_store_backend
        self._qdrant_client = qdrant_client
        self._qdrant_url = qdrant_url
        self._qdrant_api_key = qdrant_api_key
        self._job_store = job_store
        self._job_max_attempts = job_max_attempts
        self._dispatcher = dispatcher
        self._dispatcher_cleanup = dispatcher_cleanup
        self._evidence_cache = evidence_cache
        self._retry_backoff = retry_backoff
        self._index_executor = ThreadPoolExecutor(
            max_workers=index_workers,
            thread_name_prefix="codeforge-index",
        )
        self._chroma_clients: dict[str, Any] = {}
        self._repo_locks: dict[str, threading.Lock] = {}
        self._locks_guard = threading.Lock()

    def submit_index(self, repo: Repo) -> None:
        """异步提交：持久化 job（幂等防重）后由线程池执行（阶段 B 换 RabbitMQ）。"""
        if self._job_store is None:
            # 测试/兼容路径：不启用 job 表时保持原行为
            repo.status = RepoStatus.INDEXING
            repo.error = None
            repo.updated_at = time.time()
            self._repo_store.update(repo)
            self._index_executor.submit(self.index, repo)
            return

        job = IndexJob(
            repo_id=repo.id,
            owner=repo.user_id,
            max_attempts=self._job_max_attempts,
        )
        try:
            job = self._job_store.create(job)
        except DuplicateActiveJobError:
            return
        repo.status = RepoStatus.INDEXING
        repo.error = None
        repo.updated_at = time.time()
        self._repo_store.update(repo)
        if self._dispatcher is not None:
            self._dispatcher(job.id)
        else:
            self._index_executor.submit(self._run_index_job, job.id)

    def run_job(self, job_id: str) -> None:
        """worker 公共入口：等价于 _run_index_job（幂等认领，重复投递安全）。"""
        self._run_index_job(job_id)

    def _run_index_job(self, job_id: str) -> None:
        """认领并执行索引 job：QUEUED → RUNNING，成功 SUCCESS。

        失败策略（L2）：4xx/未知错误视为永久失败立即终态；5xx/429/超时/
        网络错误视为瞬时失败，指数退避重试，超限后 FAILED。
        """
        job = self._job_store.get(job_id) if self._job_store else None
        if job is None or job.status is not JobStatus.QUEUED:
            return
        repo = self._repo_store.get(job.repo_id)
        if repo is None:
            job.status = JobStatus.FAILED
            job.error = f"仓库不存在: {job.repo_id}"
            job.finished_at = time.time()
            job.touch()
            self._job_store.update(job)
            return

        job.status = JobStatus.RUNNING
        job.started_at = time.time()
        job.lease_until = time.time() + 600
        job.touch()
        self._job_store.update(job)

        attempt = 0
        while True:
            attempt += 1
            job.attempts = attempt
            job.error = None
            job.touch()
            self._job_store.update(job)
            try:
                self._index_locked(repo)
                job.status = JobStatus.SUCCESS
                break
            except KnowledgeError as exc:
                job.error = str(exc)
                if attempt >= job.max_attempts or not _is_transient_error(exc):
                    job.status = JobStatus.FAILED
                    break
                # 瞬时失败：指数退避（1s → 2s → 4s …，封顶 8s）后重试
                delay = min(
                    self._retry_backoff * (2 ** (attempt - 1)),
                    _RETRY_BACKOFF_MAX,
                )
                time.sleep(delay)
        job.finished_at = time.time()
        job.lease_until = None
        job.touch()
        self._job_store.update(job)

    def recover_stale_jobs(self) -> int:
        """启动恢复：把 lease 过期的 RUNNING job 重新入队（真相源在 PG）。"""
        if self._job_store is None:
            return 0
        now = time.time()
        recovered = 0
        for job in self._job_store.list_by_status(JobStatus.RUNNING):
            if job.lease_until is not None and job.lease_until < now:
                job.status = JobStatus.QUEUED
                job.lease_until = None
                job.touch()
                self._job_store.update(job)
                # DB 恢复后需要把任务重新投递给 broker，否则 QUEUED 无人消费
                dispatch = (
                    self._dispatcher_cleanup
                    if job.kind == "cleanup"
                    else self._dispatcher
                )
                if dispatch is not None:
                    dispatch(job.id)
                recovered += 1
        return recovered

    def revive_failed_cleanups(self) -> int:
        """FAILED cleanup 延迟复活：基础设施恢复后自动重试（幂等安全）。"""
        if self._job_store is None:
            return 0
        now = time.time()
        revived = 0
        for job in self._job_store.list_by_status(JobStatus.FAILED):
            if job.kind != "cleanup":
                continue
            if job.revives >= _CLEANUP_MAX_REVIVES:
                continue
            if now - job.updated_at < _CLEANUP_REVIVE_DELAY_S:
                continue
            job.status = JobStatus.QUEUED
            job.revives += 1
            job.attempts = 0
            job.error = None
            job.lease_until = None
            job.touch()
            self._job_store.update(job)
            dispatch = self._dispatcher_cleanup or self._dispatcher
            if dispatch is not None:
                dispatch(job.id)
                revived += 1
        return revived

    def reconcile_collections(self) -> int:
        """对账 GC：清理 repos/活跃 cleanup 之外遗留的向量 collection（历史孤儿兜底）。"""
        client = self._qdrant(None)
        if client is None or self._repo_store is None:
            return 0
        try:
            actual = {
                collection.name
                for collection in client.get_collections().collections
            }
        except Exception:  # noqa: BLE001 - Qdrant 不可达时本周期跳过
            logger.warning("对账 GC 无法读取 collection 列表，等待下一周期")
            return 0

        keep = {f"{repo.user_id}_{repo.id}" for repo in self._repo_store.list_all()}
        if self._job_store is not None:
            for status in (JobStatus.QUEUED, JobStatus.RUNNING):
                keep.update(
                    {
                        f"{job.owner}_{job.repo_id}"
                        for job in self._job_store.list_by_status(status)
                        if job.kind == "cleanup"
                    }
                )

        deleted = 0
        for name in sorted(actual - keep):
            try:
                client.delete_collection(name, timeout=10)
                deleted += 1
            except Exception as exc:  # noqa: BLE001 - 单集合失败不中断整轮对账
                status = getattr(exc, "status_code", None)
                response = getattr(exc, "response", None)
                response_status = getattr(response, "status_code", None)
                if status != 404 and response_status != 404:
                    logger.warning("对账 GC 删除 %s 失败: %s", name, exc)
        return deleted

    def maintain_cleanup(self) -> dict:
        """周期维护：复活 FAILED cleanup + 对账删除孤儿 collection。"""
        revived = self.revive_failed_cleanups()
        deleted = self.reconcile_collections()
        return {"revived": revived, "deleted": deleted}

    def run_cleanup_job(self, job_id: str) -> None:
        """清理 job：已删仓库的 qdrant collection + 本地索引目录（幂等、可重试）。"""
        job = self._job_store.get(job_id) if self._job_store else None
        if job is None or job.status is not JobStatus.QUEUED:
            return
        job.status = JobStatus.RUNNING
        job.started_at = time.time()
        job.lease_until = time.time() + 600
        job.touch()
        self._job_store.update(job)

        attempt = 0
        while True:
            attempt += 1
            job.attempts = attempt
            job.error = None
            job.touch()
            self._job_store.update(job)
            try:
                self._cleanup_repo_artifacts(job.owner, job.repo_id)
                job.status = JobStatus.SUCCESS
                break
            except KnowledgeError as exc:
                job.error = str(exc)
                if attempt >= job.max_attempts or not _is_transient_error(exc):
                    job.status = JobStatus.FAILED
                    break
                delay = min(
                    self._retry_backoff * (2 ** (attempt - 1)),
                    _RETRY_BACKOFF_MAX,
                )
                time.sleep(delay)
        job.finished_at = time.time()
        job.lease_until = None
        job.touch()
        self._job_store.update(job)

    def _cleanup_repo_artifacts(self, owner: str, repo_id: str) -> None:
        """删除已解除关联仓库的向量 collection 与本地索引目录（幂等）。"""
        client = self._qdrant(None)
        if client is not None:
            collection = self._collection_name(Repo(user_id=owner, id=repo_id))
            try:
                client.delete_collection(collection, timeout=10)
            except Exception as exc:
                status = getattr(exc, "status_code", None)
                response = getattr(exc, "response", None)
                response_status = getattr(response, "status_code", None)
                if status != 404 and response_status != 404:
                    raise KnowledgeError(
                        f"向量 collection 清理失败: {collection}: {exc}"
                    ) from exc
        repo_dir = self._root / owner / repo_id
        if repo_dir.exists():
            shutil.rmtree(repo_dir)

    def cancel_repo_jobs(self, repo: Repo) -> int:
        """仓库删除联动：取消 QUEUED/RUNNING 任务（历史终态保留作审计）。"""
        if self._job_store is None:
            return 0
        cancelled = 0
        for job in self._job_store.list_by_repo(repo.id):
            if job.status in {JobStatus.QUEUED, JobStatus.RUNNING}:
                if job.kind == "cleanup":
                    continue  # 清理任务应跑完，不被删除仓库时取消
                job.status = JobStatus.CANCELLED
                job.error = "仓库已删除，任务取消"
                job.finished_at = time.time()
                job.touch()
                self._job_store.update(job)
                cancelled += 1
        return cancelled

    def refresh_if_stale(self, repo: Repo) -> str:
        """检测仓库内容相对索引是否过期；过期即投递一次增量索引任务。

        返回 fresh / submitted / indexing / unavailable / unindexed。
        A（提问前懒触发）与 B（beat 周期扫描）共用同一入口；并发重复投递
        由 job 唯一活跃索引（DuplicateActiveJobError）与状态守卫兜住。
        git 仓库走 HEAD diff 快速差分，非 git 仓库退化为全量指纹扫描。
        """
        current = self._repo_store.get(repo.id) or repo
        if current.status is RepoStatus.INDEXING:
            return "indexing"
        if current.status is not RepoStatus.READY:
            return "unavailable"

        repo_root = Path(current.repo_path).expanduser()
        manifest_path = self._manifest_path(current)
        if not repo_root.is_dir():
            return "unavailable"
        if not manifest_path.exists():
            return "unindexed"

        try:
            with ManifestStore(manifest_path) as manifest:
                previous = manifest.snapshot()
                stored_version = manifest.get_meta("store_version")
                stored_backend = manifest.get_meta("vector_backend")
                stored_head = manifest.get_meta("git_head")
        except Exception:  # noqa: BLE001 - manifest 不可读时不阻断检索，留给索引任务自愈
            return "fresh"

        algorithm_changed = stored_version != STORE_VERSION or (
            stored_backend is not None
            and stored_backend != self._vector_store_backend
        )
        detected = detect_changes(repo_root, stored_head)
        if algorithm_changed or not previous:
            current_map: dict[str, str] = {}
        elif detected.mode == "git" and detected.head:
            current_map = dict(previous)
            for rel_path in detected.changed:
                fingerprint = fingerprint_rel_path(repo_root, rel_path)
                if fingerprint is None:
                    current_map.pop(rel_path, None)
                else:
                    current_map[rel_path] = fingerprint
        else:
            current_map = {
                file.rel_path: file.fingerprint
                for file in scan_files(repo_root)
            }

        if current_map == previous and not algorithm_changed:
            return "fresh"
        self.submit_index(current)
        return "submitted"

    def scan_changed_repos(self) -> int:
        """周期扫描：遍历全部 READY 仓库，自动投递内容变更的增量索引任务。"""
        submitted = 0
        for repo in self._repo_store.list_all():
            if repo.status is not RepoStatus.READY:
                continue
            if self.refresh_if_stale(repo) == "submitted":
                submitted += 1
        return submitted

    def index(self, repo: Repo) -> dict:
        """同步执行一次增量索引；供调度器与测试直接调用。"""
        lock = self._repo_lock(repo)
        with lock:
            return self._index_locked(repo)

    def _index_locked(self, repo: Repo) -> dict:
        self._set_status(repo, RepoStatus.INDEXING, None)
        repo_dir = self._repo_dir(repo)
        try:
            repo_root = Path(repo.repo_path).expanduser()
            if not repo_root.is_dir():
                raise FileNotFoundError(f"仓库目录不存在或不可访问: {repo.repo_path}")

            repo_dir.mkdir(parents=True, exist_ok=True)
            manifest_path = self._manifest_path(repo)
            manifest_existed = manifest_path.exists()
            bm25_path = self._bm25_path(repo)
            symbols_path = self._symbols_path(repo)

            with ManifestStore(manifest_path) as manifest:
                manifest.ensure_version()
                algorithm_changed = (
                    manifest.get_meta("store_version") != STORE_VERSION
                    or (
                        manifest.get_meta("vector_backend") is not None
                        and manifest.get_meta("vector_backend")
                        != self._vector_store_backend
                    )
                )
                previous = {} if algorithm_changed else manifest.snapshot()
                new_git_head: str | None = None
                with (
                    Bm25KeywordStore(bm25_path) as keyword_store,
                    SymbolStore(symbols_path) as symbol_store,
                ):
                    vector_store = self._vector_store(repo)

                    if not manifest_existed or algorithm_changed:
                        # 旧版/算法变更：清空存储后等价一次迁移式全量重建（chunk 布局必须重算）
                        stored_paths = sorted(
                            keyword_store.list_paths() | vector_store.list_paths()
                        )
                        if stored_paths:
                            keyword_store.delete_paths(stored_paths)
                            vector_store.delete_paths(stored_paths)
                        symbol_store.clear()
                        manifest.clear_file_chunks()
                    else:
                        self._reconcile_orphans(
                            keyword_store,
                            vector_store,
                            set(previous),
                            symbol_store,
                        )

                    # 变更检测：git 仓库用拉取式 diff（含未提交/未跟踪），否则全扫指纹
                    git_hint: list[str] | None = None
                    if manifest_existed and not algorithm_changed:
                        detected = detect_changes(
                            repo_root, manifest.get_meta("git_head")
                        )
                        if detected.mode == "git" and detected.head:
                            git_hint = detected.changed
                            new_git_head = detected.head
                    if git_hint is None:
                        current = {
                            file.rel_path: file.fingerprint
                            for file in scan_files(repo_root)
                        }
                    else:
                        current = dict(previous)
                        for rel_path in git_hint:
                            fingerprint = fingerprint_rel_path(repo_root, rel_path)
                            if fingerprint is None:
                                current.pop(rel_path, None)
                            else:
                                current[rel_path] = fingerprint
                    if new_git_head is None:
                        # 首次/迁移式全量重建也要记录 HEAD，供下次 commit diff 使用
                        detected = detect_changes(repo_root, None)
                        if detected.mode == "git" and detected.head:
                            new_git_head = detected.head

                    removed = [path for path in previous if path not in current]
                    unchanged = [
                        path
                        for path, fingerprint in previous.items()
                        if path in current and fingerprint == current[path]
                    ]
                    changed = [
                        path
                        for path, fingerprint in current.items()
                        if path not in previous or previous[path] != fingerprint
                    ]
                    added = [path for path in changed if path not in previous]
                    updated = [path for path in changed if path in previous]

                    if removed:
                        keyword_store.delete_paths(removed)
                        vector_store.delete_paths(removed)
                        symbol_store.delete_paths(removed)
                        for path in removed:
                            manifest.remove_file(path)

                    errors: list[dict] = []
                    per_file: dict[str, list[dict]] = {}
                    first_error: BaseException | None = None
                    if changed:
                        for rel_path in changed:
                            try:
                                chunks = chunk_rel_path(repo_root, rel_path)
                                per_file[rel_path] = chunks
                            except Exception as exc:  # noqa: BLE001 - 单文件失败不拖垮整仓
                                errors.append({"rel_path": rel_path, "error": str(exc)})

                        # 块级复用：内容/ID 未变的块跳过 embedding，只刷新行号元数据
                        plan: dict[str, dict] = {}
                        embed_candidates: list[dict] = []
                        for rel_path, chunks in per_file.items():
                            old_by_id = {
                                row["chunk_id"]: row
                                for row in manifest.chunk_rows(rel_path)
                            }
                            reused: list[dict] = []
                            for chunk in chunks:
                                previous_chunk = old_by_id.get(chunk["chunk_id"])
                                if (
                                    previous_chunk is not None
                                    and previous_chunk["content_hash"]
                                    == chunk["content_hash"]
                                ):
                                    reused.append(chunk)
                                else:
                                    embed_candidates.append(chunk)
                            plan[rel_path] = {
                                "chunks": chunks,
                                "reused": reused,
                                "old_by_id": old_by_id,
                            }
                        if embed_candidates:
                            embeddings = self._embedding.embed_texts(
                                [chunk["text"] for chunk in embed_candidates]
                            )
                            for chunk, vector in zip(embed_candidates, embeddings):
                                chunk["embedding"] = vector

                        for rel_path, item in plan.items():
                            try:
                                chunks = item["chunks"]
                                reused = item["reused"]
                                old_by_id = item["old_by_id"]
                                reused_ids = {chunk["chunk_id"] for chunk in reused}
                                obsolete = [
                                    chunk_id
                                    for chunk_id in old_by_id
                                    if chunk_id not in reused_ids
                                ]
                                new_chunks = [
                                    chunk
                                    for chunk in chunks
                                    if chunk["chunk_id"] not in reused_ids
                                ]
                                # 幂等写入：新块也先删一次，崩溃残留不会导致主键冲突
                                to_delete = obsolete + [
                                    chunk["chunk_id"] for chunk in new_chunks
                                ]
                                keyword_store.delete_chunk_ids(to_delete)
                                vector_store.delete_chunk_ids(to_delete)
                                if new_chunks:
                                    keyword_store.save_chunks(new_chunks)
                                    vector_store.save_chunks(new_chunks)
                                for chunk in reused:
                                    keyword_store.update_chunk_meta(
                                        chunk["chunk_id"],
                                        chunk["start_line"],
                                        chunk["end_line"],
                                    )
                                if reused:
                                    vector_store.update_metadata(
                                        [chunk["chunk_id"] for chunk in reused],
                                        [
                                            {
                                                "rel_path": chunk["rel_path"],
                                                "start_line": chunk["start_line"],
                                                "end_line": chunk["end_line"],
                                            }
                                            for chunk in reused
                                        ],
                                    )
                                manifest.replace_file_chunks(rel_path, chunks)
                                manifest.upsert_file(
                                    rel_path, current[rel_path], len(chunks)
                                )
                                # 符号表与 chunk 同步维护（不改变 chunk 布局，故不升
                                # store_version；缺失时由下方回填补齐）
                                text = read_text_file(repo_root / rel_path)
                                symbol_store.replace_file(
                                    rel_path,
                                    extract_symbols(rel_path, text or ""),
                                )
                            except Exception as exc:  # noqa: BLE001 - 单文件失败，下一轮自愈
                                errors.append({"rel_path": rel_path, "error": str(exc)})
                                if first_error is None:
                                    first_error = exc

                    # 回填：符号库缺失或为空（升级 / 手工删除）时按已索引文件重建一次，
                    # 只读文件 + AST 解析，不触发 embedding
                    if current and symbol_store.counts()[1] == 0:
                        for rel_path in sorted(current):
                            self._backfill_symbols(repo_root, rel_path, symbol_store)

                    _, chunks = keyword_store.counts()
                    symbol_files, symbols = symbol_store.counts()
                    manifest.set_meta("indexed_at", str(time.time()))
                    manifest.set_meta("store_version", STORE_VERSION)
                    manifest.set_meta(
                        "vector_backend", self._vector_store_backend
                    )
                    if new_git_head:
                        manifest.set_meta("git_head", new_git_head)
                    stats = {
                        "files": len(current),
                        "chunks": chunks,
                        "symbols": symbols,
                        "symbol_files": symbol_files,
                        "added": len(added),
                        "updated": len(updated),
                        "removed": len(removed),
                        "unchanged": len(unchanged),
                        "errors": errors,
                    }
                    if errors and first_error is not None:
                        raise KnowledgeError(
                            f"{len(errors)} 个文件索引失败（写入层）: "
                            f"{errors[0]['error']}"
                        ) from first_error

            repo.file_count = len(current)
            self._set_status(repo, RepoStatus.READY, None)
            return stats
        except Exception as exc:
            self._set_status(repo, RepoStatus.FAILED, str(exc))
            raise KnowledgeError(f"仓库索引失败: {exc}") from exc

    def find_symbols(self, repo: Repo, name: str, limit: int = 10) -> list[dict]:
        """按符号名精确 / 前缀查找定义位置（精确定位，不走向量检索）。

        代码场景的定位不该靠相似度：标识符是离散且唯一的。返回定义位置与行范围，
        供 plan / build 作为"改动点"线索；符号库不存在或损坏时返回空列表。
        """
        symbols_path = self._symbols_path(repo)
        if not symbols_path.exists():
            return []
        try:
            with SymbolStore(symbols_path) as symbol_store:
                return symbol_store.lookup(name, limit=limit)
        except Exception:  # noqa: BLE001 - 符号库损坏不阻断调用方
            return []

    def search(
        self,
        repo: Repo,
        query: str,
        top_k: int = 5,
        use_rerank: bool = True,
        rerank_query: str | None = None,
    ) -> list[dict]:
        """混合召回（Chroma 稠密 + BM25）→ RRF 融合 → 可选 Rerank 精排。

        rerank_query：精排打分使用的 query，默认与召回 query 相同；查询理解
        实验（改写召回 + 原 query 精排对照）可传不同文本。
        """
        repo_dir = self._repo_dir(repo)
        if not repo_dir.is_dir() or not self._bm25_path(repo).exists():
            raise RepoNotIndexedError("该仓库尚未建立索引，请先调用索引接口")
        fingerprint = str(repo.updated_at)
        cacheable = (
            self._evidence_cache is not None
            and use_rerank
        )
        if cacheable:
            cached = self._evidence_cache.lookup(
                repo.user_id,
                repo.id,
                query,
                fingerprint=fingerprint,
            )
            if cached:
                return cached
        # 懒触发（方案 A）：提问前检查内容变化，过期则自动投递增量索引
        self.refresh_if_stale(repo)
        fingerprint = str(
            (self._repo_store.get(repo.id) or repo).updated_at
        )

        query_vector = self._embedding.embed_query(query)
        if cacheable:
            cached = self._evidence_cache.lookup(
                repo.user_id,
                repo.id,
                query,
                fingerprint=fingerprint,
                query_vector=query_vector,
            )
            if cached:
                return cached
        tokens = tokenize_text(query)
        with Bm25KeywordStore(self._bm25_path(repo)) as keyword_store:
            records = keyword_store.records()
            keyword = keyword_store.search(tokens, _RECALL_K)
        try:
            dense = self._vector_store(repo).search(
                query_vector, _RECALL_K
            )
        except Exception:  # noqa: BLE001
            # 向量通道故障降级：关键词检索仍可用，不阻断问答
            dense = []
        hits = merge_hybrid(dense, keyword, records)

        if self._reranker is None or not use_rerank:
            result = [self._hit_to_dict(hit) for hit in hits[:top_k]]
            if cacheable:
                self._cache_evidence(
                    repo, query, fingerprint, query_vector, result
                )
            return result

        ranked = self._reranker.rerank(
            rerank_query or query,
            [hit.text for hit in hits],
            top_n=top_k,
        )
        result: list[dict] = []
        for item in ranked:
            base = hits[item.index]
            result.append(
                self._hit_to_dict(
                    base, override_score=item.score, rerank_score=item.score
                )
            )
        if cacheable:
            self._cache_evidence(repo, query, fingerprint, query_vector, result)
        return result

    def _cache_evidence(
        self,
        repo: Repo,
        query: str,
        fingerprint: str,
        query_vector: list[float],
        hits: list[dict],
    ) -> None:
        if self._evidence_cache is None or not hits:
            return
        try:
            self._evidence_cache.put(
                repo.user_id,
                repo.id,
                query,
                fingerprint=fingerprint,
                query_vector=query_vector,
                hits=hits,
            )
        except Exception:  # noqa: BLE001, S110 - 缓存失败不影响检索
            pass

    def delete_index(self, repo: Repo) -> None:
        """删除仓库索引（Chroma 数据 + BM25 + manifest），与仓库删除联动。"""
        self._forget_chroma_client(repo)
        if self._vector_store_backend == "qdrant" and self._qdrant(repo) is not None:
            try:
                self._qdrant(repo).delete_collection(
                    self._collection_name(repo), timeout=10
                )
            except Exception:  # noqa: BLE001, S110 - collection 不存在视为已清理
                pass
        repo_dir = self._repo_dir(repo)
        if repo_dir.exists():
            shutil.rmtree(repo_dir)

    def close(self) -> None:
        """释放全部 Chroma client 并关闭索引线程池（进程/临时目录清理用）。"""
        with self._locks_guard:
            keys = list(self._chroma_clients)
        for key in keys:
            client = self._chroma_clients.pop(key, None)
            if client is not None:
                client.close()
        qdrant = self._qdrant_client
        if qdrant is not None:
            qdrant.close()
        self._index_executor.shutdown(wait=False)

    def _backfill_symbols(
        self,
        repo_root: Path,
        rel_path: str,
        symbol_store: SymbolStore,
    ) -> None:
        """回填单个文件的符号；失败只记日志（下次索引自愈）。"""
        try:
            text = read_text_file(repo_root / rel_path)
            symbol_store.replace_file(
                rel_path, extract_symbols(rel_path, text or "")
            )
        except Exception as exc:  # noqa: BLE001 - 回填失败不阻断索引
            logger.warning("符号回填失败 %s: %s", rel_path, exc)

    def _reconcile_orphans(
        self,
        keyword_store: Bm25KeywordStore,
        vector_store: Any,
        manifest_paths: set[str],
        symbol_store: SymbolStore | None = None,
    ) -> None:
        """对账：清理 manifest 之外的存储残留（崩溃自愈的最后一道保险）。"""
        stored_paths = keyword_store.list_paths() | vector_store.list_paths()
        if symbol_store is not None:
            stored_paths |= symbol_store.list_paths()
        orphans = sorted(stored_paths - manifest_paths)
        if orphans:
            keyword_store.delete_paths(orphans)
            vector_store.delete_paths(orphans)
            if symbol_store is not None:
                symbol_store.delete_paths(orphans)

    def _collection_name(self, repo: Repo) -> str:
        return f"{repo.user_id}_{repo.id}"

    def _vector_store(self, repo: Repo) -> Any:
        if self._vector_store_backend == "qdrant":
            from backend.knowledge.indexing.qdrant_store import QdrantVectorStore

            return QdrantVectorStore(
                self._qdrant(repo),
                collection_name=self._collection_name(repo),
            )
        return ChromaVectorStore(self._chroma_client(repo))

    def _qdrant(self, repo: Repo) -> Any:
        del repo  # collection 命名已含 user/repo，客户端全局共享
        if self._qdrant_client is None and self._qdrant_url:
            from qdrant_client import QdrantClient

            self._qdrant_client = QdrantClient(
                url=self._qdrant_url,
                api_key=self._qdrant_api_key,
            )
        return self._qdrant_client

    def _repo_lock(self, repo: Repo) -> threading.Lock:
        key = f"{repo.user_id}:{repo.id}"
        with self._locks_guard:
            lock = self._repo_locks.get(key)
            if lock is None:
                lock = threading.Lock()
                self._repo_locks[key] = lock
            return lock

    def _repo_dir(self, repo: Repo) -> Path:
        return self._root / repo.user_id / repo.id

    def _bm25_path(self, repo: Repo) -> Path:
        return self._repo_dir(repo) / "bm25.sqlite"

    def _manifest_path(self, repo: Repo) -> Path:
        return self._repo_dir(repo) / "manifest.sqlite"

    def _symbols_path(self, repo: Repo) -> Path:
        return self._repo_dir(repo) / "symbols.sqlite"

    def _vector_dir(self, repo: Repo) -> Path:
        return self._repo_dir(repo) / "vector"

    def _client_key(self, repo: Repo) -> str:
        return f"{repo.user_id}:{repo.id}"

    def _chroma_client(self, repo: Repo) -> Any:
        from chromadb import PersistentClient

        key = self._client_key(repo)
        client = self._chroma_clients.get(key)
        if client is None:
            client = PersistentClient(path=str(self._vector_dir(repo)))
            self._chroma_clients[key] = client
        return client

    def _forget_chroma_client(self, repo: Repo) -> None:
        client = self._chroma_clients.pop(self._client_key(repo), None)
        if client is not None:
            client.close()

    def _set_status(self, repo: Repo, status: RepoStatus, error: str | None) -> None:
        repo.status = status
        repo.error = error
        repo.updated_at = time.time()
        self._repo_store.update(repo)

    @staticmethod
    def _hit_to_dict(
        hit,
        override_score: float | None = None,
        rerank_score: float | None = None,
    ) -> dict:
        return {
            "chunk_id": hit.chunk_id,
            "rel_path": hit.rel_path,
            "start_line": hit.start_line,
            "end_line": hit.end_line,
            "text": hit.text,
            "score": round(override_score, 6) if override_score is not None else hit.score,
            "dense_score": hit.dense_score,
            "keyword_score": hit.keyword_score,
            "rerank_score": rerank_score,
        }


__all__ = ["KnowledgeError", "KnowledgeService", "RepoNotIndexedError"]
