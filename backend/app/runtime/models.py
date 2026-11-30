from __future__ import annotations

from datetime import datetime
from enum import StrEnum
from typing import Any

from pydantic import BaseModel, Field


class AgentType(StrEnum):
    MOCK = "mock"
    # Claude Code 适配见单独询问后再实现
    CLAUDE_CODE = "claude_code"


class EnvironmentType(StrEnum):
    LOCAL = "local"
    DOCKER = "docker"


class RunEventType(StrEnum):
    STARTED = "started"
    OUTPUT = "output"
    USAGE = "usage"
    ERROR = "error"
    FINISHED = "finished"


class FinalStatus(StrEnum):
    SUCCEEDED = "succeeded"
    FAILED = "failed"
    CANCELLED = "cancelled"
    TIMED_OUT = "timed_out"


class InternalRunState(StrEnum):
    CREATED = "created"
    STARTING = "starting"
    RUNNING = "running"
    STOPPING = "stopping"
    FINISHED = "finished"


class ErrorCategory(StrEnum):
    VALIDATION = "validation"
    UNKNOWN_ADAPTER = "unknown_adapter"
    UNKNOWN_ENVIRONMENT = "unknown_environment"
    CAPABILITY = "capability"
    WORKSPACE = "workspace"
    START_FAILED = "start_failed"
    PROTOCOL = "protocol"
    EXECUTION = "execution"
    TIMEOUT = "timeout"
    CANCELLED = "cancelled"
    CLEANUP_UNCONFIRMED = "cleanup_unconfirmed"
    NOT_SUPPORTED = "not_supported"
    INTERNAL = "internal"


class UsageInfo(BaseModel):
    input_tokens: int | None = None
    output_tokens: int | None = None
    cache_tokens: int | None = None
    cost_usd: float | None = None
    cost_source: str | None = None
    is_cumulative: bool | None = None
    is_test_data: bool = False


class RunErrorInfo(BaseModel):
    category: ErrorCategory
    message: str
    resource_may_still_run: bool = False
    resource_locator: str | None = None
    exit_code: int | None = None
    exit_code_unavailable_reason: str | None = None


class RunRequest(BaseModel):
    """控制面提交的运行请求（run_id 由管理器生成）。"""

    goal: str
    timeout_seconds: float = 120.0
    agent_type: AgentType = AgentType.MOCK
    environment_type: EnvironmentType = EnvironmentType.LOCAL
    workspace_path: str
    session_ref: str | None = None
    model_id: str | None = None
    context_materials: list[dict[str, Any]] | None = None
    # Mock 场景注入（仅 mock 适配器识别）
    mock_scenario: str | None = None


class RunEvent(BaseModel):
    run_id: str
    sequence: int
    type: RunEventType
    timestamp: datetime
    text: str | None = None
    usage: UsageInfo | None = None
    error: RunErrorInfo | None = None
    status: FinalStatus | None = None
    truncated: bool = False


class RunResult(BaseModel):
    run_id: str
    status: FinalStatus
    result_text: str | None = None
    started_at: datetime | None = None
    ended_at: datetime | None = None
    session_ref: str | None = None
    usage: UsageInfo | None = None
    error: RunErrorInfo | None = None


class AdapterCapabilities(BaseModel):
    name: str
    supports_model_id: bool = False
    supports_session_resume: bool = False
    supports_config_injection: bool = False
    supports_usage: bool = False


class EnvironmentCapabilities(BaseModel):
    name: str
    needs_external_service: bool = False
    provides_isolation: bool = False
    supports_session_resume: bool = False
    supported_operations: list[str] = Field(
        default_factory=lambda: ["start", "read_output", "cancel", "cleanup"]
    )


class LaunchSpec(BaseModel):
    """适配器生成、环境插件消费的启动描述。不含 shell 拼接。"""

    cli_id: str
    program: str
    args: list[str] = Field(default_factory=list)
    stdin_text: str | None = None
    close_stdin: bool = True
    workspace_path: str
    env: dict[str, str] = Field(default_factory=dict)
    timeout_seconds: float
    working_dir_in_env: str | None = None
