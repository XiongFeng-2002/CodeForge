"""L0 烟测：递归扫描与入口识别（多文件产物不再误判失败）。"""

from __future__ import annotations

from pathlib import Path

from backend.agents.verify.graph import (
    _detect_entry,
    _iter_python_files,
    _module_name,
    _smoke_check,
)
from backend.harness.permissions.policy import PermissionPolicy
from backend.sandbox.local import LocalSandbox
from backend.tools.builtin_tools import create_default_registry


def _smoke(root: Path) -> dict:
    registry = create_default_registry(sandbox=LocalSandbox())
    return _smoke_check(
        registry, root, PermissionPolicy().allowed_for("verify")
    )


def test_smoke_scans_nested_files_recursively(tmp_path: Path) -> None:
    """产物全放在子目录（根目录没有 .py）也要能通过——修复前会判"无 Python 文件"。"""
    pkg = tmp_path / "auth"
    pkg.mkdir()
    (pkg / "login.py").write_text("def login():\n    return True\n", encoding="utf-8")
    (pkg / "__init__.py").write_text("", encoding="utf-8")

    result = _smoke(tmp_path)
    assert result["returncode"] == 0


def test_smoke_reports_syntax_error_in_nested_file(tmp_path: Path) -> None:
    pkg = tmp_path / "pkg"
    pkg.mkdir()
    (pkg / "broken.py").write_text("def broken(:\n", encoding="utf-8")

    result = _smoke(tmp_path)
    assert result["returncode"] != 0
    assert "broken.py" in result["output"]


def test_smoke_detects_app_py_as_entry(tmp_path: Path) -> None:
    """入口不再写死 main.py：坏 import 会被抓出来。"""
    (tmp_path / "app.py").write_text(
        "import missing_module_xyz\n", encoding="utf-8"
    )
    result = _smoke(tmp_path)
    assert result["returncode"] != 0
    assert "missing_module_xyz" in result["output"]


def test_smoke_uses_pyproject_script_entry(tmp_path: Path) -> None:
    (tmp_path / "pyproject.toml").write_text(
        "[project]\nname = 'demo'\n\n[project.scripts]\ndemo = 'pkg.cli:main'\n",
        encoding="utf-8",
    )
    pkg = tmp_path / "pkg"
    pkg.mkdir()
    (pkg / "__init__.py").write_text("", encoding="utf-8")
    (pkg / "cli.py").write_text("import missing_cli_dep\n", encoding="utf-8")

    result = _smoke(tmp_path)
    assert result["returncode"] != 0
    assert "missing_cli_dep" in result["output"]


def test_smoke_skips_caches_and_dependency_dirs(tmp_path: Path) -> None:
    (tmp_path / "main.py").write_text("print('ok')\n", encoding="utf-8")
    venv = tmp_path / ".venv" / "lib"
    venv.mkdir(parents=True)
    (venv / "broken.py").write_text("def broken(:\n", encoding="utf-8")
    cache = tmp_path / "__pycache__"
    cache.mkdir()
    (cache / "broken.py").write_text("def broken(:\n", encoding="utf-8")

    result = _smoke(tmp_path)
    assert result["returncode"] == 0


def test_smoke_without_python_files_returns_127(tmp_path: Path) -> None:
    (tmp_path / "README.md").write_text("# empty\n", encoding="utf-8")
    result = _smoke(tmp_path)
    assert result["returncode"] == 127
    assert "无 Python 文件" in result["output"]


def test_iter_python_files_excludes_ignored_dirs(tmp_path: Path) -> None:
    (tmp_path / "a.py").write_text("x = 1\n", encoding="utf-8")
    build = tmp_path / "build"
    build.mkdir()
    (build / "b.py").write_text("x = 1\n", encoding="utf-8")
    egg = tmp_path / "demo.egg-info"
    egg.mkdir()
    (egg / "c.py").write_text("x = 1\n", encoding="utf-8")

    names = [
        path.relative_to(tmp_path).as_posix()
        for path in _iter_python_files(tmp_path)
    ]
    assert names == ["a.py"]


def test_module_name_handles_package_entry_files() -> None:
    assert _module_name(Path("main.py")) == "main"
    assert _module_name(Path("pkg/cli.py")) == "pkg.cli"
    assert _module_name(Path("pkg/__main__.py")) == "pkg"
    assert _module_name(Path("pkg/__init__.py")) == "pkg"
    assert _module_name(Path("__init__.py")) is None


def test_detect_entry_falls_back_to_single_top_level_file(tmp_path: Path) -> None:
    (tmp_path / "solver.py").write_text("x = 1\n", encoding="utf-8")
    assert _detect_entry(tmp_path) == tmp_path / "solver.py"


def test_detect_entry_prefers_src_layout(tmp_path: Path) -> None:
    src = tmp_path / "src"
    src.mkdir()
    (src / "main.py").write_text("x = 1\n", encoding="utf-8")
    assert _detect_entry(tmp_path) == src / "main.py"


def test_detect_entry_returns_none_when_ambiguous(tmp_path: Path) -> None:
    (tmp_path / "a.py").write_text("x = 1\n", encoding="utf-8")
    (tmp_path / "b.py").write_text("x = 1\n", encoding="utf-8")
    assert _detect_entry(tmp_path) is None
