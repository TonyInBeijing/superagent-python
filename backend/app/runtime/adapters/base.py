from __future__ import annotations

from abc import ABC, abstractmethod
from collections.abc import AsyncIterator
from dataclasses import dataclass, field

from app.runtime.environments.base import ProcessHandle
from app.runtime.models import (
    AdapterCapabilities,
    EnvironmentType,
    LaunchSpec,
    RunEvent,
    RunRequest,
    UsageInfo,
)
from app.runtime.settings import RuntimeSettings


@dataclass
class ParsedCliOutcome:
    """适配器从协议中解析出的终局信息（不含进程退出码裁决）。"""

    result_text: str | None = None
    is_error: bool | None = None
    session_ref: str | None = None
    usage: UsageInfo | None = None
    protocol_error: str | None = None
    events: list[RunEvent] = field(default_factory=list)


class AgentAdapter(ABC):
    @abstractmethod
    def name(self) -> str: ...

    @abstractmethod
    def capabilities(self) -> AdapterCapabilities: ...

    @abstractmethod
    def validate_request(self, request: RunRequest, environment: EnvironmentType) -> None:
        """必需能力不支持时抛错。"""

    @abstractmethod
    def build_launch_spec(
        self,
        request: RunRequest,
        *,
        run_id: str,
        workspace_path: str,
        settings: RuntimeSettings,
        environment: EnvironmentType,
    ) -> LaunchSpec: ...

    @abstractmethod
    def parse_streams(
        self,
        handle: ProcessHandle,
        *,
        run_id: str,
        settings: RuntimeSettings,
        outcome: ParsedCliOutcome,
    ) -> AsyncIterator[RunEvent]:
        """解析 stdout/stderr，产出归一化事件（不含 started/finished），并填充 outcome。"""
