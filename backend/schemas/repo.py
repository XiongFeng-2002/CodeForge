"""仓库 API 请求模型。"""

from __future__ import annotations

from pydantic import BaseModel, Field


class RepoCreate(BaseModel):
    name: str | None = Field(default=None, description="仓库名，缺省取目录名")
    repo_path: str = Field(..., description="本地代码仓库绝对路径")


class RepoSearchRequest(BaseModel):
    query: str = Field(..., min_length=1, max_length=500, description="检索问题")
    top_k: int = Field(default=5, ge=1, le=20, description="返回条数")
    use_rerank: bool = Field(default=True, description="是否启用 reranker 精排")


__all__ = ["RepoCreate", "RepoSearchRequest"]
