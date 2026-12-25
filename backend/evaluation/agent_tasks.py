"""Agent 端到端评测任务集（真实 LLM + Verify 客观执行，real_only）。

设计口径：
- 需求必须导向"可客观验证的具体行为"：Verify 会设计 pytest 并真实执行，
  测试会按需求调用 run() 的明确签名与示例断言——fallback hello 项目无法通过，
  通过率真实反映 Agent 的生成能力；
- 分层：L1 单函数基础行为 → L2 边界条件 → L3 多断言/结构化返回；
- real_only=True：mock 回归不跑这些任务（mock LLM 无法满足具体行为测试）。
"""

from __future__ import annotations

from pathlib import Path

from backend.evaluation.tasks import EvalTask, TaskCategory


def _empty_fixture(root: Path) -> str:
    root.mkdir(parents=True, exist_ok=True)
    return str(root)


AGENT_TASKS: list[EvalTask] = [
    # ---------- L1 单函数基础行为 ----------
    EvalTask(
        id="agent_word_counter",
        category=TaskCategory.BUILD,
        description="L1 单词计数：run(text) 按空格返回英文单词个数",
        message=(
            "写一个 Python 脚本项目。main.py 中定义 run(text)，"
            "返回字符串中英文单词的个数（按空格分隔）。"
            "示例：run('hello world') 应返回 2，run('a') 应返回 1，"
            "run('') 应返回 0。README.md 写简短使用文档。"
        ),
        build_fixture=_empty_fixture,
        expected={"files": ["main.py", "README.md"], "verify_passed": True},
        real_only=True,
    ),
    EvalTask(
        id="agent_calculator",
        category=TaskCategory.BUILD,
        description="L1 计算器：run(a,b,op) 四则运算，除零抛 ValueError",
        message=(
            "写一个 Python 脚本项目。main.py 中定义 run(a, b, operator)，"
            "operator 为 '+','-','*','/' 之一，返回对应运算结果；"
            "除数为 0 时抛出 ValueError。示例：run(2, 3, '+') 应返回 5，"
            "run(6, 2, '/') 应返回 3.0。README.md 写简短使用文档。"
        ),
        build_fixture=_empty_fixture,
        expected={"files": ["main.py", "README.md"], "verify_passed": True},
        real_only=True,
    ),
    EvalTask(
        id="agent_temperature",
        category=TaskCategory.BUILD,
        description="L1 温度换算：run(celsius) 返回华氏度",
        message=(
            "写一个 Python 脚本项目。main.py 中定义 run(celsius)，"
            "把摄氏温度转换为华氏温度，公式为 celsius * 9 / 5 + 32。"
            "示例：run(0) 应约等于 32.0，run(100) 应约等于 212.0。"
            "README.md 写简短使用文档。"
        ),
        build_fixture=_empty_fixture,
        expected={"files": ["main.py", "README.md"], "verify_passed": True},
        real_only=True,
    ),
    # ---------- L2 边界条件 ----------
    EvalTask(
        id="agent_discount",
        category=TaskCategory.BUILD,
        description="L2 满减边界：run(price) 满 100 打 9 折，否则原价",
        message=(
            "写一个 Python 脚本项目。main.py 中定义 run(price)，"
            "计算折后价：价格大于等于 100 时打 9 折，否则原价。"
            "示例：run(99.9) 应返回 99.9（不打折），run(100) 应返回 90.0，"
            "run(200) 应返回 180.0。README.md 写简短使用文档。"
        ),
        build_fixture=_empty_fixture,
        expected={"files": ["main.py", "README.md"], "verify_passed": True},
        real_only=True,
    ),
    EvalTask(
        id="agent_dedupe_sort",
        category=TaskCategory.BUILD,
        description="L2 去重排序：run(numbers) 返回升序去重列表",
        message=(
            "写一个 Python 脚本项目。main.py 中定义 run(numbers)，"
            "接收整数列表，返回去重后按升序排列的新列表。"
            "示例：run([3, 1, 2, 1]) 应返回 [1, 2, 3]，run([]) 应返回 []。"
            "README.md 写简短使用文档。"
        ),
        build_fixture=_empty_fixture,
        expected={"files": ["main.py", "README.md"], "verify_passed": True},
        real_only=True,
    ),
    # ---------- L3 结构化返回 / 多断言 ----------
    EvalTask(
        id="agent_log_stats",
        category=TaskCategory.BUILD,
        description="L3 日志统计：run(lines) 返回 ERROR 行数与总行数",
        message=(
            "写一个 Python 脚本项目。main.py 中定义 run(lines)，"
            "接收字符串列表（每行一条日志），返回字典 {'total': 总行数, "
            "'errors': 包含 'ERROR' 的行数}。示例：run(['INFO ok', "
            "'ERROR boom']) 应返回 {'total': 2, 'errors': 1}。"
            "README.md 写简短使用文档。"
        ),
        build_fixture=_empty_fixture,
        expected={"files": ["main.py", "README.md"], "verify_passed": True},
        real_only=True,
    ),
]


__all__ = ["AGENT_TASKS"]
