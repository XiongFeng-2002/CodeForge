"""CodeForge FastAPI 入口。

启动（推荐）：python -m backend.main / codeforge-api / uvicorn backend.main:app
开发热重载：python -m backend.main --reload（改代码自动重启，无需手动停启）
也支持直接运行本文件：python backend/main.py（引导脚本会把项目根目录加入 sys.path）
"""

from __future__ import annotations

import sys
from pathlib import Path

# 直接运行 backend/main.py 时，sys.path[0] 是 backend/ 目录，找不到顶层 backend 包；
# 这里把项目根目录补进 sys.path，保证两种启动方式都能 import backend.*
if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import uvicorn

from backend.api.app import create_app
from backend.config import get_settings

app = create_app()


def main() -> None:
    api_settings = get_settings().api
    reload = "--reload" in sys.argv
    uvicorn.run(
        "backend.main:app",
        host=api_settings.host,
        port=api_settings.port,
        reload=reload,
    )


if __name__ == "__main__":
    main()
