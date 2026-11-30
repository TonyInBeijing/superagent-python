from __future__ import annotations

import asyncio
import shutil
from pathlib import Path

import pytest

from app.runtime.manager import RuntimeManager
from app.runtime.models import AgentType, EnvironmentType, FinalStatus, RunEventType, RunRequest
from app.runtime.settings import RuntimeSettings


def _docker_ready(settings: RuntimeSettings) -> bool:
    if shutil.which("docker") is None:
        return False
    import subprocess

    info = subprocess.run(
        ["docker", "info"],
        capture_output=True,
        text=True,
        timeout=10,
    )
    if info.returncode != 0:
        return False
    img = subprocess.run(
        ["docker", "image", "inspect", settings.runtime_docker_image],
        capture_output=True,
        text=True,
        timeout=10,
    )
    return img.returncode == 0


@pytest.fixture
def docker_settings(workspace_root: Path) -> RuntimeSettings:
    return RuntimeSettings(
        runtime_workspace_roots=str(workspace_root),
        runtime_graceful_stop_seconds=2.0,
        runtime_force_stop_seconds=2.0,
        runtime_docker_image="superagent-mock-cli:local",
        runtime_docker_network="none",
    )


@pytest.mark.asyncio
async def test_docker_mock_success(docker_settings: RuntimeSettings, workspace: Path):
    if not _docker_ready(docker_settings):
        pytest.skip(
            "Docker Engine 或镜像 superagent-mock-cli:local 不可用；"
            "构建: docker build -f docker/mock-cli/Dockerfile -t superagent-mock-cli:local ."
        )

    manager = RuntimeManager(settings=docker_settings)
    handle = await manager.submit(
        RunRequest(
            goal="分析会员提醒规则",
            timeout_seconds=60,
            agent_type=AgentType.MOCK,
            environment_type=EnvironmentType.DOCKER,
            workspace_path=str(workspace),
            mock_scenario="success",
        )
    )
    events = []
    async for ev in handle.events():
        events.append(ev)
    result = await handle.wait_result()
    assert result.status == FinalStatus.SUCCEEDED
    assert events[0].type == RunEventType.STARTED
    assert events[-1].type == RunEventType.FINISHED
