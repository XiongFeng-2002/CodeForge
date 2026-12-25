"""沙箱测试：Local 执行判定 + 工厂严格模式（docker 不可用不静默降级）。"""

from __future__ import annotations

import pytest

import backend.sandbox.factory as factory_module
from backend.sandbox.base import SandboxUnavailableError, sandbox_backend
from backend.sandbox.docker import DockerSandbox
from backend.sandbox.factory import create_sandbox
from backend.sandbox.local import LocalSandbox

_DOCKER_OK = factory_module._docker_available()


def test_local_sandbox_passes(tmp_path) -> None:
    (tmp_path / "test_ok.py").write_text("def test_ok():\n    assert True\n", encoding="utf-8")
    sandbox = LocalSandbox()
    result = sandbox.run(tmp_path, ["python", "-m", "pytest", "-q"])
    assert result.passed is True
    assert result.returncode == 0


def test_local_sandbox_fails_with_evidence(tmp_path) -> None:
    (tmp_path / "test_bad.py").write_text("def test_bad():\n    assert False\n", encoding="utf-8")
    sandbox = LocalSandbox()
    result = sandbox.run(tmp_path, ["python", "-m", "pytest", "-q"])
    assert result.passed is False
    assert result.returncode != 0
    assert "assert False" in result.output


def test_local_sandbox_times_out(tmp_path) -> None:
    (tmp_path / "test_slow.py").write_text(
        "import time\n\ndef test_slow():\n    time.sleep(10)\n", encoding="utf-8"
    )
    sandbox = LocalSandbox()
    result = sandbox.run(tmp_path, ["python", "-m", "pytest", "-q"], timeout=1)
    assert result.timed_out is True
    assert result.passed is False


def test_factory_docker_unavailable_raises_instead_of_falling_back(monkeypatch) -> None:
    """安全约定：配了 docker 但守护进程不可用时必须报错，不能悄悄用 local。"""
    monkeypatch.setattr(factory_module, "_docker_available", lambda: False)
    with pytest.raises(SandboxUnavailableError) as excinfo:
        create_sandbox(mode="docker")
    assert "Docker 守护进程不可用" in str(excinfo.value)
    assert "SANDBOX_MODE=local" in str(excinfo.value)


def test_factory_docker_available_returns_docker(monkeypatch) -> None:
    monkeypatch.setattr(factory_module, "_docker_available", lambda: True)
    monkeypatch.setattr(factory_module, "_image_available", lambda image: True)
    sandbox = create_sandbox(mode="docker", image="img:1")
    assert isinstance(sandbox, DockerSandbox)
    assert sandbox.image == "img:1"


def test_factory_docker_missing_image_raises_with_build_hint(monkeypatch) -> None:
    monkeypatch.setattr(factory_module, "_docker_available", lambda: True)
    monkeypatch.setattr(factory_module, "_image_available", lambda image: False)
    with pytest.raises(SandboxUnavailableError) as excinfo:
        create_sandbox(mode="docker", image="codeforge-sandbox:latest")
    message = str(excinfo.value)
    assert "沙箱镜像不存在" in message
    assert "docker build -t codeforge-sandbox:latest infra/sandbox" in message


def test_factory_local_mode_returns_local() -> None:
    assert isinstance(create_sandbox(mode="local"), LocalSandbox)


def test_factory_default_mode_is_docker(monkeypatch) -> None:
    """默认必须是容器隔离；docker 不可用时直接失败（而不是返回 LocalSandbox）。"""
    monkeypatch.setattr(factory_module, "_docker_available", lambda: False)
    with pytest.raises(SandboxUnavailableError):
        create_sandbox()


def test_factory_local_mode_logs_warning(monkeypatch, caplog) -> None:
    with caplog.at_level("WARNING"):
        create_sandbox(mode="local")
    assert any(
        "未使用独立容器隔离" in record.getMessage() for record in caplog.records
    )


def test_sandbox_backend_label() -> None:
    assert sandbox_backend(LocalSandbox()) == "local"
    assert sandbox_backend(DockerSandbox(image="codeforge-sandbox:latest")) == "docker"

    class CustomSandbox:
        pass

    assert sandbox_backend(CustomSandbox()) == "customsandbox"


@pytest.mark.skipif(not _DOCKER_OK, reason="Docker daemon 不可用")
def test_docker_sandbox_runs_pytest_in_container(tmp_path) -> None:
    (tmp_path / "main.py").write_text("def run():\n    return 'ok'\n", encoding="utf-8")
    (tmp_path / "test_main.py").write_text(
        "import main\n\ndef test_run():\n    assert main.run() == 'ok'\n", encoding="utf-8"
    )
    sandbox = DockerSandbox()
    result = sandbox.run(tmp_path, ["python", "-m", "pytest", "-q"], timeout=60)
    assert result.passed is True
    assert result.returncode == 0


@pytest.mark.skipif(not _DOCKER_OK, reason="Docker daemon 不可用")
def test_docker_sandbox_cleanup_orphans(tmp_path) -> None:
    """孤儿容器（带 codeforge.sandbox 标签）应能被 cleanup 回收。"""
    sandbox = DockerSandbox()
    # 造一个一直 sleep 的容器（标签同款），然后 cleanup
    import docker

    client = docker.from_env()
    container = client.containers.run(
        sandbox.image,
        ["python", "-c", "import time; time.sleep(30)"],
        detach=True,
        labels={"codeforge.sandbox": "true"},
    )
    try:
        assert sandbox.cleanup_orphans() >= 1
    finally:
        try:
            container.remove(force=True)
        except Exception:  # noqa: BLE001, S110
            pass
