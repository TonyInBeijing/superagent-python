from __future__ import annotations

from app.runtime.adapters.base import AgentAdapter
from app.runtime.adapters.mock import MockAgentAdapter
from app.runtime.errors import RuntimeValidationError
from app.runtime.models import ErrorCategory


class AdapterRegistry:
    def __init__(self) -> None:
        self._adapters: dict[str, AgentAdapter] = {}

    def register(self, adapter: AgentAdapter) -> None:
        self._adapters[adapter.name()] = adapter

    def get(self, name: str) -> AgentAdapter:
        adapter = self._adapters.get(name)
        if adapter is None:
            raise RuntimeValidationError(
                f"unknown agent adapter: {name}", ErrorCategory.UNKNOWN_ADAPTER
            )
        return adapter

    def names(self) -> list[str]:
        return sorted(self._adapters)


def build_default_adapter_registry() -> AdapterRegistry:
    registry = AdapterRegistry()
    registry.register(MockAgentAdapter())
    # Claude Code 适配器：按用户指示实现前不注册
    return registry
