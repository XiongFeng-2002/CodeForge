"""SQLAlchemy 持久化存储：TaskStore / ConversationStore 的 DB 实现。

原型默认 SQLite 文件（进程重启数据仍在），生产把 DATABASE_URL 切到 PostgreSQL。
接口与 InMemoryTaskStore 一致，调用方无需感知实现差异。
"""

from __future__ import annotations

from sqlalchemy import create_engine, delete, select
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import NullPool

from backend.db.models import Base, ConversationRow, TaskEventRow, TaskRow
from backend.harness.conversation import Conversation
from backend.harness.task import Task, TaskEvent, TaskStatus, TaskType


def _connect_args(database_url: str) -> dict:
    # SQLite 需要允许跨线程（runner 在后台线程写库）
    if database_url.startswith("sqlite"):
        return {"check_same_thread": False}
    # PostgreSQL 设置短连接超时，避免 DB 不可用时无限挂起
    return {"connect_timeout": 5}


def _make_session_factory(database_url: str) -> sessionmaker[Session]:
    # SQLite 用 NullPool：每操作独立连接，避免文件被池连接锁住（测试/重启用）
    if database_url.startswith("sqlite"):
        engine = create_engine(
            database_url,
            connect_args=_connect_args(database_url),
            poolclass=NullPool,
        )
    else:
        engine = create_engine(database_url, connect_args=_connect_args(database_url))
    _ensure_schema(engine)
    return sessionmaker(bind=engine, expire_on_commit=False)


def _ensure_schema(engine) -> None:
    """建表 + 轻量迁移：create_all 只建新表，不改已存在表结构。

    开发期对早期表（conversations.archived_at / repo_path）做增量列补齐；
    生产建议切换 Alembic 管理正式迁移。
    """
    Base.metadata.create_all(engine)
    with engine.begin() as connection:
        if engine.dialect.name == "sqlite":
            rows = connection.exec_driver_sql(
                "PRAGMA table_info(conversations)"
            ).fetchall()
            columns = {row[1] for row in rows}
            if "archived_at" not in columns:
                connection.exec_driver_sql(
                    "ALTER TABLE conversations ADD COLUMN archived_at FLOAT"
                )
            if "repo_path" not in columns:
                connection.exec_driver_sql(
                    "ALTER TABLE conversations ADD COLUMN repo_path VARCHAR(1024)"
                )
            job_rows = connection.exec_driver_sql(
                "PRAGMA table_info(index_jobs)"
            ).fetchall()
            job_columns = {row[1] for row in job_rows}
            if "kind" not in job_columns:
                connection.exec_driver_sql(
                    "ALTER TABLE index_jobs ADD COLUMN kind VARCHAR(16) DEFAULT 'index'"
                )
            if "revives" not in job_columns:
                connection.exec_driver_sql(
                    "ALTER TABLE index_jobs ADD COLUMN revives INTEGER DEFAULT 0"
                )
            memory_rows = connection.exec_driver_sql(
                "PRAGMA table_info(memory_entries)"
            ).fetchall()
            memory_columns = {row[1] for row in memory_rows}
            if "expires_at" not in memory_columns:
                connection.exec_driver_sql(
                    "ALTER TABLE memory_entries ADD COLUMN expires_at FLOAT"
                )
            repo_rows = connection.exec_driver_sql(
                "PRAGMA table_info(repos)"
            ).fetchall()
            repo_columns = {row[1] for row in repo_rows}
            if "source" not in repo_columns:
                connection.exec_driver_sql(
                    "ALTER TABLE repos ADD COLUMN source VARCHAR(16) DEFAULT 'local'"
                )
            if "source_task_id" not in repo_columns:
                connection.exec_driver_sql(
                    "ALTER TABLE repos ADD COLUMN source_task_id VARCHAR(32)"
                )
            if "version" not in repo_columns:
                connection.exec_driver_sql(
                    "ALTER TABLE repos ADD COLUMN version INTEGER DEFAULT 1"
                )
        else:
            archived = connection.exec_driver_sql(
                "SELECT 1 FROM information_schema.columns"
                " WHERE table_name = 'conversations' AND column_name = 'archived_at'"
            ).fetchone()
            if archived is None:
                connection.exec_driver_sql(
                    "ALTER TABLE conversations ADD COLUMN archived_at DOUBLE PRECISION"
                )
            repo = connection.exec_driver_sql(
                "SELECT 1 FROM information_schema.columns"
                " WHERE table_name = 'conversations' AND column_name = 'repo_path'"
            ).fetchone()
            if repo is None:
                connection.exec_driver_sql(
                    "ALTER TABLE conversations ADD COLUMN repo_path VARCHAR(1024)"
                )
            job_kind = connection.exec_driver_sql(
                "SELECT 1 FROM information_schema.columns"
                " WHERE table_name = 'index_jobs' AND column_name = 'kind'"
            ).fetchone()
            if job_kind is None:
                connection.exec_driver_sql(
                    "ALTER TABLE index_jobs ADD COLUMN kind VARCHAR(16) DEFAULT 'index'"
                )
            job_revives = connection.exec_driver_sql(
                "SELECT 1 FROM information_schema.columns"
                " WHERE table_name = 'index_jobs' AND column_name = 'revives'"
            ).fetchone()
            if job_revives is None:
                connection.exec_driver_sql(
                    "ALTER TABLE index_jobs ADD COLUMN revives INTEGER DEFAULT 0"
                )
            memory_expires = connection.exec_driver_sql(
                "SELECT 1 FROM information_schema.columns"
                " WHERE table_name = 'memory_entries' AND column_name = 'expires_at'"
            ).fetchone()
            if memory_expires is None:
                connection.exec_driver_sql(
                    "ALTER TABLE memory_entries ADD COLUMN expires_at DOUBLE PRECISION"
                )
            for column, ddl in (
                ("source", "VARCHAR(16) DEFAULT 'local'"),
                ("source_task_id", "VARCHAR(32)"),
                ("version", "INTEGER DEFAULT 1"),
            ):
                exists = connection.exec_driver_sql(
                    "SELECT 1 FROM information_schema.columns"
                    " WHERE table_name = 'repos' AND column_name = %s",
                    (column,),
                ).fetchone()
                if exists is None:
                    connection.exec_driver_sql(
                        f"ALTER TABLE repos ADD COLUMN {column} {ddl}"
                    )


