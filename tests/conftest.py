"""测试全局隔离：强制 LLM_PROVIDER=mock 与 RAG_PROVIDER=mock，避免命中 .env 的真实服务。"""

from __future__ import annotations

import datetime
import os
from pathlib import Path

os.environ["LLM_PROVIDER"] = "mock"
os.environ["RAG_PROVIDER"] = "mock"
os.environ["KNOWLEDGE_AUTO_INDEX"] = "false"


def pytest_configure(config) -> None:
    """每次运行使用独立时间戳临时目录，避免跨沙箱会话清理旧目录被拒。"""
    root = Path(".pytest_tmp")
    root.mkdir(parents=True, exist_ok=True)
    base = root / datetime.datetime.now(datetime.UTC).strftime("%Y%m%d-%H%M%S")
    config.option.basetemp = str(base)
