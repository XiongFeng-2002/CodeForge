"""意图路由：规则实现（零 LLM 成本），task_type_hint 显式覆盖。

规则优先级：hint > 错误/调试关键词 > 构建关键词 > assistant（兜底）。
后续可替换为 LLM 路由，接口不变：route(message, request) -> agent_name。
"""

from __future__ import annotations

AGENT_NAMES = frozenset({"build", "verify", "assistant"})

# 仓库概览类短语：带"功能/模块"词会命中 BUILD_WORDS，需在 build 判断前拉回 assistant。
# 只收录"问全貌"的组合词，避免"实现 XX 功能/模块"这类 build 请求被误路由。
OVERVIEW_WORDS = (
    "有哪些功能", "有什么功能", "有哪些模块", "有什么模块",
    "模块有哪些", "功能有哪些", "什么功能", "什么模块",
    "功能模块", "模块划分", "模块列表", "模块组成", "功能组成",
    "目录结构", "仓库结构", "项目概览", "仓库概览", "overview", "architecture",
)

# 问答意图关键词：描述性提问优先路由到 Assistant（检索举证）
ASSISTANT_WORDS = (
    "介绍", "解释", "是什么", "做什么", "讲讲", "怎么", "为什么", "这个项目",
    "目录结构", "how", "what",
    *OVERVIEW_WORDS,
)

# 验证类关键词：测试 / 验证 / 检查，以及错误 / 修复类请求
# （bug 报告由 Verify 负责复现并产出证据报告，Debug 按需另行启用）
VERIFY_WORDS = (
    "报错", "错误", "异常", "修复", "排查", "崩溃", "挂", "失败", "bug",
    "traceback", "valueerror", "typeerror", "keyerror", "not found",
    "测试", "验证", "用例", "边界", "检查", "复现", "比对", "test", "verify",
)
# 构建类关键词（实现 / 开发 / 功能）
BUILD_WORDS = (
    "实现", "开发", "模块", "功能", "添加", "新建", "创建", "重构", "优化",
    "设计", "编写", "生成", "改进", "增加",
)


class RuleIntentRouter:
    """基于关键词的意图路由。"""

    def route(self, message: str, request: dict | None = None) -> str:
        hint = (request or {}).get("task_type_hint")
        if hint:
            normalized = str(hint).strip().lower()
            if normalized in AGENT_NAMES:
                return normalized

        lowered = (message or "").lower()
        if any(word in lowered for word in ASSISTANT_WORDS):
            return "assistant"
        if any(word in lowered for word in VERIFY_WORDS):
            return "verify"
        if any(word in lowered for word in BUILD_WORDS):
            return "build"
        return "assistant"
