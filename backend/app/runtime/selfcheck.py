from __future__ import annotations

from dataclasses import asdict, dataclass

from app.runtime.adapters.registry import AdapterRegistry, build_default_adapter_registry
from app.runtime.environments.registry import (
    EnvironmentRegistry,
    build_default_environment_registry,
)
from app.runtime.settings import RuntimeSettings, get_runtime_settings


@dataclass
class RuntimeSelfCheckReport:
    adapters: list[str]
    environments: list[dict]
    workspace_roots: list[str]
    default_agent: str
    default_environment: str
    notes: list[str]


async def run_self_check(
    *,
    settings: RuntimeSettings | None = None,
    adapters: AdapterRegistry | None = None,
    environments: EnvironmentRegistry | None = None,
) -> RuntimeSelfCheckReport:
    settings = settings or get_runtime_settings()
    adapters = adapters or build_default_adapter_registry()
    environments = environments or build_default_environment_registry()
    env_reports = []
    notes = [
        "default mock+local does not provide isolation",
        "Claude Code adapter is not registered until explicitly implemented",
    ]
    for name in environments.names():
        plugin = environments.get(name)
        check = await plugin.self_check(settings)
        caps = plugin.capabilities()
        env_reports.append(
            {
                "name": name,
                "registered": check.registered,
                "dependency_available": check.dependency_available,
                "config_valid": check.config_valid,
                "details": check.details,
                "provides_isolation": caps.provides_isolation,
                "needs_external_service": caps.needs_external_service,
            }
        )
    return RuntimeSelfCheckReport(
        adapters=adapters.names(),
        environments=env_reports,
        workspace_roots=settings.workspace_roots(),
        default_agent=settings.runtime_default_agent,
        default_environment=settings.runtime_default_environment,
        notes=notes,
    )


def report_as_dict(report: RuntimeSelfCheckReport) -> dict:
    return asdict(report)
