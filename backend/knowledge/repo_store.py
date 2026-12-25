"""RepoStore：仓库注册与查询（SQLAlchemy / 内存）。"""

from __future__ import annotations

import threading
from typing import Protocol

from backend.db.models import RepoRow
from backend.db.sql_store import _make_session_factory
from backend.knowledge.repo import Repo, RepoStatus


class RepoStore(Protocol):
    def create(self, repo: Repo) -> Repo: ...

    def get(self, repo_id: str) -> Repo | None: ...

    def update(self, repo: Repo) -> None: ...

    def list(self, user_id: str) -> list[Repo]: ...

    def list_all(self) -> list[Repo]: ...

    def delete(self, repo_id: str) -> bool: ...

    def find_by_path(self, user_id: str, repo_path: str) -> Repo | None: ...


class SqlAlchemyRepoStore:
    def __init__(self, database_url: str = "sqlite:///./codeforge.db") -> None:
        self._session_factory = _make_session_factory(database_url)

    def create(self, repo: Repo) -> Repo:
        with self._session_factory() as session:
            session.add(self._to_row(repo))
            session.commit()
        return repo

    def get(self, repo_id: str) -> Repo | None:
        with self._session_factory() as session:
            row = session.get(RepoRow, repo_id)
            return self._from_row(row) if row else None

    def update(self, repo: Repo) -> None:
        with self._session_factory() as session:
            row = session.get(RepoRow, repo.id)
            if row is None:
                session.add(self._to_row(repo))
            else:
                row.name = repo.name
                row.repo_path = repo.repo_path
                row.status = repo.status.value
                row.source = repo.source
                row.source_task_id = repo.source_task_id
                row.version = repo.version
                row.file_count = repo.file_count
                row.error = repo.error
                row.updated_at = repo.updated_at
            session.commit()

    def list(self, user_id: str) -> list[Repo]:
        from sqlalchemy import select

        with self._session_factory() as session:
            rows = (
                session.execute(
                    select(RepoRow).where(RepoRow.user_id == user_id).order_by(RepoRow.created_at)
                )
                .scalars()
                .all()
            )
            return [self._from_row(row) for row in rows]

    def list_all(self) -> list[Repo]:
        from sqlalchemy import select

        with self._session_factory() as session:
            rows = (
                session.execute(select(RepoRow).order_by(RepoRow.created_at))
                .scalars()
                .all()
            )
            return [self._from_row(row) for row in rows]

    def delete(self, repo_id: str) -> bool:
        from sqlalchemy import delete

        with self._session_factory() as session:
            result = session.execute(delete(RepoRow).where(RepoRow.id == repo_id))
            session.commit()
            return result.rowcount > 0

    def find_by_path(self, user_id: str, repo_path: str) -> Repo | None:
        from sqlalchemy import select

        with self._session_factory() as session:
            row = (
                session.execute(
                    select(RepoRow).where(
                        RepoRow.user_id == user_id, RepoRow.repo_path == repo_path
                    )
                )
                .scalars()
                .first()
            )
            return self._from_row(row) if row else None

    @staticmethod
    def _to_row(repo: Repo) -> RepoRow:
        return RepoRow(
            id=repo.id,
            user_id=repo.user_id,
            name=repo.name,
            repo_path=repo.repo_path,
            status=repo.status.value,
            source=repo.source,
            source_task_id=repo.source_task_id,
            version=repo.version,
            file_count=repo.file_count,
            error=repo.error,
            created_at=repo.created_at,
            updated_at=repo.updated_at,
        )

    @staticmethod
    def _from_row(row: RepoRow) -> Repo:
        return Repo(
            id=row.id,
            user_id=row.user_id,
            name=row.name,
            repo_path=row.repo_path,
            status=RepoStatus(row.status),
            source=row.source or "local",
            source_task_id=row.source_task_id,
            version=row.version or 1,
            file_count=row.file_count,
            error=row.error,
            created_at=row.created_at,
            updated_at=row.updated_at,
        )


class InMemoryRepoStore:
    def __init__(self) -> None:
        self._repos: dict[str, Repo] = {}
        self._lock = threading.Lock()

    def create(self, repo: Repo) -> Repo:
        with self._lock:
            self._repos[repo.id] = repo
        return repo

    def get(self, repo_id: str) -> Repo | None:
        with self._lock:
            return self._repos.get(repo_id)

    def update(self, repo: Repo) -> None:
        with self._lock:
            self._repos[repo.id] = repo

    def list(self, user_id: str) -> list[Repo]:
        with self._lock:
            return [r for r in self._repos.values() if r.user_id == user_id]

    def list_all(self) -> list[Repo]:
        with self._lock:
            return sorted(self._repos.values(), key=lambda repo: repo.created_at)

    def delete(self, repo_id: str) -> bool:
        with self._lock:
            return self._repos.pop(repo_id, None) is not None

    def find_by_path(self, user_id: str, repo_path: str) -> Repo | None:
        with self._lock:
            for repo in self._repos.values():
                if repo.user_id == user_id and repo.repo_path == repo_path:
                    return repo
        return None


__all__ = ["InMemoryRepoStore", "RepoStore", "SqlAlchemyRepoStore"]
