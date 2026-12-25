"""Celery 任务：消费 index_jobs，执行索引用 worker 级 KnowledgeService。

任务入口兜底（L3）：未预期异常（service 构造失败 / 索引内部 bug）先尝试
把 job 落为 FAILED 终态并正常返回——消息层 ack、PG 保留审计与重试入口，
避免异常冒到 Celery 层形成毒消息无限 requeue。仅当 PG 本身不可用（连
失败落库都做不到）时向上抛出，交给 broker 重投等待基础设施恢复。
"""

from __future__ import annotations

import logging
import time

from backend.jobs.celery_app import celery_app

logger = logging.getLogger("codeforge.jobs")


def _create_worker_service(dispatcher=None, dispatcher_cleanup=None):
    from backend.config import get_settings
    from backend.knowledge.embedding import create_embedding_provider
    from backend.knowledge.job_store import SqlAlchemyJobStore
    from backend.knowledge.repo_store import SqlAlchemyRepoStore
    from backend.knowledge.retrieval.rerank import create_reranker
    from backend.knowledge.service import KnowledgeService

    settings = get_settings()
    database_url = settings.database_url
    return KnowledgeService(
        repo_store=SqlAlchemyRepoStore(database_url),
        embedding=create_embedding_provider(settings.rag),
        reranker=create_reranker(settings.rag),
        knowledge_root=settings.knowledge_root,
        auto_index_on_register=False,
        vector_store_backend=settings.rag.vector_store,
        qdrant_url=settings.rag.qdrant_url,
        qdrant_api_key=settings.rag.qdrant_api_key,
        job_store=SqlAlchemyJobStore(database_url),
        dispatcher=dispatcher,
        dispatcher_cleanup=dispatcher_cleanup,
    )


def _dispatch_index_job(job_id: str) -> None:
    """把索引任务投递到主队列（recover 重投与 API dispatcher 同语义）。"""
    celery_app.send_task(
        "codeforge.index_repo",
        args=[job_id],
        queue="codeforge.index",
    )


def _dispatch_cleanup_job(job_id: str) -> None:
    """把清理 job 投递到主队列（recover 重投与删除端点同语义）。"""
    celery_app.send_task(
        "codeforge.cleanup_repo",
        args=[job_id],
        queue="codeforge.index",
    )


def _mark_job_unexpected_failure(
    job_id: str,
    exc: Exception,
    database_url: str | None = None,
) -> bool:
    """尽力把未预期异常落成 PG FAILED 终态；成功 True，DB 不可用 False。"""
    try:
        from backend.config import get_settings
        from backend.knowledge.job import JobStatus
        from backend.knowledge.job_store import SqlAlchemyJobStore

        store = SqlAlchemyJobStore(database_url or get_settings().database_url)
        job = store.get(job_id)
        if job is None or job.status in {
            JobStatus.SUCCESS,
            JobStatus.FAILED,
            JobStatus.CANCELLED,
        }:
            return True  # 已终态或无任务，不覆盖审计
        job.status = JobStatus.FAILED
        job.error = f"worker 未预期异常: {type(exc).__name__}: {exc}"
        job.attempts = max(job.attempts, 1)
        job.lease_until = None
        job.finished_at = time.time()
        job.touch()
        store.update(job)
        return True
    except Exception:  # 落库失败说明基础设施不可用
        logger.exception("未预期异常兜底落库失败（job=%s），交由 broker 重投", job_id)
        return False


@celery_app.task(name="codeforge.index_repo", acks_late=True, max_retries=0)
def index_repo_task(job_id: str) -> str:
    """worker 执行：内部完成认领/重试/终态落库；ack 在任务返回后发出。"""
    try:
        service = _create_worker_service()
        service.run_job(job_id)
    except Exception as exc:  # L3 入口兜底
        logger.exception("索引任务未预期异常（job=%s），尝试落 FAILED 终态", job_id)
        if not _mark_job_unexpected_failure(job_id, exc):
            raise
    return job_id


@celery_app.task(name="codeforge.cleanup_repo", acks_late=True, max_retries=0)
def cleanup_repo_task(job_id: str) -> str:
    """清理 job：删除已解除关联仓库的向量 collection 与本地索引目录。"""
    try:
        service = _create_worker_service(
            dispatcher=_dispatch_index_job,
            dispatcher_cleanup=_dispatch_cleanup_job,
        )
        service.run_cleanup_job(job_id)
    except Exception as exc:  # L3 入口兜底
        logger.exception("清理任务未预期异常（job=%s），尝试落 FAILED 终态", job_id)
        if not _mark_job_unexpected_failure(job_id, exc):
            raise
    return job_id


