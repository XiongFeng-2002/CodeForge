"""FastAPI 应用：会话 / 任务 / SSE 事件流 / 健康检查。

入口链路：FastAPI -> 意图路由 -> Supervisor（backend.agents.supervisor）。
"""

from __future__ import annotations

import json
import logging
import queue
import time
from collections.abc import Callable
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

from fastapi import Depends, FastAPI, Header, HTTPException
from fastapi.responses import FileResponse, JSONResponse, Response, StreamingResponse
from starlette.concurrency import run_in_threadpool

logger = logging.getLogger("codeforge.api")

from backend.agents.intent import AGENT_NAMES, RuleIntentRouter
from backend.agents.stubs import real_agents
from backend.agents.supervisor import build_supervisor
from backend.api.runner import TERMINAL_EVENTS, TaskRunner
from backend.config import get_settings
from backend.db.checkpointer import create_checkpointer
from backend.db.conversation_store import ConversationStore
from backend.db.sql_store import SqlAlchemyConversationStore, SqlAlchemyTaskStore
from backend.db.store import TaskEventBus, TaskStore
from backend.harness.conversation import (
    Conversation,
    conversation_intent,
    is_resume_reply,
    resolve_reference,
)
from backend.harness.task import Task, TaskStatus, TaskType
from backend.knowledge.embedding import create_embedding_provider
from backend.knowledge.evidence_cache import RedisEvidenceCache
from backend.knowledge.ingestion.scanner import iter_source_files
from backend.knowledge.job import IndexJob, JobStatus
from backend.knowledge.job_store import DuplicateActiveJobError, SqlAlchemyJobStore
from backend.knowledge.repo import Repo, RepoStatus
from backend.knowledge.repo_store import RepoStore, SqlAlchemyRepoStore
from backend.knowledge.retrieval.rerank import create_reranker
from backend.knowledge.service import KnowledgeError, KnowledgeService, RepoNotIndexedError
from backend.memory.entry import MemoryKind
from backend.memory.extract import llm_extract
from backend.memory.service import MemoryService
from backend.memory.store import SqlAlchemyMemoryStore
from backend.memory.vector_index import create_memory_indexer
from backend.sandbox.base import sandbox_backend
from backend.sandbox.factory import create_sandbox
from backend.schemas.conversation import (
    ConversationBinding,
    ConversationCreate,
    ConversationRename,
)
from backend.schemas.memory import MemoryEntryCreate
from backend.schemas.repo import RepoCreate, RepoSearchRequest
from backend.schemas.task import ResumeRequest, TaskCreate
from backend.search.web import create_web_search
from backend.workspace.delivery import DeliveryService
from backend.workspace.maintenance import TaskWorkspaceReaper
from backend.workspace.manager import WorkspaceManager

_AGENT_TO_TYPE = {
    "build": TaskType.BUILD,
    "verify": TaskType.VERIFY,
    "assistant": TaskType.ASSISTANT,
}


def _resolve_task_type(message: str, hint: str | None, router: Any) -> TaskType:
    if hint:
        normalized = str(hint).strip().lower()
        if normalized in AGENT_NAMES:
            return _AGENT_TO_TYPE[normalized]
    return _AGENT_TO_TYPE[router.route(message)]


def _sse_event(event: dict) -> str:
    return f"event: {event['type']}\ndata: {json.dumps(event, ensure_ascii=False)}\n\n"


def _current_user(x_user_id: str | None = Header(default=None)) -> str:
    """最小鉴权：原型期从请求头取 user_id，缺省 anonymous。"""
    return (x_user_id or "anonymous").strip() or "anonymous"


