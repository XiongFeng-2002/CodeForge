"""Verify 图状态：验收标准、测试计划、预期结果、执行结果与报告。"""

from __future__ import annotations

from typing import TypedDict


class VerifyState(TypedDict, total=False):
    """Verify Worker 的状态。"""

    acceptance_criteria: list[str]  # Supervisor 委派时给出的验收标准
    test_plan: list[dict]  # 测试用例设计：{id, description, inputs, expected}
    test_files: list[str]  # 写入工作区的测试文件（相对路径）
    execution: dict  # 沙箱执行结果：{returncode, output, timed_out}
    comparisons: list[dict]  # 逐条比对：{test_id, expected, actual, passed}
    report: dict  # 证据报告：{passed_count, failed_count, summary, evidence}
