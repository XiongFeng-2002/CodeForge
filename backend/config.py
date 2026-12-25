"""CodeForge 运行时配置（约定：全项目唯一配置入口）。

配置按职责分组（LLM / API / Task / Sandbox / RAG），环境变量前缀分别为 LLM_ /
API_ / TASK_ / SANDBOX_ / RAG_，统一从项目根目录 .env 加载。各模块不得自行读取
os.environ。
"""

from __future__ import annotations

from pydantic_settings import BaseSettings, SettingsConfigDict


class LLMSettings(BaseSettings):
    """LLM 供应商配置。provider=mock 用于无网开发与评测。"""

    model_config = SettingsConfigDict(env_prefix="LLM_", env_file=".env", extra="ignore")

    provider: str = "mock"
    api_key: str | None = None
    base_url: str | None = None
    model_id: str | None = None
    timeout: int = 60
    temperature: float = 0.2
    max_tokens: int | None = None
    # Qwen3 系默认 thinking 模式极慢：短输出/改写任务应关闭（实测 16s -> 1s）
    disable_thinking: bool = False


class APISettings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="API_", env_file=".env", extra="ignore")

    host: str = "127.0.0.1"
    port: int = 8000


class TaskSettings(BaseSettings):
    """任务级防护：移交次数上限与重试上限。"""

    model_config = SettingsConfigDict(env_prefix="TASK_", env_file=".env", extra="ignore")

    # 全局移交上限：Build↔Verify 重试循环一轮要 2 次移交（最多 3 次验证 = 5 次），留余量防失控
    max_handoffs: int = 6
    max_retries: int = 2
    recursion_limit: int = 100


class SandboxSettings(BaseSettings):
    """执行沙箱：默认 docker（容器隔离，docker-py 管理生命周期）。

    local 仅用于没有 Docker 的开发/测试环境，且**必须显式设置**——它不提供隔离，
    其验证结果不得作为隔离证据；docker 不可用时不会静默降级。
    """

    model_config = SettingsConfigDict(env_prefix="SANDBOX_", env_file=".env", extra="ignore")

    mode: str = "docker"
    image: str = "codeforge-sandbox:latest"
    timeout: int = 60
    memory_mb: int = 512
    cpus: float = 1.0
    network_disabled: bool = True


class RAGSettings(BaseSettings):
    """知识库 RAG：embedding / rerank 推理走托管 API（硅基流动等 OpenAI-compatible 服务）。

    provider=mock 用于无网开发与评测；真实推理时 provider=siliconflow，
    reranker_enabled 控制查询阶段是否启用重排（关闭则按融合分降级排序）。
    """

    model_config = SettingsConfigDict(env_prefix="RAG_", env_file=".env", extra="ignore")

    provider: str = "mock"
    base_url: str | None = None
    api_key: str | None = None
    embedding_model: str = "BAAI/bge-m3"
    reranker_model: str = "BAAI/bge-reranker-v2-m3"
    reranker_enabled: bool = False
    vector_store: str = "qdrant"  # qdrant（默认，服务化） | chroma（可选，嵌入式）
    qdrant_url: str = "http://localhost:6333"
    qdrant_api_key: str | None = None
    timeout: int = 60


class QuerySettings(BaseSettings):
    """查询理解（query rewriting 实验）独立模型配置。

    默认全空：查询理解复用主 LLM（LLMSettings）。填 QUERY_BASE_URL /
    QUERY_API_KEY / QUERY_MODEL_ID 后，改写/查询理解走独立便宜小模型，
    与对话主模型分层，控制成本与延迟（EVAL_ENTERPRISE.md 7.1）。
    """

    model_config = SettingsConfigDict(env_prefix="QUERY_", env_file=".env", extra="ignore")

    provider: str | None = None
    api_key: str | None = None
    base_url: str | None = None
    model_id: str | None = None
    timeout: int = 60
    temperature: float = 0.0
    max_tokens: int | None = 256
    # 查询理解是低难度短输出，默认关闭 Qwen3 thinking（实测 16s -> 1s）
    disable_thinking: bool = True


class MCPSettings(BaseSettings):
    """MCP Server 接入开关：暴露 ToolRegistry 只读工具为 MCP 协议端点。"""

    model_config = SettingsConfigDict(env_prefix="MCP_", env_file=".env", extra="ignore")

    enabled: bool = True


class SearchSettings(BaseSettings):
    """Web 搜索（plan 联网调研）：provider 抽象 + 独立 key 配置。

    provider=none 或未配 key 时搜索工具不注册（fail-closed），避免假数据污染规划。
    """

    model_config = SettingsConfigDict(
        env_prefix="SEARCH_", env_file=".env", extra="ignore"
    )

    provider: str = "none"  # none | tavily
    api_key: str | None = None
    base_url: str | None = None  # 可选：覆盖官方端点（自建兼容网关）
    max_results: int = 5
    timeout: int = 10


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    llm: LLMSettings = LLMSettings()
    api: APISettings = APISettings()
    task: TaskSettings = TaskSettings()
    sandbox: SandboxSettings = SandboxSettings()
    rag: RAGSettings = RAGSettings()
    query: QuerySettings = QuerySettings()
    mcp: MCPSettings = MCPSettings()
    search: SearchSettings = SearchSettings()
    # 原型默认 SQLite 文件（重启数据仍在）；生产切 PostgreSQL（DATABASE_URL 环境变量）
    database_url: str = "sqlite:///./codeforge.db"
    # 任务工作区根目录（每任务一个隔离子目录）
    workspace_root: str = ".workspaces"
    # 任务工作区保留期（缓存目录兜底回收）：失败任务 / 等待交付确认的任务
    workspace_failed_ttl_seconds: int = 24 * 3600
    workspace_pending_ttl_seconds: int = 7 * 24 * 3600
    # 知识库索引根目录（每用户每仓库一个独立索引文件）
    knowledge_root: str = ".knowledge"
    # 注册仓库后自动提交后台索引（测试可关，保证确定性）
    knowledge_auto_index: bool = True
    # Redis（evidence cache；后续事件总线/限流复用）
    redis_url: str = "redis://localhost:6379/0"
    # 索引任务投递：false = 进程内线程池（默认）；true = Celery + RabbitMQ
    knowledge_broker_enabled: bool = False
    rabbitmq_url: str = "amqp://guest:guest@localhost:5672/"


_default_settings: Settings | None = None


def get_settings() -> Settings:
    """返回进程级默认配置（测试可构造 Settings 覆盖）。"""
    global _default_settings
    if _default_settings is None:
        _default_settings = Settings()
    return _default_settings


__all__ = [
    "APISettings",
    "LLMSettings",
    "MCPSettings",
    "QuerySettings",
    "RAGSettings",
    "SearchSettings",
    "Settings",
    "TaskSettings",
    "get_settings",
]
