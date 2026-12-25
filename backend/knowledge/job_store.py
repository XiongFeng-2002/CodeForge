"""IndexJobStore：索引任务持久化（内存 + SQLAlchemy），owner 全程过滤。"""

from __future__ import annotations

import threading
from typing import Protocol

from sqlalchemy.exc import IntegrityError

from backend.db.models import IndexJobRow
from backend.db.sql_store import _make_session_factory
from backend.knowledge.job import IndexJob, JobStatus


class DuplicateActiveJobError(Exception):
    """同一仓库已存在 QUEUED/RUNNING 任务。"""


class JobStore(Protocol):
    def create(self, job: IndexJob) -> IndexJob: ...

    def get(self, job_id: str) -> IndexJob | None: ...

    def update(self, job: IndexJob) -> None: ...

    def find_active_by_repo(self, repo_id: str) -> IndexJob | None: ...

    def list_by_status(self, status: JobStatus) -> list[IndexJob]: ...

    def list_by_repo(self, repo_id: str) -> list[IndexJob]: ...


class InMemoryJobStore:
    def __init__(self) -> None:
        self._jobs: dict[str, IndexJob] = {}
        self._lock = threading.Lock()

    def create(self, job: IndexJob) -> IndexJob:
        with self._lock:
            if self._find_active(job.repo_id) is not None:
                raise DuplicateActiveJobError(job.repo_id)
            self._jobs[job.id] = job
        return job

    def get(self, job_id: str) -> IndexJob | None:
        with self._lock:
            return self._jobs.get(job_id)

    def update(self, job: IndexJob) -> None:
        with self._lock:
            self._jobs[job.id] = job

    def find_active_by_repo(self, repo_id: str) -> IndexJob | None:
        with self._lock:
            return self._find_active(repo_id)

    def list_by_status(self, status: JobStatus) -> list[IndexJob]:
        with self._lock:
            return [job for job in self._jobs.values() if job.status is status]

    def list_by_repo(self, repo_id: str) -> list[IndexJob]:
        with self._lock:
            return [job for job in self._jobs.values() if job.repo_id == repo_id]

    def _find_active(self, repo_id: str) -> IndexJob | None:
        for job in self._jobs.values():
            if (
                job.repo_id == repo_id
                and job.status in {JobStatus.QUEUED, JobStatus.RUNNING}
            ):
                return job
        return None


class SqlAlchemyJobStore:
    def __init__(self, database_url: str = "sqlite:///./codeforge.db") -> None:
        self._session_factory = _make_session_factory(database_url)

    def create(self, job: IndexJob) -> IndexJob:
        with self._session_factory() as session:
            session.add(self._to_row(job))
            try:
                session.commit()
            except IntegrityError as exc:
                raise DuplicateActiveJobError(job.repo_id) from exc
        return job

    def get(self, job_id: str) -> IndexJob | None:
        with self._session_factory() as session:
            row = session.get(IndexJobRow, job_id)
            return self._from_row(row) if row else None

    def update(self, job: IndexJob) -> None:
        with self._session_factory() as session:
            row = session.get(IndexJobRow, job.id)
            if row is None:
                session.add(self._to_row(job))
            else:
                self._apply_to_row(row, job)
            session.commit()

    def find_active_by_repo(self, repo_id: str) -> IndexJob | None:
        from sqlalchemy import or_, select

        with self._session_factory() as session:
            row = (
                session.execute(
                    select(IndexJobRow)
                    .where(
                        IndexJobRow.repo_id == repo_id,
                        or_(
                            IndexJobRow.status == JobStatus.QUEUED.value,
                            IndexJobRow.status == JobStatus.RUNNING.value,
                        ),
                    )
                    .limit(1)
                )
                .scalars()
                .first()
            )
            return self._from_row(row) if row else None

    def list_by_status(self, status: JobStatus) -> list[IndexJob]:
        from sqlalchemy import select

        with self._session_factory() as session:
            rows = (
                session.execute(
                    select(IndexJobRow)
                    .where(IndexJobRow.status == status.value)
                    .order_by(IndexJobRow.created_at)
                )
                .scalars()
                .all()
            )
            return [self._from_row(row) for row in rows]

    def list_by_repo(self, repo_id: str) -> list[IndexJob]:
        from sqlalchemy import select

        with self._session_factory() as session:
            rows = (
                session.execute(
                    select(IndexJobRow)
                    .where(IndexJobRow.repo_id == repo_id)
                    .order_by(IndexJobRow.created_at)
                )
                .scalars()
                .all()
            )
            return [self._from_row(row) for row in rows]

    @staticmethod
    def _to_row(job: IndexJob) -> IndexJobRow:
        return IndexJobRow(
            id=job.id,
            owner=job.owner,
            repo_id=job.repo_id,
            kind=job.kind,
            status=job.status.value,
            attempts=job.attempts,
            max_attempts=job.max_attempts,
            revives=job.revives,
            error=job.error,
            lease_until=job.lease_until,
            created_at=job.created_at,
            updated_at=job.updated_at,
            started_at=job.started_at,
            finished_at=job.finished_at,
        )

    @staticmethod
    def _apply_to_row(row: IndexJobRow, job: IndexJob) -> None:
        row.owner = job.owner
        row.repo_id = job.repo_id
        row.kind = job.kind
        row.status = job.status.value
        row.attempts = job.attempts
        row.max_attempts = job.max_attempts
        row.revives = job.revives
        row.error = job.error
        row.lease_until = job.lease_until
        row.updated_at = job.updated_at
        row.started_at = job.started_at
        row.finished_at = job.finished_at

    @staticmethod
    def _from_row(row: IndexJobRow) -> IndexJob:
        return IndexJob(
            id=row.id,
            owner=row.owner,
            repo_id=row.repo_id,
            kind=row.kind or "index",
            status=JobStatus(row.status),
            attempts=row.attempts,
            max_attempts=row.max_attempts,
            revives=row.revives or 0,
            error=row.error,
            lease_until=row.lease_until,
            created_at=row.created_at,
            updated_at=row.updated_at,
            started_at=row.started_at,
            finished_at=row.finished_at,
        )


__all__ = [
    "DuplicateActiveJobError",
    "InMemoryJobStore",
    "JobStore",
    "SqlAlchemyJobStore",
]
