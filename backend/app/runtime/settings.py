from __future__ import annotations

from functools import lru_cache
from pathlib import Path

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict

from app.core.config import ROOT_DIR


class RuntimeSettings(BaseSettings):
    """Runtime 配置；与第 05 节 Settings 同样从仓库根 .env 读取。"""

    model_config = SettingsConfigDict(env_file=ROOT_DIR / ".env", extra="ignore")

    runtime_workspace_roots: str = Field(
        default_factory=lambda: str(ROOT_DIR / "runtime_workspaces")
    )
    runtime_default_agent: str = "mock"
    runtime_default_environment: str = "local"
    runtime_event_buffer_bytes: int = 1_048_576
    runtime_output_chunk_max_bytes: int = 65_536
    runtime_protocol_record_max_bytes: int = 4_194_304
    runtime_graceful_stop_seconds: float = 5.0
    runtime_force_stop_seconds: float = 5.0
    runtime_handle_ttl_seconds: float = 600.0
    runtime_docker_image: str = "superagent-mock-cli:local"
    runtime_docker_network: str = "none"
    runtime_docker_user: str = "1000:1000"
    runtime_docker_memory: str = "256m"
    runtime_docker_cpus: str = "1.0"
    runtime_local_python: str = ""
    runtime_mock_cli_module: str = "app.runtime.mock_cli"
    # Claude Code 相关配置占位；实现前不启用
    runtime_claude_code_bin: str = ""

    def workspace_roots(self) -> list[str]:
        return [p.strip() for p in self.runtime_workspace_roots.split(",") if p.strip()]

    def local_python(self) -> str:
        if self.runtime_local_python:
            return self.runtime_local_python
        import sys

        return sys.executable


@lru_cache
def get_runtime_settings() -> RuntimeSettings:
    return RuntimeSettings()


def ensure_default_workspace_root(settings: RuntimeSettings | None = None) -> Path:
    s = settings or get_runtime_settings()
    roots = s.workspace_roots()
    primary = Path(roots[0]).expanduser()
    primary.mkdir(parents=True, exist_ok=True)
    return primary.resolve()