def create_app(
    store: TaskStore | None = None,
    bus: TaskEventBus | None = None,
    conversation_store: ConversationStore | None = None,
    repo_store: RepoStore | None = None,
    database_url: str | None = None,
    supervisor_factory: Callable[[], Any] | None = None,
    checkpointer: Any | None = None,
    knowledge_service: KnowledgeService | None = None,
    memory_service: MemoryService | None = None,
    digest_async: bool | None = None,
    digest_dispatcher: Callable[[str], None] | None = None,
) -> FastAPI:
    settings = get_settings()
    digest_async_enabled = (
        settings.knowledge_broker_enabled
        if digest_async is None
        else digest_async
    )
    database_url = database_url or settings.database_url
    store = store or SqlAlchemyTaskStore(database_url)
    bus = bus or TaskEventBus()
    conversation_store = conversation_store or SqlAlchemyConversationStore(database_url)
    repo_store_injected = repo_store is not None
    repo_store = repo_store or SqlAlchemyRepoStore(database_url)
    # MCP Server（挂载到 /mcp，lifespan 常驻会话管理器）
    mcp_server: Any | None = None
    mcp_asgi: Any | None = None
    if settings.mcp.enabled:
        from backend.mcp.server import build_mcp_http_app

        mcp_server, mcp_asgi = build_mcp_http_app(repo_store)
    if knowledge_service is None:
        index_dispatcher = None
        cleanup_dispatcher = None
        evidence_cache = None
        if (
            not repo_store_injected
            and settings.rag.provider != "mock"
            and settings.redis_url
        ):
            evidence_cache = RedisEvidenceCache(settings.redis_url)
        if settings.knowledge_broker_enabled:
            from backend.jobs.celery_app import celery_app

            index_dispatcher = lambda job_id: celery_app.send_task(
                "codeforge.index_repo",
                args=[job_id],
                queue="codeforge.index",
            )
            cleanup_dispatcher = lambda job_id: celery_app.send_task(
                "codeforge.cleanup_repo",
                args=[job_id],
                queue="codeforge.index",
            )
        knowledge_service = KnowledgeService(
            repo_store=repo_store,
            embedding=create_embedding_provider(),
            reranker=create_reranker(),
            knowledge_root=settings.knowledge_root,
            auto_index_on_register=settings.knowledge_auto_index,
            vector_store_backend=settings.rag.vector_store,
            qdrant_url=settings.rag.qdrant_url,
            qdrant_api_key=settings.rag.qdrant_api_key,
            job_store=SqlAlchemyJobStore(database_url)
            if not repo_store_injected
            else None,
            dispatcher=index_dispatcher,
            dispatcher_cleanup=cleanup_dispatcher,
            evidence_cache=evidence_cache,
        )
    if memory_service is None and not repo_store_injected:
        memory_service = MemoryService(
            SqlAlchemyMemoryStore(database_url),
            repo_store=repo_store,
            extract=llm_extract,
            indexer=create_memory_indexer(settings),
        )
    if checkpointer is None and supervisor_factory is None:
        checkpointer = create_checkpointer(database_url)
    if supervisor_factory is None:
        workspace = WorkspaceManager(settings.workspace_root)
        web_search = create_web_search(settings.search)
        sandbox = create_sandbox(
            settings.sandbox.mode,
            settings.sandbox.image,
            memory_mb=settings.sandbox.memory_mb,
            cpus=settings.sandbox.cpus,
            network_disabled=settings.sandbox.network_disabled,
        )

        def _emit(task_id: str, event_type: str, payload: dict) -> None:
            """Worker 实时事件（如 assistant token 流）：只推 bus，不落库。"""
            bus.publish(task_id, {"type": event_type, "payload": payload, "seq": 0})

        supervisor_factory = lambda: build_supervisor(
            agents=real_agents(
                workspace,
                sandbox,
                knowledge_service=knowledge_service,
                repo_store=repo_store,
                memory_service=memory_service,
                emit=_emit,
                task_store=store,
                web_search=web_search,
            ),
            router=RuleIntentRouter(),
            max_handoffs=settings.task.max_handoffs,
            checkpointer=checkpointer,
            delivery=DeliveryService(settings.workspace_root),
        )
    else:
        sandbox = None
    router = RuleIntentRouter()
    runner = TaskRunner(
        store,
        bus,
        supervisor_factory,
        max_handoffs=settings.task.max_handoffs,
        recursion_limit=settings.task.recursion_limit,
        memory_service=memory_service,
    )

    @asynccontextmanager
    async def _startup(_app: FastAPI):
        """服务重启：RUNNING 任务从 checkpoint 续跑；WAITING_HUMAN 保持挂起等用户。"""
        for task in store.list():
            if task.status is TaskStatus.RUNNING:
                runner.recover(task)
        # 索引 job 恢复：lease 过期的 RUNNING 任务重新入队
        if knowledge_service is not None and hasattr(
            knowledge_service, "recover_stale_jobs"
        ):
            knowledge_service.recover_stale_jobs()
        # 回收崩溃残留的沙箱容器（docker-py 标签过滤）
        if sandbox is not None and hasattr(sandbox, "cleanup_orphans"):
            sandbox.cleanup_orphans()
        # 回收残留任务工作区：失败任务过保留期、等待交付确认超时（缓存目录语义）
        try:
            reaped = TaskWorkspaceReaper(
                store,
                WorkspaceManager(settings.workspace_root),
                failed_ttl_seconds=settings.workspace_failed_ttl_seconds,
                pending_ttl_seconds=settings.workspace_pending_ttl_seconds,
            ).reap()
            if reaped.total:
                logger.info(
                    "启动回收: 失败任务 %s、挂起超时 %s",
                    reaped.failed_cleaned,
                    reaped.pending_expired,
                )
        except Exception:
            logger.exception("启动回收任务工作区失败")
        yield

    @asynccontextmanager
    async def _lifespan(_app: FastAPI):
        """应用生命周期：MCP 会话管理器常驻 + 服务重启恢复逻辑。"""
        if mcp_server is None:
            async with _startup(_app):
                yield
            return
        async with mcp_server.session_manager.run(), _startup(_app):
            yield

    # servers 让 OpenAPI 自带服务地址：Apifox/Swagger 导入后无需手动配环境
    api_settings = settings.api
    app = FastAPI(
        title="CodeForge",
        version="0.1.0",
        lifespan=_lifespan,
        servers=[{"url": f"http://{api_settings.host}:{api_settings.port}"}],
    )

    def _create_and_start_task(
        payload: TaskCreate,
        *,
        user_id: str,
        conversation_id: str | None = None,
        referenced_task_id: str | None = None,
    ) -> Task:
        task_type = _resolve_task_type(payload.message, payload.task_type_hint, router)
        task = Task(
            type=task_type,
            user_id=user_id,
            conversation_id=conversation_id,
            referenced_task_id=referenced_task_id,
            request={
                "message": payload.message,
                "repo_path": payload.repo_path,
                "task_type_hint": payload.task_type_hint,
                "metadata": payload.metadata,
                "conversation_id": conversation_id,
                "referenced_task_id": referenced_task_id,
            },
        )
        store.create(task)
        event = task.append_event("task_created", {"task_id": task.id})
        bus.publish(task.id, {"type": event.type, "payload": event.payload, "seq": event.seq})
        runner.start(task)
        return task

    @app.get("/health")
    def health() -> dict:
        return {"status": "ok"}

    @app.get("/healthz")
    def healthz() -> dict:
        """就绪探针：DB / 向量库连通性（任一失败返回 503）。"""
        from sqlalchemy import text

        from backend.db.sql_store import _make_session_factory

        components: dict[str, str] = {}
        try:
            with _make_session_factory(database_url)() as session:
                session.execute(text("SELECT 1"))
            components["database"] = "ok"
        except Exception as exc:  # noqa: BLE001
            components["database"] = f"error: {exc}"

        rag = settings.rag
        if rag.qdrant_url:
            import httpx

            try:
                response = httpx.get(f"{rag.qdrant_url}/healthz", timeout=2)
                components["vector"] = (
                    "ok" if response.status_code == 200 else f"http {response.status_code}"
                )
            except Exception as exc:  # noqa: BLE001
                components["vector"] = f"error: {exc}"

        if components.get("database") != "ok":
            raise HTTPException(status_code=503, detail=components)
        # 沙箱状态显式上报：避免"以为在隔离验证、实际跑在本地"
        if sandbox is None:
            sandbox_info = {
                "mode": settings.sandbox.mode,
                "backend": "unknown",
                "isolated": False,
            }
        else:
            backend = sandbox_backend(sandbox)
            sandbox_info = {
                "mode": settings.sandbox.mode,
                "backend": backend,
                "isolated": backend == "docker",
            }
        components["sandbox"] = (
            sandbox_info["backend"]
            if sandbox_info["isolated"]
            else f"{sandbox_info['backend']}（未隔离）"
        )
        return {
            "status": "ok",
            "components": components,
            "sandbox": sandbox_info,
        }

    @app.get("/metrics")
    def metrics() -> Response:
        """Prometheus 文本指标（任务/LLM/事件聚合，按需扩展）。"""
        tasks = store.list()
        type_status: dict[tuple[str, str], int] = {}
        durations: list[float] = []
        llm_calls = 0
        llm_prompt_tokens = 0
        llm_completion_tokens = 0
        memory_writes = 0
        retry_searches = 0
        rrf_fallbacks = 0
        for task in tasks:
            key = (task.type.value, task.status.value)
            type_status[key] = type_status.get(key, 0) + 1
            if task.updated_at > task.created_at:
                durations.append(task.updated_at - task.created_at)
            for event in task.events:
                if event.type == "llm_call":
                    llm_calls += 1
                    payload = event.payload or {}
                    llm_prompt_tokens += int(payload.get("prompt_tokens", 0))
                    llm_completion_tokens += int(
                        payload.get("completion_tokens", 0)
                    )
                elif event.type == "memory_written":
                    memory_writes += 1
                elif event.type == "assistant_retry_search":
                    retry_searches += 1
                elif event.type == "assistant_rrf_fallback":
                    rrf_fallbacks += 1

        lines = ["# HELP codeforge_tasks_total 任务数（按 type/status）"]
        lines.append("# TYPE codeforge_tasks_total counter")
        for (task_type, status), count in sorted(type_status.items()):
            lines.append(
                f'codeforge_tasks_total{{type="{task_type}",status="{status}"}} {count}'
            )
        if durations:
            durations.sort()
            average = sum(durations) / len(durations)
            p95 = durations[int(len(durations) * 0.95) - 1]
            lines.append("# HELP codeforge_task_duration_seconds 任务耗时")
            lines.append("# TYPE codeforge_task_duration_seconds summary")
            lines.append(
                f"codeforge_task_duration_seconds_sum {sum(durations)}"
            )
            lines.append(
                f"codeforge_task_duration_seconds_count {len(durations)}"
            )
            lines.append(
                f"codeforge_task_duration_seconds{{quantile=\"0.5\"}} "
                f"{durations[len(durations) // 2]}"
            )
            lines.append(
                f"codeforge_task_duration_seconds{{quantile=\"0.95\"}} {p95}"
            )
            lines.append(
                f"codeforge_task_duration_seconds_average {average}"
            )
        lines.append("# HELP codeforge_llm_calls_total LLM 调用数")
        lines.append("# TYPE codeforge_llm_calls_total counter")
        lines.append(f"codeforge_llm_calls_total {llm_calls}")
        lines.append("codeforge_llm_prompt_tokens_total "
                     f"{llm_prompt_tokens}")
        lines.append("codeforge_llm_completion_tokens_total "
                     f"{llm_completion_tokens}")
        lines.append("codeforge_memory_writes_total "
                     f"{memory_writes}")
        lines.append("codeforge_assistant_retry_searches_total "
                     f"{retry_searches}")
        lines.append("codeforge_assistant_rrf_fallbacks_total "
                     f"{rrf_fallbacks}")
        backend = sandbox_backend(sandbox) if sandbox is not None else "unknown"
        lines.append("# HELP codeforge_sandbox_isolated 代码验证是否跑在独立容器沙箱（1=是）")
        lines.append("# TYPE codeforge_sandbox_isolated gauge")
        lines.append(
            f'codeforge_sandbox_isolated{{mode="{settings.sandbox.mode}",'
            f'backend="{backend}"}} {1 if backend == "docker" else 0}'
        )
        job_store = getattr(knowledge_service, "_job_store", None)
        if job_store is not None:
            job_counts: dict[tuple[str, str], int] = {}
            for status in (
                JobStatus.QUEUED,
                JobStatus.RUNNING,
                JobStatus.SUCCESS,
                JobStatus.FAILED,
                JobStatus.CANCELLED,
            ):
                for job in job_store.list_by_status(status):
                    key = (job.kind, status.value)
                    job_counts[key] = job_counts.get(key, 0) + 1
            lines.append("# HELP codeforge_index_jobs_total 后台 job（kind/status）")
            lines.append("# TYPE codeforge_index_jobs_total counter")
            for (kind, status), count in sorted(job_counts.items()):
                lines.append(
                    f'codeforge_index_jobs_total{{kind="{kind}",status="{status}"}} '
                    f"{count}"
                )
        evidence_cache = getattr(knowledge_service, "_evidence_cache", None)
        if evidence_cache is not None:
            cache_stats = evidence_cache.stats()
            lines.append("# HELP codeforge_evidence_cache 检索证据缓存")
            lines.append("# TYPE codeforge_evidence_cache counter")
            lines.append(f"codeforge_evidence_cache_hits_total {cache_stats.get('hits', 0)}")
            lines.append(
                f"codeforge_evidence_cache_misses_total {cache_stats.get('misses', 0)}"
            )
            lines.append(
                "codeforge_evidence_cache_entries "
                f"{cache_stats.get('entries', 0)}"
            )
        return Response(
            content="\n".join(lines) + "\n",
            media_type="text/plain; version=0.0.4",
        )

    @app.post("/api/tasks", status_code=201)
    def create_task(payload: TaskCreate, user_id: str = Depends(_current_user)) -> dict:
        task = _create_and_start_task(payload, user_id=user_id)
        return task.to_dict()

    @app.post("/api/tasks/{task_id}/resume")
    def resume_task(
        task_id: str,
        payload: ResumeRequest,
        user_id: str = Depends(_current_user),
    ) -> dict:
        """交付交互恢复：向 WAITING_HUMAN 任务提交用户回复，从中断点继续。"""
        task = store.get(task_id)
        if task is None:
            raise HTTPException(status_code=404, detail="任务不存在")
        if task.user_id != user_id:
            raise HTTPException(status_code=403, detail="无权访问该任务")
        if task.status is not TaskStatus.WAITING_HUMAN:
            raise HTTPException(status_code=409, detail="任务不在等待用户输入状态")
        runner.recover(task, resume_value=payload.reply)
        return task.to_dict()

    @app.post("/api/conversations", status_code=201)
    def create_conversation(
        payload: ConversationCreate,
        user_id: str = Depends(_current_user),
    ) -> dict:
        repo_path = (payload.repo_path or "").strip() or None
        if repo_path is not None and repo_store.find_by_path(user_id, repo_path) is None:
            raise HTTPException(
                status_code=400,
                detail="仓库不存在或不属于当前用户，无法绑定会话",
            )
        conversation = Conversation(
            user_id=user_id,
            title=payload.title,
            repo_path=repo_path,
        )
        conversation_store.create(conversation)
        return conversation.to_dict()

    @app.get("/api/conversations")
    def list_conversations(
        user_id: str = Depends(_current_user),
    ) -> list[dict]:
        """会话列表（完整会话模型）：按活跃时间倒序，带预览与任务数。"""
        conversations = [
            conversation
            for conversation in conversation_store.list(user_id)
            if conversation.archived_at is None
        ]
        tasks_by_conversation: dict[str, list] = {}
        for task in store.list():
            if task.user_id != user_id or not task.conversation_id:
                continue
            tasks_by_conversation.setdefault(task.conversation_id, []).append(task)

        rows: list[dict] = []
        for conversation in conversations:
            tasks = sorted(
                tasks_by_conversation.get(conversation.id, []),
                key=lambda task: task.created_at,
            )
            last_task = tasks[-1] if tasks else None
            row = conversation.to_dict()
            row["task_count"] = len(tasks)
            row["preview"] = (
                str(last_task.request.get("message") or "")[:80] if last_task else None
            )
            row["updated_at"] = (
                last_task.updated_at if last_task else conversation.created_at
            )
            rows.append(row)
        rows.sort(key=lambda row: row["updated_at"], reverse=True)
        return rows

    @app.post("/api/conversations/{conversation_id}/rename")
    def rename_conversation(
        conversation_id: str,
        payload: ConversationRename,
        user_id: str = Depends(_current_user),
    ) -> dict:
        conversation = conversation_store.get(conversation_id)
        if conversation is None:
            raise HTTPException(status_code=404, detail="会话不存在")
        if conversation.user_id != user_id:
            raise HTTPException(status_code=403, detail="无权访问该会话")
        conversation.title = payload.title.strip()
        conversation_store.update(conversation)
        return conversation.to_dict()

    @app.post("/api/conversations/{conversation_id}/binding")
    def update_conversation_binding(
        conversation_id: str,
        payload: ConversationBinding,
        user_id: str = Depends(_current_user),
    ) -> dict:
        """切换仓库不重开会话：直接更新当前会话的仓库绑定（可清空为通用会话）。"""
        conversation = conversation_store.get(conversation_id)
        if conversation is None:
            raise HTTPException(status_code=404, detail="会话不存在")
        if conversation.user_id != user_id:
            raise HTTPException(status_code=403, detail="无权访问该会话")
        repo_path = (payload.repo_path or "").strip() or None
        if repo_path is not None and repo_store.find_by_path(user_id, repo_path) is None:
            raise HTTPException(
                status_code=400,
                detail="仓库不存在或不属于当前用户，无法绑定会话",
            )
        conversation.repo_path = repo_path
        conversation_store.update(conversation)
        return conversation.to_dict()

    @app.post("/api/conversations/{conversation_id}/digest")
    def digest_conversation(
        conversation_id: str,
        user_id: str = Depends(_current_user),
    ) -> dict:
        """沉淀会话长期记忆（不归档、不隐藏历史）。"""
        if memory_service is None:
            raise HTTPException(status_code=503, detail="记忆服务未启用")
        conversation = conversation_store.get(conversation_id)
        if conversation is None:
            raise HTTPException(status_code=404, detail="会话不存在")
        if conversation.user_id != user_id:
            raise HTTPException(status_code=403, detail="无权访问该会话")
        if digest_async_enabled:
            dispatch = digest_dispatcher
            if dispatch is None:
                from backend.jobs.celery_app import celery_app

                dispatch = lambda conversation_id: celery_app.send_task(
                    "codeforge.summarize_conversation",
                    args=[conversation_id],
                    queue="codeforge.index",
                )
            dispatch(conversation_id)
            return {"status": "queued", "conversation_id": conversation_id}
        tasks = [task for task in store.list() if task.conversation_id == conversation_id]
        digest = memory_service.summarize_conversation(conversation, tasks)
        return {"conversation": conversation.to_dict(), "digest": digest.to_dict()}

    @app.post("/api/conversations/{conversation_id}/messages", status_code=201)
    def send_message(
        conversation_id: str,
        payload: TaskCreate,
        user_id: str = Depends(_current_user),
    ) -> dict:
        conversation = conversation_store.get(conversation_id)
        if conversation is None:
            raise HTTPException(status_code=404, detail="会话不存在")
        if conversation.user_id != user_id:
            raise HTTPException(status_code=403, detail="无权访问该会话")
        # A 方案：会话绑定仓库；消息的仓库必须与会话一致（通用会话不带仓库）
        message_repo = (payload.repo_path or "").strip() or None
        if conversation.repo_path != message_repo:
            raise HTTPException(
                status_code=409,
                detail=(
                    "该会话绑定的是另一个仓库（或为通用会话）。"
                    "请在对应仓库下新建/切换会话后再提问。"
                ),
            )
        # 首条消息自动生成标题（空会话无人工命名时）
        if not conversation.title:
            conversation.title = (payload.message or "").strip()[:40]
            conversation_store.update(conversation)

        conversation_tasks = [task for task in store.list() if task.conversation_id == conversation_id]
        last_task = conversation_tasks[-1].to_dict() if conversation_tasks else None

        if is_resume_reply(last_task):
            raise HTTPException(
                status_code=409,
                detail="任务正在等待用户输入（交付交互），resume 端点尚未实现",
            )

        referenced_task_id = resolve_reference(payload.message, last_task)
        if referenced_task_id is not None and payload.task_type_hint is None:
            # 原型规则：引用上一任务且非提问/验证 → 视为修改（build）
            agent = conversation_intent(payload.message, referenced_task_id, router)
            payload.task_type_hint = agent

        task = _create_and_start_task(
            payload,
            user_id=user_id,
            conversation_id=conversation_id,
            referenced_task_id=referenced_task_id,
        )
        return task.to_dict()

    @app.get("/api/conversations/{conversation_id}")
    def get_conversation(
        conversation_id: str,
        user_id: str = Depends(_current_user),
    ) -> dict:
        conversation = conversation_store.get(conversation_id)
        if conversation is None:
            raise HTTPException(status_code=404, detail="会话不存在")
        if conversation.user_id != user_id:
            raise HTTPException(status_code=403, detail="无权访问该会话")
        tasks = [task.to_dict() for task in store.list() if task.conversation_id == conversation_id]
        return {"conversation": conversation.to_dict(), "tasks": tasks}

    @app.post("/api/conversations/{conversation_id}/archive")
    def archive_conversation(
        conversation_id: str,
        user_id: str = Depends(_current_user),
    ) -> dict:
        """会话归档：标记结束并沉淀 session_digest（原始消息不做向量化）。"""
        if memory_service is None:
            raise HTTPException(status_code=503, detail="记忆服务未启用")
        conversation = conversation_store.get(conversation_id)
        if conversation is None:
            raise HTTPException(status_code=404, detail="会话不存在")
        if conversation.user_id != user_id:
            raise HTTPException(status_code=403, detail="无权访问该会话")
        if conversation.archived_at is not None:
            raise HTTPException(status_code=409, detail="会话已归档")
        conversation.archived_at = time.time()
        conversation_store.update(conversation)
        tasks = [task for task in store.list() if task.conversation_id == conversation_id]
        digest = memory_service.archive_conversation(conversation, tasks)
        return {"conversation": conversation.to_dict(), "digest": digest.to_dict()}

    def _parse_memory_kind(value: str | None) -> MemoryKind | None:
        if value is None:
            return None
        try:
            return MemoryKind(value)
        except ValueError:
            raise HTTPException(status_code=422, detail=f"不支持的记忆类型: {value}") from None

    @app.get("/api/memory")
    def list_memory(
        kind: str | None = None,
        repo_id: str | None = None,
        q: str | None = None,
        limit: int = 10,
        user_id: str = Depends(_current_user),
    ) -> list[dict]:
        """列出/检索本人记忆；带 q 时按关键词+时效排序召回。"""
        if memory_service is None:
            raise HTTPException(status_code=503, detail="记忆服务未启用")
        parsed = _parse_memory_kind(kind)
        limit = max(1, min(limit, 50))
        if q:
            entries = memory_service.search(
                user_id,
                q,
                repo_id=repo_id,
                kind=parsed,
                limit=limit,
            )
        else:
            entries = [
                entry
                for entry in memory_service.list_memory(user_id, kind=parsed)
                if repo_id is None or entry.scope_repo_id in (None, repo_id)
            ]
        return [entry.to_dict() for entry in entries]

    @app.post("/api/memory/entries", status_code=201)
    def create_memory_entry(
        payload: MemoryEntryCreate,
        user_id: str = Depends(_current_user),
    ) -> dict:
        """显式保存用户画像（同一 topic 自动覆盖旧值）。"""
        if memory_service is None:
            raise HTTPException(status_code=503, detail="记忆服务未启用")
        scope_repo_id = payload.scope_repo_id
        if scope_repo_id:
            repo = repo_store.get(scope_repo_id)
            if repo is None:
                raise HTTPException(status_code=404, detail="仓库不存在")
            if repo.user_id != user_id:
                raise HTTPException(status_code=403, detail="无权访问该仓库")
        entry = memory_service.save_profile(
            owner=user_id,
            topic=payload.topic,
            content=payload.content,
            scope_repo_id=scope_repo_id,
        )
        return entry.to_dict()

    @app.delete("/api/memory/{entry_id}", status_code=204)
    def delete_memory_entry(
        entry_id: str,
        user_id: str = Depends(_current_user),
    ) -> None:
        """软删记忆（保留审计痕迹）。"""
        if memory_service is None:
            raise HTTPException(status_code=503, detail="记忆服务未启用")
        if not memory_service.delete(entry_id, user_id):
            raise HTTPException(status_code=404, detail="记忆条目不存在")

    @app.post("/api/repos", status_code=201)
    def create_repo(payload: RepoCreate, user_id: str = Depends(_current_user)) -> dict:
        repo_path = str(Path(payload.repo_path).expanduser().resolve())
        if not Path(repo_path).is_dir():
            raise HTTPException(status_code=400, detail=f"仓库路径不是有效目录: {payload.repo_path}")
        if repo_store.find_by_path(user_id, repo_path) is not None:
            raise HTTPException(status_code=409, detail="该用户已注册此仓库路径")

        repo = Repo(
            user_id=user_id,
            name=payload.name or Path(repo_path).name,
            repo_path=repo_path,
            status=RepoStatus.PENDING,
        )
        try:
            repo.file_count = len(iter_source_files(repo_path))
        except Exception as exc:  # noqa: BLE001
            repo.status = RepoStatus.FAILED
            repo.error = str(exc)
        repo.updated_at = time.time()
        repo_store.create(repo)
        if (
            knowledge_service is not None
            and knowledge_service.auto_index_on_register
            and repo.status is not RepoStatus.FAILED
        ):
            # 注册即自动后台建索引：前端无需再调 index 接口
            knowledge_service.submit_index(repo)
        return repo.to_dict()

    @app.get("/api/repos")
    def list_repos(user_id: str = Depends(_current_user)) -> list[dict]:
        return [repo.to_dict() for repo in repo_store.list(user_id)]

    @app.get("/api/repos/{repo_id}")
    def get_repo(repo_id: str, user_id: str = Depends(_current_user)) -> dict:
        repo = repo_store.get(repo_id)
        if repo is None:
            raise HTTPException(status_code=404, detail="仓库不存在")
        if repo.user_id != user_id:
            raise HTTPException(status_code=403, detail="无权访问该仓库")
        return repo.to_dict()

    @app.delete("/api/repos/{repo_id}", status_code=204)
    def delete_repo(
        repo_id: str,
        user_id: str = Depends(_current_user),
        archive_conversations: bool = True,
    ) -> None:
        repo = repo_store.get(repo_id)
        if repo is None:
            raise HTTPException(status_code=404, detail="仓库不存在")
        if repo.user_id != user_id:
            raise HTTPException(status_code=403, detail="无权访问该仓库")
        knowledge_service.cancel_repo_jobs(repo)
        job_store = getattr(knowledge_service, "_job_store", None)
        if job_store is not None:
            # 企业式删除：先登记 cleanup job（幂等），再解除归属；物理清理由消费者执行
            try:
                cleanup_job = job_store.create(
                    IndexJob(
                        repo_id=repo.id,
                        owner=user_id,
                        kind="cleanup",
                    )
                )
            except DuplicateActiveJobError:
                cleanup_job = job_store.find_active_by_repo(repo.id)
            dispatch_cleanup = getattr(
                knowledge_service, "_dispatcher_cleanup", None
            )
            if cleanup_job is not None and dispatch_cleanup is not None:
                dispatch_cleanup(cleanup_job.id)
        else:
            # 无 job 存储（测试/嵌入式路径）：同步清理兜底，失败如实上抛
            try:
                knowledge_service.delete_index(repo)
            except Exception as exc:
                raise HTTPException(
                    status_code=500, detail=f"删除仓库索引失败: {exc}"
                ) from exc
        if archive_conversations:
            # 仓库解绑联动：绑定该路径的未归档会话一并归档（历史保留，不再出现在会话列表）
            now = time.time()
            for conversation in conversation_store.list(user_id):
                if (
                    conversation.repo_path == repo.repo_path
                    and conversation.archived_at is None
                ):
                    conversation.archived_at = now
                    conversation_store.update(conversation)
        repo_store.delete(repo_id)
        evidence_cache = getattr(knowledge_service, "_evidence_cache", None)
        if evidence_cache is not None:
            try:
                evidence_cache.invalidate_repo(user_id, repo_id)
            except Exception:  # noqa: BLE001, S110
                pass
        if memory_service is not None:
            try:
                memory_service.expire_repo_memory(user_id, repo_id)
            except Exception:  # noqa: BLE001, S110
                pass

    @app.post("/api/repos/{repo_id}/index")
    def index_repo(
        repo_id: str,
        wait: bool = False,
        user_id: str = Depends(_current_user),
    ) -> dict:
        """增量索引：wait=true 同步返回；默认 202 异步提交后轮询仓库状态。"""
        repo = repo_store.get(repo_id)
        if repo is None:
            raise HTTPException(status_code=404, detail="仓库不存在")
        if repo.user_id != user_id:
            raise HTTPException(status_code=403, detail="无权访问该仓库")
        if repo.status is RepoStatus.INDEXING:
            raise HTTPException(status_code=409, detail="仓库正在索引中，请稍后重试")
        if wait:
            try:
                stats = knowledge_service.index(repo)
            except KnowledgeError as exc:
                raise HTTPException(status_code=500, detail=str(exc)) from exc
            return {"repo": repo.to_dict(), "stats": stats}
        knowledge_service.submit_index(repo)
        return JSONResponse(
            status_code=202,
            content={"repo": repo.to_dict(), "stats": None},
        )

    @app.post("/api/repos/{repo_id}/search")
    def search_repo(
        repo_id: str,
        payload: RepoSearchRequest,
        user_id: str = Depends(_current_user),
    ) -> dict:
        """混合检索：稠密 + BM25 -> RRF 融合 -> 可选 Rerank 精排。"""
        repo = repo_store.get(repo_id)
        if repo is None:
            raise HTTPException(status_code=404, detail="仓库不存在")
        if repo.user_id != user_id:
            raise HTTPException(status_code=403, detail="无权访问该仓库")
        if repo.status is not RepoStatus.READY:
            raise HTTPException(
                status_code=409,
                detail=f"仓库状态为 {repo.status.value}，尚未可检索",
            )
        try:
            results = knowledge_service.search(
                repo,
                payload.query,
                top_k=payload.top_k,
                use_rerank=payload.use_rerank,
            )
        except RepoNotIndexedError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        return {"query": payload.query, "results": results}

    @app.get("/api/tasks")
    def list_tasks(user_id: str = Depends(_current_user)) -> list[dict]:
        return [task.to_dict() for task in store.list() if task.user_id == user_id]

    @app.get("/api/tasks/{task_id}")
    def get_task(task_id: str, user_id: str = Depends(_current_user)) -> dict:
        task = store.get(task_id)
        if task is None:
            raise HTTPException(status_code=404, detail="任务不存在")
        if task.user_id != user_id:
            raise HTTPException(status_code=403, detail="无权访问该任务")
        return task.to_dict()

    @app.get("/api/tasks/{task_id}/deliverable")
    def download_deliverable(
        task_id: str,
        user_id: str = Depends(_current_user),
    ):
        """下载 BUILD 任务的打包交付物（zip），仅任务所有者可访问。"""
        task = store.get(task_id)
        if task is None:
            raise HTTPException(status_code=404, detail="任务不存在")
        if task.user_id != user_id:
            raise HTTPException(status_code=403, detail="无权访问该任务")
        result = task.result or {}
        delivery = result.get("delivery") or {}
        if delivery.get("mode") != "package" or not delivery.get("path"):
            raise HTTPException(status_code=404, detail="该任务没有可下载的打包交付物")
        path = Path(delivery["path"]).expanduser()
        if not path.is_file():
            raise HTTPException(status_code=404, detail="交付文件不存在")
        return FileResponse(
            path,
            media_type="application/zip",
            filename=f"{task_id}.zip",
        )

    @app.get("/api/tasks/{task_id}/events")
    async def task_events(task_id: str, user_id: str = Depends(_current_user)) -> StreamingResponse:
        task = store.get(task_id)
        if task is None:
            raise HTTPException(status_code=404, detail="任务不存在")
        if task.user_id != user_id:
            raise HTTPException(status_code=403, detail="无权访问该任务")

        async def event_stream():
            # 1) 回放已有事件；终态已存在则回放后关闭
            for event in task.events:
                yield _sse_event({"type": event.type, "payload": event.payload, "seq": event.seq})
            if task.status in {TaskStatus.SUCCESS, TaskStatus.FAILED}:
                return

            # 2) 订阅实时事件，直到终态事件
            subscriber = bus.subscribe(task_id)
            try:
                while True:
                    try:
                        event = await run_in_threadpool(subscriber.get, True, 30.0)
                    except queue.Empty:
                        # 30s 无事件只是空转，不是错误：继续等，避免长任务把流打爆
                        continue
                    yield _sse_event(event)
                    if event["type"] in TERMINAL_EVENTS:
                        break
            finally:
                bus.unsubscribe(task_id, subscriber)

        return StreamingResponse(event_stream(), media_type="text/event-stream")

    if mcp_server is not None:
        app.mount("/mcp", mcp_asgi)

    return app
