from __future__ import annotations

from app.runtime.environments.base import EnvironmentPlugin
from app.runtime.environments.docker import DockerEnvironmentPlugin
from app.runtime.environments.local import LocalEnvironmentPlugin
from app.runtime.errors import RuntimeValidationError
from app.runtime.models import ErrorCategory


class EnvironmentRegistry:
    def __init__(self) -> None:
        self._plugins: dict[str, EnvironmentPlugin] = {}

    def register(self, plugin: EnvironmentPlugin) -> None:
        self._plugins[plugin.name()] = plugin

    def get(self, name: str) -> EnvironmentPlugin:
        plugin = self._plugins.get(name)
        if plugin is None:
            raise RuntimeValidationError(
                f"unknown environment plugin: {name}",
                ErrorCategory.UNKNOWN_ENVIRONMENT,
            )
        return plugin

    def names(self) -> list[str]:
        return sorted(self._plugins)


def build_default_environment_registry() -> EnvironmentRegistry:
    registry = EnvironmentRegistry()
    registry.register(LocalEnvironmentPlugin())
    registry.register(DockerEnvironmentPlugin())
    return registry
