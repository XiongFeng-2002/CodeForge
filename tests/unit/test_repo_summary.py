"""repo_summary：仓库结构概览提取与格式化。"""

from __future__ import annotations

from pathlib import Path

from backend.knowledge.repo_summary import build_repo_summary, format_repo_summary


def _sample_repo(tmp_path: Path) -> Path:
    root = tmp_path / "sample"
    (root / "docs").mkdir(parents=True, exist_ok=True)
    (root / "main.py").write_text(
        '"""入口模块。"""\n\n'
        "def run():\n    return 'ok'\n\n"
        "class App:\n    pass\n",
        encoding="utf-8",
    )
    (root / "broken.py").write_text("def run(:\n    pass\n", encoding="utf-8")
    (root / "docs" / "guide.md").write_text(
        "# 使用说明\n\n## 快速开始\n", encoding="utf-8"
    )
    (root / "notes.txt").write_text("第一行\n第二行\n", encoding="utf-8")
    return root


def test_build_repo_summary_extracts_structure(tmp_path) -> None:
    summary = build_repo_summary(_sample_repo(tmp_path))

    assert summary["files"] == ["broken.py", "docs/guide.md", "main.py", "notes.txt"]
    assert {"path": ".", "files": 3} in summary["dirs"]
    assert {"path": "docs", "files": 1} in summary["dirs"]

    entries = {entry["path"]: entry for entry in summary["entries"]}
    main = entries["main.py"]["structure"]
    assert "模块说明：入口模块。" in main
    assert "函数 run" in main
    assert "类 App" in main
    assert "语法错误" in "".join(entries["broken.py"]["structure"])
    assert "使用说明" in entries["docs/guide.md"]["structure"]
    assert "快速开始" in entries["docs/guide.md"]["structure"]
    # 纯文本文件：截取开头几行作为结构
    assert entries["notes.txt"]["structure"]


def test_format_repo_summary_contains_tree_and_truncates(tmp_path) -> None:
    summary = build_repo_summary(_sample_repo(tmp_path))
    text = format_repo_summary(summary, max_entries=1)

    assert "仓库结构概览：" in text
    assert "目录：" in text
    assert "…（共 4 个文件，已截断）" in text


def test_format_repo_summary_includes_all_entries_without_truncation(tmp_path) -> None:
    summary = build_repo_summary(_sample_repo(tmp_path))
    text = format_repo_summary(summary)

    assert "- main.py" in text
    assert "- docs/guide.md" in text
    assert "（共 4 个文件，已截断）" not in text
