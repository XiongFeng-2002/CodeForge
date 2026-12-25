"""MemoryStore：owner 强制过滤的记忆条目读写（Protocol + 内存 + SQLAlchemy）。"""

from __future__ import annotations

import threading
from typing import Protocol

from backend.db.models import MemoryRow
from backend.db.sql_store import _make_session_factory
from backend.memory.entry import MemoryEntry, MemoryKind, MemoryStatus


class MemoryStore(Protocol):
    def create(self, entry: MemoryEntry) -> MemoryEntry: ...

    def get(self, entry_id: str) -> MemoryEntry | None: ...

    def update(self, entry: MemoryEntry) -> None: ...

    def list(
        self,
        owner: str,
        kind: MemoryKind | None = None,
        status: MemoryStatus = MemoryStatus.ACTIVE,
    ) -> list[MemoryEntry]: ...

    def list_all(
        self,
        status: MemoryStatus = MemoryStatus.ACTIVE,
    ) -> list[MemoryEntry]: ...


class InMemoryMemoryStore:
    def __init__(self) -> None:
        self._entries: dict[str, MemoryEntry] = {}
        self._lock = threading.Lock()

    def create(self, entry: MemoryEntry) -> MemoryEntry:
        with self._lock:
            self._entries[entry.id] = entry
        return entry

    def get(self, entry_id: str) -> MemoryEntry | None:
        with self._lock:
            return self._entries.get(entry_id)

    def update(self, entry: MemoryEntry) -> None:
        with self._lock:
            self._entries[entry.id] = entry

    def list(
        self,
        owner: str,
        kind: MemoryKind | None = None,
        status: MemoryStatus = MemoryStatus.ACTIVE,
    ) -> list[MemoryEntry]:
        with self._lock:
            return [
                entry
                for entry in self._entries.values()
                if entry.owner == owner
                and entry.status == status
                and (kind is None or entry.kind == kind)
            ]

    def list_all(
        self,
        status: MemoryStatus = MemoryStatus.ACTIVE,
    ) -> list[MemoryEntry]:
        with self._lock:
            return [
                entry
                for entry in self._entries.values()
                if entry.status == status
            ]


class SqlAlchemyMemoryStore:
    def __init__(self, database_url: str = "sqlite:///./codeforge.db") -> None:
        self._session_factory = _make_session_factory(database_url)

    def create(self, entry: MemoryEntry) -> MemoryEntry:
        with self._session_factory() as session:
            session.add(self._to_row(entry))
            session.commit()
        return entry

    def get(self, entry_id: str) -> MemoryEntry | None:
        with self._session_factory() as session:
            row = session.get(MemoryRow, entry_id)
            return self._from_row(row) if row else None

    def update(self, entry: MemoryEntry) -> None:
        with self._session_factory() as session:
            row = session.get(MemoryRow, entry.id)
            if row is None:
                session.add(self._to_row(entry))
            else:
                self._apply_to_row(row, entry)
            session.commit()

    def list(
        self,
        owner: str,
        kind: MemoryKind | None = None,
        status: MemoryStatus = MemoryStatus.ACTIVE,
    ) -> list[MemoryEntry]:
        from sqlalchemy import select

        with self._session_factory() as session:
            query = select(MemoryRow).where(
                MemoryRow.owner == owner,
                MemoryRow.status == status.value,
            )
            if kind is not None:
                query = query.where(MemoryRow.kind == kind.value)
            rows = session.execute(query.order_by(MemoryRow.updated_at)).scalars().all()
            return [self._from_row(row) for row in rows]

    def list_all(
        self,
        status: MemoryStatus = MemoryStatus.ACTIVE,
    ) -> list[MemoryEntry]:
        from sqlalchemy import select

        with self._session_factory() as session:
            rows = (
                session.execute(
                    select(MemoryRow)
                    .where(MemoryRow.status == status.value)
                    .order_by(MemoryRow.updated_at)
                )
                .scalars()
                .all()
            )
            return [self._from_row(row) for row in rows]

    @staticmethod
    def _to_row(entry: MemoryEntry) -> MemoryRow:
        return MemoryRow(
            id=entry.id,
            owner=entry.owner,
            kind=entry.kind.value,
            status=entry.status.value,
            topic=entry.topic,
            title=entry.title,
            content=entry.content,
            payload=entry.payload,
            source=entry.source,
            scope_repo_id=entry.scope_repo_id,
            scope_conversation_id=entry.scope_conversation_id,
            task_id=entry.task_id,
            version=entry.version,
            supersedes_id=entry.supersedes_id,
            expires_at=entry.expires_at,
            created_at=entry.created_at,
            updated_at=entry.updated_at,
        )

    @staticmethod
    def _apply_to_row(row: MemoryRow, entry: MemoryEntry) -> None:
        row.owner = entry.owner
        row.kind = entry.kind.value
        row.status = entry.status.value
        row.topic = entry.topic
        row.title = entry.title
        row.content = entry.content
        row.payload = entry.payload
        row.source = entry.source
        row.scope_repo_id = entry.scope_repo_id
        row.scope_conversation_id = entry.scope_conversation_id
        row.task_id = entry.task_id
        row.version = entry.version
        row.supersedes_id = entry.supersedes_id
        row.expires_at = entry.expires_at
        row.created_at = entry.created_at
        row.updated_at = entry.updated_at

    @staticmethod
    def _from_row(row: MemoryRow) -> MemoryEntry:
        return MemoryEntry(
            id=row.id,
            owner=row.owner,
            kind=MemoryKind(row.kind),
            status=MemoryStatus(row.status),
            topic=row.topic,
            title=row.title,
            content=row.content,
            payload=row.payload or {},
            source=row.source,
            scope_repo_id=row.scope_repo_id,
            scope_conversation_id=row.scope_conversation_id,
            task_id=row.task_id,
            version=row.version,
            supersedes_id=row.supersedes_id,
            expires_at=row.expires_at,
            created_at=row.created_at,
            updated_at=row.updated_at,
        )


__all__ = ["InMemoryMemoryStore", "MemoryStore", "SqlAlchemyMemoryStore"]