@celery_app.task(name="codeforge.recover_stale_jobs", acks_late=True, max_retries=0)
def recover_stale_jobs_task() -> int:
    """恢复 lease 过期的 RUNNING job 并重新投递（beat 周期 / worker 启动触发）。"""
    try:
        service = _create_worker_service(
            dispatcher=_dispatch_index_job,
            dispatcher_cleanup=_dispatch_cleanup_job,
        )
        recovered = service.recover_stale_jobs()
    except Exception:  # 周期任务失败等下一周期，不产生 requeue 风暴
        logger.exception("周期恢复失败，等待下一调度周期")
        return 0
    if recovered:
        logger.info("周期恢复: %s 个 lease 过期 job 已重投", recovered)
    return recovered


@celery_app.task(name="codeforge.scan_repo_changes", acks_late=True, max_retries=0)
def scan_repo_changes_task() -> int:
    """周期扫描（beat）：对全部 READY 仓库做指纹检测，变更则投递增量索引。"""
    try:
        service = _create_worker_service(dispatcher=_dispatch_index_job)
        submitted = service.scan_changed_repos()
    except Exception:  # 周期任务失败等下一调度周期，不产生 requeue 风暴
        logger.exception("周期扫描失败，等待下一调度周期")
        return 0
    if submitted:
        logger.info("周期扫描: %s 个仓库内容变更，已投递增量索引", submitted)
    return submitted


def _create_task_reaper():
    """构造任务工作区回收器（失败保留期 / 交付确认超时）。"""
    from backend.config import get_settings
    from backend.db.sql_store import SqlAlchemyTaskStore
    from backend.workspace.maintenance import TaskWorkspaceReaper
    from backend.workspace.manager import WorkspaceManager

    settings = get_settings()
    return TaskWorkspaceReaper(
        SqlAlchemyTaskStore(settings.database_url),
        WorkspaceManager(settings.workspace_root),
        failed_ttl_seconds=settings.workspace_failed_ttl_seconds,
        pending_ttl_seconds=settings.workspace_pending_ttl_seconds,
    )


@celery_app.task(name="codeforge.reap_task_workspaces", acks_late=True, max_retries=0)
def reap_task_workspaces_task() -> dict:
    """周期回收残留任务工作区：失败任务按保留期清理；挂起超时则终止任务并清理。"""
    try:
        result = _create_task_reaper().reap()
    except Exception:  # 周期任务失败等下一调度周期，不产生 requeue 风暴
        logger.exception("工作区回收失败，等待下一调度周期")
        return {"failed_cleaned": 0, "pending_expired": 0, "errors": 0}
    if result.total or result.errors:
        logger.info(
            "工作区回收: 失败任务 %s、挂起超时 %s、错误 %s",
            result.failed_cleaned,
            result.pending_expired,
            result.errors,
        )
    return {
        "failed_cleaned": result.failed_cleaned,
        "pending_expired": result.pending_expired,
        "errors": result.errors,
    }


@celery_app.task(name="codeforge.cleanup_maintenance", acks_late=True, max_retries=0)
def cleanup_maintenance_task() -> dict:
    """周期维护：FAILED cleanup 延迟复活 + 对账 GC 清理孤儿 collection。"""
    try:
        service = _create_worker_service(
            dispatcher=_dispatch_index_job,
            dispatcher_cleanup=_dispatch_cleanup_job,
        )
        result = service.maintain_cleanup()
    except Exception:  # 周期任务失败等下一调度周期，不产生 requeue 风暴
        logger.exception("cleanup 维护失败，等待下一调度周期")
        return {"revived": 0, "deleted": 0}
    if result["revived"] or result["deleted"]:
        logger.info("cleanup 维护: 复活 %s 个 FAILED，对账删除 %s 个孤儿",
                    result["revived"], result["deleted"])
    return result


def _digest_llm_settings(settings):
    """摘要 LLM：QUERY_* 小模型优先；mock 环境不联网返回 None（走确定性兜底）。"""
    if settings.llm.provider == "mock":
        return None
    query = settings.query
    if not (query.api_key or query.base_url or query.model_id or query.provider):
        return None
    from backend.config import LLMSettings

    return LLMSettings(
        provider=query.provider or "openai-compatible",
        api_key=query.api_key,
        base_url=query.base_url,
        model_id=query.model_id,
        timeout=query.timeout,
        temperature=query.temperature,
        max_tokens=query.max_tokens,
        disable_thinking=query.disable_thinking,
    )


