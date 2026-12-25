"""企业化 P0：真实代码语料快照。

评测集不再使用手写玩具 fixture，而是从项目真实源码复制出一个"快照"，
query 金标指向快照内的真实文件。快照在每次运行时重建（隔离、不污染
源码树），同一次运行内一个语料只索引一遍，多条 query 共享同一索引——
对应企业"固定语料快照 + query-gold 对"的评测形态。
"""

from __future__ import annotations

import shutil
from pathlib import Path

# backend/ 包根目录（本文件位于 backend/evaluation/corpora.py）
_BACKEND_ROOT = Path(__file__).resolve().parents[1]

# 语料名 -> 相对 backend/ 的源路径列表；目录整体复制（忽略缓存产物）。
CORPUS_SPECS: dict[str, list[str]] = {
    "backend_knowledge": ["config.py", "knowledge"],
}


def build_corpus(name: str, root: Path) -> str:
    """把选定的真实源码复制为语料快照，返回快照根目录。

    快照内部保留 backend/ 相对层级（如 backend/knowledge/indexing/engine.py），
    与真实仓库的 rel_path 一致，便于金标标注与人工核查。
    """
    if name not in CORPUS_SPECS:
        if name.startswith("synthetic:"):
            # synthetic:<spec>:<seed>：确定性生成合成仓库（gold 注入器产物）
            from backend.evaluation.synthetic.corpus import (
                build_synthetic_corpus,
            )

            rest = name[len("synthetic:") :]
            spec, _, seed_text = rest.rpartition(":")
            if not spec or not seed_text.isdigit():
                raise KeyError(f"非法合成语料名: {name}")
            return build_synthetic_corpus(
                spec, root, seed=int(seed_text)
            )[0]
        raise KeyError(f"未知语料: {name}（可用: {sorted(CORPUS_SPECS)}）")
    root = Path(root)
    backend_dst = root / "backend"
    for rel in CORPUS_SPECS[name]:
        src = _BACKEND_ROOT / rel
        dst = backend_dst / rel
        if not src.exists():
            raise FileNotFoundError(f"语料源不存在: {src}")
        if src.is_dir():
            if dst.exists():
                shutil.rmtree(dst)
            shutil.copytree(
                src,
                dst,
                ignore=shutil.ignore_patterns("__pycache__", "*.pyc"),
            )
        else:
            dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(src, dst)
    return str(root)


__all__ = ["CORPUS_SPECS", "build_corpus"]