class SqlAlchemyTaskStore:
    def __init__(self, database_url: str = "sqlite:///./codeforge.db") -> None:
        self._session_factory = _make_session_factory(database_url)

    def create(self, task: Task) -> Task:
        with self._session_factory() as session:
            session.add(self._to_row(task))
            session.add_all(self._event_rows(task))
            session.commit()
        return task

    def get(self, task_id: str) -> Task | None:
        with self._session_factory() as session:
            row = session.get(TaskRow, task_id)
            if row is None:
                return None
            return self._from_row(row, self._load_events(session, task_id))

    def update(self, task: Task) -> None:
        with self._session_factory() as session:
            row = session.get(TaskRow, task.id)
            if row is None:
                session.add(self._to_row(task))
            else:
                self._apply_to_row(row, task)
            self._replace_events(session, task)
            session.commit()

    def list(self) -> list[Task]:
        with self._session_factory() as session:
            rows = session.execute(select(TaskRow).order_by(TaskRow.created_at)).scalars().all()
            return [self._from_row(row, self._load_events(session, row.id)) for row in rows]

    @staticmethod
    def _to_row(task: Task) -> TaskRow:
        return TaskRow(
            id=task.id,
            user_id=task.user_id,
            conversation_id=task.conversation_id,
            referenced_task_id=task.referenced_task_id,
            type=task.type.value,
            status=task.status.value,
            request=task.request,
            result=task.result,
            error=task.error,
            state=task.state,
            audit=task.audit,
            created_at=task.created_at,
            updated_at=task.updated_at,
        )

    @staticmethod
    def _apply_to_row(row: TaskRow, task: Task) -> None:
        row.user_id = task.user_id
        row.conversation_id = task.conversation_id
        row.referenced_task_id = task.referenced_task_id
        row.type = task.type.value
        row.status = task.status.value
        row.request = task.request
        row.result = task.result
        row.error = task.error
        row.state = task.state
        row.audit = task.audit
        row.updated_at = task.updated_at

    @staticmethod
    def _from_row(row: TaskRow, events: list[TaskEvent]) -> Task:
        return Task(
            id=row.id,
            user_id=row.user_id,
            conversation_id=row.conversation_id,
            referenced_task_id=row.referenced_task_id,
            type=TaskType(row.type),
            status=TaskStatus(row.status),
            request=row.request or {},
            result=row.result,
            error=row.error,
            state=row.state,
            audit=row.audit or [],
            events=events,
            created_at=row.created_at,
            updated_at=row.updated_at,
        )

    @staticmethod
    def _event_rows(task: Task) -> list[TaskEventRow]:
        return [
            TaskEventRow(task_id=task.id, seq=event.seq, type=event.type, payload=event.payload, at=task.updated_at)
            for event in task.events
        ]

    @staticmethod
    def _load_events(session: Session, task_id: str) -> list[TaskEvent]:
        rows = (
            session.execute(
                select(TaskEventRow).where(TaskEventRow.task_id == task_id).order_by(TaskEventRow.seq)
            )
            .scalars()
            .all()
        )
        return [TaskEvent(type=row.type, payload=row.payload or {}, seq=row.seq) for row in rows]

    @staticmethod
    def _replace_events(session: Session, task: Task) -> None:
        session.execute(delete(TaskEventRow).where(TaskEventRow.task_id == task.id))
        session.add_all(
            [
                TaskEventRow(
                    task_id=task.id,
                    seq=event.seq,
                    type=event.type,
                    payload=event.payload,
                    at=task.updated_at,
                )
                for event in task.events
            ]
        )


