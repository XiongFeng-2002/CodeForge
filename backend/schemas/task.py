"""API 请求 / 响应模型（Pydantic）。"""

from __future__ import annotations

from pydantic import BaseModel, Field


class TaskCreate(BaseModel):
    message: str = Field(..., description="用户输入")
    repo_path: str | None = None
    task_type_hint: str | None = None
    metadata: dict | None = None


class ResumeRequest(BaseModel):
    reply: dict = Field(..., description="用户对交付交互 / 审批的回复（结构化）")


class TaskEventOut(BaseModel):
    type: str
    payload: dict
    seq: int


class TaskOut(BaseModel):
    id: str
    type: str
    status: str
    request: dict
    result: dict | None = None
    error: str | None = None
    events: list[TaskEventOut]
