"""LangGraph checkpointer 工厂。

生产：PostgresSaver + psycopg_pool.ConnectionPool（PostgreSQL 持久化断点，
支持服务重启续跑 / HITL 恢复 / 时间旅行）；连接池线程安全，供 runner 后台线程使用。
开发兜底：DATABASE_URL 非 PostgreSQL 时回退 InMemorySaver 并告警（断点不持久化）。
"""

from __future__ import annotations

import logging
from typing import Any

logger = logging.getLogger(__name__)


def _to_psycopg_url(database_url: str) -> str:
    # SQLAlchemy 方言后缀（+psycopg）对 PostgresSaver 无效，需去掉
    return database_url.replace("+psycopg", "")


def create_checkpointer(database_url: str) -> Any:
    if not database_url.startswith("postgres"):
        logger.warning("checkpointer 回退 InMemorySaver（DATABASE_URL 非 PostgreSQL，断点不持久化）")
        from langgraph.checkpoint.memory import InMemorySaver

        return InMemorySaver()

    from langgraph.checkpoint.postgres import PostgresSaver
    from psycopg_pool import ConnectionPool

    pool = ConnectionPool(
        conninfo=_to_psycopg_url(database_url),
        open=True,
        kwargs={"autocommit": True},
    )
    saver = PostgresSaver(pool)
    saver.setup()
    return saver


__all__ = ["create_checkpointer"]