class SqlAlchemyConversationStore:
    def __init__(self, database_url: str = "sqlite:///./codeforge.db") -> None:
        self._session_factory = _make_session_factory(database_url)

    def create(self, conversation: Conversation) -> Conversation:
        with self._session_factory() as session:
            session.add(
                ConversationRow(
                    id=conversation.id,
                    user_id=conversation.user_id,
                    title=conversation.title,
                    repo_path=conversation.repo_path,
                    created_at=conversation.created_at,
                    archived_at=conversation.archived_at,
                )
            )
            session.commit()
        return conversation

    def get(self, conversation_id: str) -> Conversation | None:
        with self._session_factory() as session:
            row = session.get(ConversationRow, conversation_id)
            if row is None:
                return None
            return Conversation(
                id=row.id,
                user_id=row.user_id,
                title=row.title,
                repo_path=row.repo_path,
                created_at=row.created_at,
                archived_at=row.archived_at,
            )

    def list(self, user_id: str) -> list[Conversation]:
        with self._session_factory() as session:
            rows = (
                session.execute(
                    select(ConversationRow).where(ConversationRow.user_id == user_id).order_by(ConversationRow.created_at)
                )
                .scalars()
                .all()
            )
            return [
                Conversation(
                    id=row.id,
                    user_id=row.user_id,
                    title=row.title,
                    repo_path=row.repo_path,
                    created_at=row.created_at,
                    archived_at=row.archived_at,
                )
                for row in rows
            ]

    def update(self, conversation: Conversation) -> None:
        with self._session_factory() as session:
            row = session.get(ConversationRow, conversation.id)
            if row is None:
                session.add(
                    ConversationRow(
                        id=conversation.id,
                        user_id=conversation.user_id,
                        title=conversation.title,
                        repo_path=conversation.repo_path,
                        created_at=conversation.created_at,
                        archived_at=conversation.archived_at,
                    )
                )
            else:
                row.title = conversation.title
                row.repo_path = conversation.repo_path
                row.archived_at = conversation.archived_at
            session.commit()


__all__ = ["SqlAlchemyConversationStore", "SqlAlchemyTaskStore"]
