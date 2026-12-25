# CodeForge 后端镜像：FastAPI + Celery worker/beat 共用。
# 构建：docker build -t codeforge-backend .（或直接用 docker compose app profile）
FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1

# git：知识库 git 拉取式 diff 需要（演示种子仓库无 .git 时仅走全扫兜底）
RUN apt-get update \
    && apt-get install -y --no-install-recommends git \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app

COPY pyproject.toml README.md ./
COPY backend ./backend
# 种子演示仓库：容器内注册路径 /app/demo_repo
COPY demo_repo ./demo_repo
COPY demo_qdrant_repo ./demo_qdrant_repo

RUN pip install -e ".[api,queue,qdrant,cache]"

EXPOSE 8000
CMD ["python", "-m", "backend.main"]
