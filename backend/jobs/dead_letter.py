"""死信消费者（独立进程，可选启用）：消费 codeforge.index.dlx 的死信。

设计口径：消息只做投递信号，PG index_jobs 是真相源。死信消费者对照 PG
决定每条死信的处置，不把消息当任务重跑（DLQ 里的 body 仍是
codeforge.index_repo，若用 Celery task 消费会变成无差别重试，失去
死信隔离意义）。企业形态：与主 worker 物理隔离，主 worker 只订阅
codeforge.index，本进程只订阅 codeforge.index.dlx。

启动：python -m backend.jobs.dead_letter

处置语义：
- 消息不可解析 / job 不存在 → 孤儿毒消息：告警级日志归档，ack；
- job QUEUED（原消息丢失、任务未跑）→ 重新投递回 codeforge.index；
- job RUNNING（lease 未过期）→ 有 worker 在执行，归档不动；
- job 终态（SUCCESS/FAILED/CANCELLED）→ 归档不动。
"""

from __future__ import annotations

import base64
import json
import logging
from collections.abc import Callable
from typing import Any

from kombu import Connection, Consumer, Message

from backend.jobs.celery_app import celery_app, dead_letter_queue

logger = logging.getLogger("codeforge.dead_letter")


def _try_json(text: str) -> dict | None:
    try:
        parsed = json.loads(text)
    except (TypeError, ValueError):
        return None
    return parsed if isinstance(parsed, dict) else None


def _parse_payload(raw: Any) -> dict | None:
    """宽容解析 Celery 消息负载：dict / json 文本 / base64(json) 文本。"""
    if isinstance(raw, dict):
        return raw
    text: str | None = None
    if isinstance(raw, str):
        text = raw.strip()
    elif isinstance(raw, (bytes, bytearray)):
        try:
            text = bytes(raw).decode("utf-8", errors="replace").strip()
        except (TypeError, UnicodeDecodeError):
            return None
    if not text:
        return None
    parsed = _try_json(text)
    if parsed is not None:
        return parsed
    try:
        decoded = base64.b64decode(text.encode("utf-8"), validate=False).decode(
            "utf-8", errors="replace"
        )
    except (TypeError, ValueError):
        return None
    return _try_json(decoded)


def _extract_job_id(payload: dict) -> str | None:
    """从 Celery 负载中取 job_id：args[0] 优先，其次显式 job_id 字段。"""
    args = payload.get("args")
    if isinstance(args, list) and args:
        return str(args[0])
    job_id = payload.get("job_id")
    if job_id:
        return str(job_id)
    kwargs = payload.get("kwargs") or {}
    if isinstance(kwargs, dict) and kwargs.get("job_id"):
        return str(kwargs["job_id"])
    body = payload.get("body")
    if body is not None:
        nested = _parse_payload(body)
        if nested is not None:
            return _extract_job_id(nested)
    return None


def resolve_dead_letter(
    job_id: str,
    job_store: Any,
    dispatcher: Callable[[str], None],
) -> str:
    """对照 PG 决定处置动作，返回动作名（orphan/redeliver/archive）。"""
    from backend.knowledge.job import JobStatus

    job = job_store.get(job_id)
    if job is None:
        return "orphan"
    if job.status is JobStatus.QUEUED:
        dispatcher(job_id)
        return "redeliver"
    return "archive"  # RUNNING / SUCCESS / FAILED / CANCELLED 均不动


def _make_handler(
    job_store: Any,
    dispatcher: Callable[[str], None],
):
    def handle(body: Any, message: Message) -> None:
        payload = _parse_payload(body)
        job_id = _extract_job_id(payload) if payload else None
        try:
            if job_id is None:
                logger.warning("死信无法解析（孤儿毒消息），归档: payload=%r", body)
            else:
                action = resolve_dead_letter(job_id, job_store, dispatcher)
                logger.warning("死信处置: job_id=%s action=%s", job_id, action)
        except Exception:  # PG/broker 暂不可用
            # PG/broker 暂不可用：requeue 等恢复（DLQ 有 7 天 TTL 兜底）
            logger.exception("死信处置失败（job_id=%s），requeue 等待重试", job_id)
            message.requeue()
            return
        message.ack()

    return handle


def main() -> None:
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    from backend.config import get_settings
    from backend.knowledge.job_store import SqlAlchemyJobStore

    settings = get_settings()
    job_store = SqlAlchemyJobStore(settings.database_url)

    def dispatcher(job_id: str) -> None:
        celery_app.send_task(
            "codeforge.index_repo",
            args=[job_id],
            queue="codeforge.index",
        )

    handler = _make_handler(job_store, dispatcher)

    logger.info("死信消费者启动: 订阅 %s", dead_letter_queue.name)
    with Connection(settings.rabbitmq_url) as conn, Consumer(
        conn, queues=[dead_letter_queue], callbacks=[handler]
    ) as consumer:
        consumer.consume()
        try:
            while True:
                try:
                    conn.drain_events(timeout=1.0)
                except TimeoutError:
                    continue  # 无事件：drain_events 超时抛异常，继续等待
        except KeyboardInterrupt:
            logger.info("死信消费者停止")


if __name__ == "__main__":
    main()


__all__ = ["main", "resolve_dead_letter"]
