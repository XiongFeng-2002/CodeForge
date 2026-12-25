"""合成评测集（代码定位能力）：语料生成器 + gold 注入 + query 合成。"""

from backend.evaluation.synthetic.corpus import (
    GoldTarget,
    build_synthetic_corpus,
)

__all__ = ["GoldTarget", "build_synthetic_corpus"]
