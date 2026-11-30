from __future__ import annotations

from pathlib import Path

import pytest

from app.runtime.manager import RuntimeManager
from app.runtime.settings import RuntimeSettings, get_runtime_settings


@pytest.fixture
def workspace_root(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    root = tmp_path / "ws_root"
    root.mkdir()
    monkeypatch.setenv("RUNTIME_WORKSPACE_ROOTS", str(root))
    get_runtime_settings.cache_clear()
    return root


@pytest.fixture
def runtime_settings(workspace_root: Path) -> RuntimeSettings:
    get_runtime_settings.cache_clear()
    return RuntimeSettings(
        runtime_workspace_roots=str(workspace_root),
        runtime_graceful_stop_seconds=0.5,
        runtime_force_stop_seconds=0.5,
        runtime_handle_ttl_seconds=1.0,
        runtime_event_buffer_bytes=64 * 1024,
    )


@pytest.fixture
def manager(runtime_settings: RuntimeSettings) -> RuntimeManager:
    return RuntimeManager(settings=runtime_settings)


@pytest.fixture
def workspace(workspace_root: Path) -> Path:
    ws = workspace_root / "run_ws"
    ws.mkdir()
    return ws
