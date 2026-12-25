"""Build Worker：从零生成 / 增量改进双模式，改动基于 git checkpoint 可回退。

职责：需求分析 → 方案设计 → 生成/修改（可选 LLM 自审门）；实现完成后由 Supervisor
委派 Verify 独立验证。结构待实现时按真实复杂度决定，不预置空壳。
"""
