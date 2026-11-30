from __future__ import annotations

from abc import ABC, abstractmethod
from collections.abc import AsyncIterator
from dataclasses import dataclass

from app.runtime.models import EnvironmentCapabilities, LaunchSpec
from app.runtime.settings import RuntimeSettings


@dataclass
class SelfCheckResult:
    registered: bool = True
    dependency_available: bool = False
    config_valid: bool = False
    details: str = ""


class ProcessHandle(ABC):
    @abstractmethod
    def resource_locator(self) -> str:
        """可定位的进程或容器信息（脱敏）。"""

    @abstractmethod
    def stdout_chunks(self) -> AsyncIterator[bytes]: ...

    @abstractmethod
    def stderr_chunks(self) -> AsyncIterator[bytes]: ...

    @abstractmethod
    async def wait(self) -> int:
        """等待退出并返回退出码。"""

    @abstractmethod
    async def stop_graceful(self) -> None: ...

    @abstractmethod
    async def stop_force(self) -> None: ...

    @abstractmethod
    async def has_exited(self) -> bool:
        """是否已确认进程/容器退出（不执行破坏性清理）。"""

    @abstractmethod
    async def cleanup(self) -> bool:
        """确认退出并清理；返回是否确认已退出。"""


class EnvironmentPlugin(ABC):
    @abstractmethod
    def name(self) -> str: ...

    @abstractmethod
    def capabilities(self) -> EnvironmentCapabilities: ...

    @abstractmethod
    async def self_check(self, settings: RuntimeSettings) -> SelfCheckResult: ...

    @abstractmethod
    async def start(
        self,
        spec: LaunchSpec,
        *,
        settings: RuntimeSettings,
        start_gate: object | None = None,
    ) -> ProcessHandle:
        """
        启动 CLI 进程。
        start_gate: 测试用同步屏障；若提供，须在真正创建进程前 await start_gate.wait()。
        """
