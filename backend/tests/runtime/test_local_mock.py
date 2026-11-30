from __future__ import annotations

import asyncio
from pathlib import Path

import pytest

from app.runtime.errors import RuntimeConflictError, RuntimeValidationError
from app.runtime.manager import RuntimeManager
from app.runtime.models import (
    AgentType,
    EnvironmentType,
    FinalStatus,
    RunEventType,
    RunRequest,
)


def _req(workspace: Path, **kwargs) -> RunRequest:
    data = dict(
        goal="分析会员提醒规则",
        timeout_seconds=30,
        agent_type=AgentType.MOCK,
        environment_type=EnvironmentType.LOCAL,
        workspace_path=str(workspace),
        mock_scenario="success",
    )
    data.update(kwargs)
    return RunRequest(**data)


@pytest.mark.asyncio
async def test_submit_events_and_result(manager: RuntimeManager, workspace: Path):
    handle = await manager.submit(_req(workspace))
    assert handle.run_id

    events = []
    async for ev in handle.events():
        events.append(ev)

    result = await handle.wait_result()
    result2 = await handle.wait_result()
    assert result == result2
    assert result.status == FinalStatus.SUCCEEDED
    assert result.usage is not None and result.usage.is_test_data
    assert result.session_ref and result.session_ref.startswith("mock-sess-")

    types = [e.type for e in events]
    assert types[0] == RunEventType.STARTED
    assert RunEventType.OUTPUT in types
    assert types[-1] == RunEventType.FINISHED
    assert sum(1 for t in types if t == RunEventType.FINISHED) == 1
    assert [e.sequence for e in events] == list(range(1, len(events) + 1))


@pytest.mark.asyncio
async def test_single_event_consumer(manager: RuntimeManager, workspace: Path):
    handle = await manager.submit(_req(workspace))

    async def consume():
        async for _ in handle.events():
            pass

    t = asyncio.create_task(consume())
    await asyncio.sleep(0.05)
    with pytest.raises(RuntimeConflictError):
        async for _ in handle.events():
            pass
    await t
    await handle.wait_result()


@pytest.mark.asyncio
async def test_nonzero_and_result_error(manager: RuntimeManager, workspace: Path):
    h1 = await manager.submit(_req(workspace, mock_scenario="nonzero"))
    async for _ in h1.events():
        pass
    r1 = await h1.wait_result()
    assert r1.status == FinalStatus.FAILED

    h2 = await manager.submit(_req(workspace, mock_scenario="result_error_exit0"))
    async for _ in h2.events():
        pass
    r2 = await h2.wait_result()
    assert r2.status == FinalStatus.FAILED


@pytest.mark.asyncio
async def test_session_resume_local(manager: RuntimeManager, workspace: Path):
    handle = await manager.submit(
        _req(workspace, session_ref="mock-sess-existing")
    )
    async for _ in handle.events():
        pass
    result = await handle.wait_result()
    assert result.status == FinalStatus.SUCCEEDED
    assert result.session_ref == "mock-sess-existing"


@pytest.mark.asyncio
async def test_docker_session_resume_rejected(manager: RuntimeManager, workspace: Path):
    with pytest.raises(RuntimeValidationError):
        await manager.submit(
            _req(
                workspace,
                environment_type=EnvironmentType.DOCKER,
                session_ref="mock-sess-x",
            )
        )


@pytest.mark.asyncio
async def test_unknown_adapter(manager: RuntimeManager, workspace: Path):
    with pytest.raises(RuntimeValidationError):
        await manager.submit(_req(workspace, agent_type=AgentType.CLAUDE_CODE))


@pytest.mark.asyncio
async def test_workspace_outside_root(manager: RuntimeManager, tmp_path: Path):
    outside = tmp_path / "outside"
    outside.mkdir()
    with pytest.raises(RuntimeValidationError):
        await manager.submit(_req(outside))


@pytest.mark.asyncio
async def test_cancel_running(manager: RuntimeManager, workspace: Path):
    handle = await manager.submit(_req(workspace, mock_scenario="hang", timeout_seconds=60))
    # 等到 started
    async def wait_started_then_cancel():
        async for ev in handle.events():
            if ev.type == RunEventType.STARTED:
                await handle.cancel()
            if ev.type == RunEventType.FINISHED:
                break

    await wait_started_then_cancel()
    result = await handle.wait_result()
    assert result.status == FinalStatus.CANCELLED
    await handle.cancel()  # 重复取消


@pytest.mark.asyncio
async def test_timeout(manager: RuntimeManager, workspace: Path):
    handle = await manager.submit(_req(workspace, mock_scenario="hang", timeout_seconds=0.3))
    async for _ in handle.events():
        pass
    result = await handle.wait_result()
    assert result.status == FinalStatus.TIMED_OUT


@pytest.mark.asyncio
async def test_cancel_before_start_with_gate(manager: RuntimeManager, workspace: Path):
    gate = asyncio.Event()
    rid = "gated-cancel"
    manager.set_start_gate(rid, gate)
    handle = await manager.submit(_req(workspace), run_id=rid)
    await handle.cancel()
    gate.set()
    events = []
    async for ev in handle.events():
        events.append(ev)
    result = await handle.wait_result()
    assert result.status == FinalStatus.CANCELLED
    assert result.started_at is None
    assert all(e.type != RunEventType.STARTED for e in events)
    assert sum(1 for e in events if e.type == RunEventType.FINISHED) == 1


@pytest.mark.asyncio
async def test_slow_consumer_still_finishes(manager: RuntimeManager, workspace: Path):
    # 缩小缓冲
    object.__setattr__(manager.settings, "runtime_event_buffer_bytes", 2048)
    handle = await manager.submit(_req(workspace, mock_scenario="flood", timeout_seconds=60))
    await asyncio.sleep(0.5)  # 不读事件，让缓冲填满
    events = []
    async for ev in handle.events():
        events.append(ev)
    result = await handle.wait_result()
    assert result.status == FinalStatus.SUCCEEDED
    assert any(e.truncated for e in events) or events[-1].type == RunEventType.FINISHED
    assert sum(1 for e in events if e.type == RunEventType.FINISHED) == 1


@pytest.mark.asyncio
async def test_cleanup_unconfirmed(manager: RuntimeManager, workspace: Path):
    rid = "cleanup-fail"
    manager.mark_cleanup_unconfirmed(rid)
    handle = await manager.submit(_req(workspace), run_id=rid)
    async for _ in handle.events():
        pass
    result = await handle.wait_result()
    assert result.status == FinalStatus.FAILED
    assert result.error is not None
    assert result.error.category.value == "cleanup_unconfirmed"
    with pytest.raises(RuntimeConflictError):
        await handle.release()


@pytest.mark.asyncio
async def test_release_and_reclaim(manager: RuntimeManager, workspace: Path):
    handle = await manager.submit(_req(workspace))
    async for _ in handle.events():
        pass
    await handle.wait_result()
    await handle.release()
    with pytest.raises(Exception):
        await handle.wait_result()
