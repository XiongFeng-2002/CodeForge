"""Eval Harness 任务集：声明式 schema + fixture 构造（M1 种子任务）。

类别：
- assistant_retrieval：对已索引 fixture 仓库跑检索，量 hit@k/MRR；
- build：跑真实 Build→Verify 闭环，判验证通过 + 期望产物存在。
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from enum import Enum
from pathlib import Path


class TaskCategory(str, Enum):
    ASSISTANT_RETRIEVAL = "assistant_retrieval"
    BUILD = "build"


@dataclass(frozen=True, kw_only=True)
class EvalTask:
    id: str
    category: TaskCategory
    description: str
    build_fixture: Callable[[Path], str] | None = None
    message: str
    expected: dict
    real_only: bool = False  # 语义难例：mock 无语义向量，仅真实标定运行
    corpus: str | None = None  # 共享真实语料名（见 corpora.py）；设置后忽略 build_fixture


def _retrieval_fixture(root: Path) -> str:
    root.mkdir(parents=True)
    (root / "math_utils.py").write_text(
        "def retry(call, times=3):\n"
        "    # retrymarker_ab12\n"
        "    for i in range(times):\n"
        "        try:\n"
        "            return call()\n"
        "        except Exception:\n"
        "            pass\n"
        "    raise RuntimeError('failed')\n",
        encoding="utf-8",
    )
    (root / "unrelated.py").write_text(
        "def other():\n"
        "    return 'othermarker_cd34'\n",
        encoding="utf-8",
    )
    (root / "utils.py").write_text(
        "def util():\n"
        "    return 'utilmarker_ef56'\n",
        encoding="utf-8",
    )
    (root / "config.py").write_text(
        "DEFAULT_TIMEOUT = 30  # configmarker_gh78\n",
        encoding="utf-8",
    )
    (root / "cli.py").write_text(
        "def main():\n"
        "    # climarker_ij90\n"
        "    print('ok')\n",
        encoding="utf-8",
    )
    (root / "README.md").write_text("# eval fixture\n", encoding="utf-8")
    return str(root)


def _build_fixture(root: Path) -> str:
    root.mkdir(parents=True)
    return str(root)


def _semantic_fixture(root: Path) -> str:
    """语义难例：同主题成对文件，query 用中文自然语言、代码为英文，
    词面不重叠，逼出真实 embedding/rerank 的语义判别力。"""
    root.mkdir(parents=True)
    (root / "network.py").write_text(
        "import time\n"
        "\n"
        "def fetch(url: str) -> str:\n"
        "    ...\n"
        "\n"
        "def request_with_backoff(url: str, max_attempts: int = 4) -> str:\n"
        "    delay = 1\n"
        "    for attempt in range(max_attempts):\n"
        "        try:\n"
        "            return fetch(url)\n"
        "        except ConnectionError:\n"
        "            time.sleep(delay)\n"
        "            delay *= 2\n"
        "    raise RuntimeError('upstream still down')\n",
        encoding="utf-8",
    )
    (root / "fallback.py").write_text(
        "def call_with_fallback(url: str) -> str:\n"
        "    cached = cache_get(url)\n"
        "    if cached:\n"
        "        return cached\n"
        "    try:\n"
        "        return fetch(url)\n"
        "    except ConnectionError:\n"
        "        return serve_stale(cached)\n",
        encoding="utf-8",
    )
    (root / "normalize.py").write_text(
        "def normalize(value: str) -> str:\n"
        "    cleaned = ''.join(ch for ch in value if ch.isalnum())\n"
        "    return cleaned.lower()\n",
        encoding="utf-8",
    )
    (root / "prettify.py").write_text(
        "def prettify(value: str) -> str:\n"
        "    return value.strip().title()\n",
        encoding="utf-8",
    )
    (root / "scheduler.py").write_text(
        "def run_every(seconds: int):\n"
        "    def decorator(fn):\n"
        "        start_periodic_timer(fn, seconds)\n"
        "        return fn\n"
        "    return decorator\n",
        encoding="utf-8",
    )
    (root / "run_once.py").write_text(
        "def run_later(fn, delay_seconds: int) -> None:\n"
        "    single_shot_timer(delay_seconds, fn).start()\n",
        encoding="utf-8",
    )
    (root / "auth.py").write_text(
        "def issue_token(identity: str) -> str:\n"
        "    return sign(identity, secret())\n",
        encoding="utf-8",
    )
    (root / "logger.py").write_text(
        "def log_error(message: str) -> None:\n"
        "    emit(level='error', message=message)\n",
        encoding="utf-8",
    )
    return str(root)


REGISTRY: list[EvalTask] = [
    EvalTask(
        id="retrieval_retry_utils",
        category=TaskCategory.ASSISTANT_RETRIEVAL,
        description="检索应命中包含 retrymarker 的 math_utils.py",
        build_fixture=_retrieval_fixture,
        message="retrymarker_ab12",
        expected={"rel_paths": ["math_utils.py"]},
    ),
    EvalTask(
        id="retrieval_unrelated_marker",
        category=TaskCategory.ASSISTANT_RETRIEVAL,
        description="检索应命中包含 othermarker 的 unrelated.py",
        build_fixture=_retrieval_fixture,
        message="othermarker_cd34",
        expected={"rel_paths": ["unrelated.py"]},
    ),
    EvalTask(
        id="retrieval_util_marker",
        category=TaskCategory.ASSISTANT_RETRIEVAL,
        description="检索应命中 utils.py",
        build_fixture=_retrieval_fixture,
        message="utilmarker_ef56",
        expected={"rel_paths": ["utils.py"]},
    ),
    EvalTask(
        id="retrieval_config_marker",
        category=TaskCategory.ASSISTANT_RETRIEVAL,
        description="检索应命中 config.py",
        build_fixture=_retrieval_fixture,
        message="configmarker_gh78",
        expected={"rel_paths": ["config.py"]},
    ),
    EvalTask(
        id="retrieval_cli_marker",
        category=TaskCategory.ASSISTANT_RETRIEVAL,
        description="检索应命中 cli.py",
        build_fixture=_retrieval_fixture,
        message="climarker_ij90",
        expected={"rel_paths": ["cli.py"]},
    ),
    EvalTask(
        id="retrieval_readme_fixture",
        category=TaskCategory.ASSISTANT_RETRIEVAL,
        description="检索应命中 README.md",
        build_fixture=_retrieval_fixture,
        message="eval fixture",
        expected={"rel_paths": ["README.md"]},
    ),
    EvalTask(
        id="build_weather_script",
        category=TaskCategory.BUILD,
        description="Build 生成项目并通过 Verify 独立验证",
        build_fixture=_build_fixture,
        message="帮我实现一个天气提醒脚本",
        expected={"files": ["main.py", "README.md"], "verify_passed": True},
    ),
    EvalTask(
        id="build_todo_cli",
        category=TaskCategory.BUILD,
        description="Build 生成待办 CLI 并通过 Verify",
        build_fixture=_build_fixture,
        message="帮我实现一个待办清单 CLI",
        expected={"files": ["main.py", "README.md"], "verify_passed": True},
    ),
    EvalTask(
        id="build_calculator_service",
        category=TaskCategory.BUILD,
        description="Build 生成计算器服务并通过 Verify",
        build_fixture=_build_fixture,
        message="帮我实现一个简易计算器服务",
        expected={"files": ["main.py", "README.md"], "verify_passed": True},
    ),
    EvalTask(
        id="build_notes_app",
        category=TaskCategory.BUILD,
        description="Build 生成记事本应用并通过 Verify",
        build_fixture=_build_fixture,
        message="帮我实现一个命令行记事本应用",
        expected={"files": ["main.py", "README.md"], "verify_passed": True},
    ),
    # ---- 语义难例（real_only）：mock 无语义向量，仅真实标定运行 ----
    EvalTask(
        id="retrieval_semantic_backoff",
        category=TaskCategory.ASSISTANT_RETRIEVAL,
        description="自然语言问重试退避，应命中 network.py 而非 fallback.py",
        build_fixture=_semantic_fixture,
        message="上游服务不稳定时应该退避等待并重试请求，而不是直接放弃，"
        "这个处理逻辑在哪个文件里？",
        expected={"rel_paths": ["network.py"]},
        real_only=True,
    ),
    EvalTask(
        id="retrieval_semantic_normalize",
        category=TaskCategory.ASSISTANT_RETRIEVAL,
        description="自然语言问字符串规整，应命中 normalize.py",
        build_fixture=_semantic_fixture,
        message="比较两个字符串之前要先去掉符号和空格并统一成小写，"
        "这个规整逻辑放在哪个文件？",
        expected={"rel_paths": ["normalize.py"]},
        real_only=True,
    ),
    EvalTask(
        id="retrieval_semantic_periodic",
        category=TaskCategory.ASSISTANT_RETRIEVAL,
        description="自然语言问周期调度，应命中 scheduler.py 而非 run_once.py",
        build_fixture=_semantic_fixture,
        message="我想每隔固定时间自动执行一次清理任务，周期调度的入口定义在哪个文件？",
        expected={"rel_paths": ["scheduler.py"]},
        real_only=True,
    ),
]

# 企业化 P0：真实代码金标 query 集（共享语料，一次索引批量检索）
from backend.evaluation.enterprise_tasks import ENTERPRISE_TASKS

REGISTRY.extend(ENTERPRISE_TASKS)

# Agent 端到端评测任务集（真实 LLM + Verify 客观执行，real_only）
from backend.evaluation.agent_tasks import AGENT_TASKS

REGISTRY.extend(AGENT_TASKS)


__all__ = [
    "AGENT_TASKS",
    "ENTERPRISE_TASKS",
    "REGISTRY",
    "EvalTask",
    "TaskCategory",
]