def _llm_session_digest(source: str, existing: str | None) -> str | None:
    """LLM 二次摘要（跨轮因果叙事）；失败返回 None 由调用方回退确定性文本。"""
    from backend.config import get_settings
    from backend.llm import create_llm_provider

    llm_settings = _digest_llm_settings(get_settings())
    if llm_settings is None:
        return None
    prompt = (
        "你是会话记忆摘要助手。把以下会话记录压缩成一段连贯的中文摘要，"
        "保留：关键需求、用户中途的修改/决策及其原因、最终结果与产物。"
        "不要逐条罗列，写成 60~150 字的叙事段落。只输出摘要正文。"
    )
    user = f"已有摘要：\n{existing or '（无）'}\n\n最新会话记录：\n{source[:6000]}"
    try:
        text = create_llm_provider(llm_settings).generate(
            [
                {"role": "system", "content": prompt},
                {"role": "user", "content": user},
            ]
        )
    except Exception:  # noqa: BLE001 - 摘要失败不影响收尾
        return None
    content = (text or "").strip()
    return content[:4000] if content else None


@celery_app.task(name="codeforge.summarize_conversation", acks_late=True, max_retries=2)
def summarize_conversation_task(conversation_id: str) -> str | None:
    """异步沉淀会话长期记忆：LLM 摘要，失败回退确定性文本，版本化入库。"""
    from backend.config import get_settings
    from backend.db.sql_store import (
        SqlAlchemyConversationStore,
        SqlAlchemyTaskStore,
    )
    from backend.memory.service import MemoryService, build_digest_content
    from backend.memory.store import SqlAlchemyMemoryStore
    from backend.memory.vector_index import create_memory_indexer

    settings = get_settings()
    database_url = settings.database_url
    conversation_store = SqlAlchemyConversationStore(database_url)
    conversation = conversation_store.get(conversation_id)
    if conversation is None:
        return None
    tasks = [
        task
        for task in SqlAlchemyTaskStore(database_url).list()
        if task.conversation_id == conversation_id
    ]
    memory = MemoryService(
        SqlAlchemyMemoryStore(database_url),
        indexer=create_memory_indexer(settings),
    )
    existing = memory.latest_conversation_digest(
        conversation.user_id, conversation_id
    )
    valued_tasks = memory.valued_tasks(conversation.user_id, tasks)
    deterministic = build_digest_content(valued_tasks)
    content = _llm_session_digest(
        deterministic,
        existing.content if existing is not None else None,
    ) or deterministic
    entry = memory.record_session_digest(
        conversation.user_id,
        conversation_id,
        conversation.title or conversation_id,
        content,
    )
    return entry.id


@celery_app.task(
    name="codeforge.memory_maintenance",
    acks_late=True,
    max_retries=0,
)
def memory_maintenance_task() -> dict:
    """记忆生命周期维护：过期 sweep + 长时间未访问会话自动 digest（B3）。"""
    from backend.config import get_settings
    from backend.db.sql_store import SqlAlchemyTaskStore
    from backend.memory.service import IDLE_DIGEST_HOURS, MemoryService
    from backend.memory.store import SqlAlchemyMemoryStore
    from backend.memory.vector_index import create_memory_indexer

    settings = get_settings()
    database_url = settings.database_url
    memory = MemoryService(
        SqlAlchemyMemoryStore(database_url),
        indexer=create_memory_indexer(settings),
    )
    try:
        expired = memory.expire_due()
    except Exception:  # 维护失败等下一周期
        logger.exception("记忆过期 sweep 失败")
        return {"expired": 0, "idle_digests": 0}

    now = time.time()
    idle_digests = 0
    try:
        latest_by_conversation: dict[tuple[str, str], object] = {}
        for task in SqlAlchemyTaskStore(database_url).list():
            if not task.conversation_id:
                continue
            key = (task.user_id, task.conversation_id)
            current = latest_by_conversation.get(key)
            if current is None or task.updated_at > current.updated_at:
                latest_by_conversation[key] = task
        for (user_id, conversation_id), last_task in latest_by_conversation.items():
            if now - last_task.updated_at < IDLE_DIGEST_HOURS * 3600:
                continue
            digest = memory.latest_conversation_digest(
                user_id, conversation_id
            )
            if digest is not None and digest.updated_at >= last_task.updated_at:
                continue  # 已覆盖最新活动
            celery_app.send_task(
                "codeforge.summarize_conversation",
                args=[conversation_id],
                queue="codeforge.index",
            )
            idle_digests += 1
    except Exception:  # 维护失败等下一周期
        logger.exception("idle digest 扫描失败")
        return {"expired": expired, "idle_digests": idle_digests}

    if expired or idle_digests:
        logger.info(
            "记忆维护: 过期 %s 条，idle digest 投递 %s 条",
            expired,
            idle_digests,
        )
    return {"expired": expired, "idle_digests": idle_digests}


__all__ = [
    "_dispatch_cleanup_job",
    "_mark_job_unexpected_failure",
    "cleanup_maintenance_task",
    "cleanup_repo_task",
    "index_repo_task",
    "memory_maintenance_task",
    "reap_task_workspaces_task",
    "recover_stale_jobs_task",
    "scan_repo_changes_task",
    "summarize_conversation_task",
]
