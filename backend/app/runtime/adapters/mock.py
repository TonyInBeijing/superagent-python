from __future__ import annotations

import json
import os
from collections.abc import AsyncIterator
from datetime import datetime, timezone
from pathlib import Path

from app.runtime.adapters.base import AgentAdapter, ParsedCliOutcome
from app.runtime.environments.base import ProcessHandle
from app.runtime.errors import CapabilityError, NotSupportedError
from app.runtime.models import (
    AdapterCapabilities,
    EnvironmentType,
    ErrorCategory,
    LaunchSpec,
    RunErrorInfo,
    RunEvent,
    RunEventType,
    RunRequest,
    UsageInfo,
)
from app.runtime.settings import RuntimeSettings
from app.runtime.stream_util import LineAssembler, merge_byte_streams


class MockAgentAdapter(AgentAdapter):
    """测试替身适配器；不代表真实 Claude Code / 其他 CLI。"""

    def name(self) -> str:
        return "mock"

    def capabilities(self) -> AdapterCapabilities:
        return AdapterCapabilities(
            name="mock",
            supports_model_id=False,
            supports_session_resume=True,
            supports_config_injection=False,
            supports_usage=True,
        )

    def validate_request(self, request: RunRequest, environment: EnvironmentType) -> None:
        caps = self.capabilities()
        if request.model_id and not caps.supports_model_id:
            raise CapabilityError("mock adapter does not support model_id")
        if request.session_ref and environment == EnvironmentType.DOCKER:
            raise NotSupportedError(
                "docker environment does not support CLI session resume in this lesson"
            )
        if request.context_materials and not caps.supports_config_injection:
            raise CapabilityError("mock adapter does not support context_materials injection")

    def build_launch_spec(
        self,
        request: RunRequest,
        *,
        run_id: str,
        workspace_path: str,
        settings: RuntimeSettings,
        environment: EnvironmentType,
    ) -> LaunchSpec:
        scenario = request.mock_scenario or "success"
        env = {
            "MOCK_CLI_SCENARIO": scenario,
            "MOCK_CLI_RUN_ID": run_id,
            "PYTHONUNBUFFERED": "1",
        }
        if request.session_ref:
            env["MOCK_CLI_SESSION_REF"] = request.session_ref

        if environment == EnvironmentType.LOCAL:
            program = settings.local_python()
            args = ["-m", settings.runtime_mock_cli_module]
            workdir = workspace_path
            # 工作区 cwd 下需能 import app.*
            backend_root = str(Path(__file__).resolve().parents[3])
            existing = os.environ.get("PYTHONPATH", "")
            env["PYTHONPATH"] = (
                backend_root if not existing else backend_root + os.pathsep + existing
            )
        else:
            program = "python"
            args = ["-m", settings.runtime_mock_cli_module]
            workdir = "/workspace"
            env["PYTHONPATH"] = "/opt/superagent"

        return LaunchSpec(
            cli_id="mock",
            program=program,
            args=args,
            stdin_text=request.goal,
            close_stdin=True,
            workspace_path=workspace_path,
            env=env,
            timeout_seconds=request.timeout_seconds,
            working_dir_in_env=workdir,
        )

    async def parse_streams(
        self,
        handle: ProcessHandle,
        *,
        run_id: str,
        settings: RuntimeSettings,
        outcome: ParsedCliOutcome,
    ) -> AsyncIterator[RunEvent]:
        assembler = LineAssembler(max_record_bytes=settings.runtime_protocol_record_max_bytes)
        async for source, chunk in merge_byte_streams(handle.stdout_chunks(), handle.stderr_chunks()):
            try:
                lines = assembler.feed(chunk)
            except ValueError as exc:
                outcome.protocol_error = str(exc)
                yield RunEvent(
                    run_id=run_id,
                    sequence=0,
                    type=RunEventType.ERROR,
                    timestamp=_now(),
                    error=RunErrorInfo(
                        category=ErrorCategory.PROTOCOL,
                        message=str(exc),
                    ),
                )
                return

            for line in lines:
                event = self._parse_line(
                    run_id, line, source=source, settings=settings, outcome=outcome
                )
                if event is not None:
                    yield event

        try:
            rest = assembler.flush()
        except ValueError as exc:
            outcome.protocol_error = str(exc)
            yield RunEvent(
                run_id=run_id,
                sequence=0,
                type=RunEventType.ERROR,
                timestamp=_now(),
                error=RunErrorInfo(category=ErrorCategory.PROTOCOL, message=str(exc)),
            )
            return

        for line in rest:
            event = self._parse_line(
                run_id, line, source="stdout", settings=settings, outcome=outcome
            )
            if event is not None:
                yield event

    def _parse_line(
        self,
        run_id: str,
        line: str,
        *,
        source: str,
        settings: RuntimeSettings,
        outcome: ParsedCliOutcome,
    ) -> RunEvent | None:
        line = line.strip()
        if not line:
            return None
        try:
            data = json.loads(line)
        except json.JSONDecodeError:
            if source == "stderr":
                text = line
                raw = text.encode("utf-8")
                truncated = len(raw) > settings.runtime_output_chunk_max_bytes
                if truncated:
                    text = raw[: settings.runtime_output_chunk_max_bytes].decode(
                        "utf-8", errors="ignore"
                    )
                return RunEvent(
                    run_id=run_id,
                    sequence=0,
                    type=RunEventType.OUTPUT,
                    timestamp=_now(),
                    text=text,
                    truncated=truncated,
                )
            outcome.protocol_error = "invalid JSON line from mock CLI"
            return RunEvent(
                run_id=run_id,
                sequence=0,
                type=RunEventType.ERROR,
                timestamp=_now(),
                error=RunErrorInfo(
                    category=ErrorCategory.PROTOCOL,
                    message="invalid JSON line from mock CLI",
                ),
            )

        if not isinstance(data, dict):
            return None

        etype = data.get("type")
        if etype == "output":
            text = str(data.get("text", ""))
            raw = text.encode("utf-8")
            truncated = len(raw) > settings.runtime_output_chunk_max_bytes
            if truncated:
                text = raw[: settings.runtime_output_chunk_max_bytes].decode(
                    "utf-8", errors="ignore"
                )
            return RunEvent(
                run_id=run_id,
                sequence=0,
                type=RunEventType.OUTPUT,
                timestamp=_now(),
                text=text,
                truncated=truncated,
            )
        if etype == "usage":
            usage = UsageInfo(
                input_tokens=data.get("input_tokens"),
                output_tokens=data.get("output_tokens"),
                cache_tokens=data.get("cache_tokens"),
                cost_usd=data.get("cost_usd"),
                cost_source=data.get("cost_source", "mock_test"),
                is_cumulative=data.get("is_cumulative", True),
                is_test_data=True,
            )
            # 最终累计用量以最后一次为准，不把中间累计再相加
            if usage.is_cumulative:
                outcome.usage = usage
            elif outcome.usage is None:
                outcome.usage = usage
            else:
                outcome.usage = UsageInfo(
                    input_tokens=_add_opt(outcome.usage.input_tokens, usage.input_tokens),
                    output_tokens=_add_opt(outcome.usage.output_tokens, usage.output_tokens),
                    cache_tokens=_add_opt(outcome.usage.cache_tokens, usage.cache_tokens),
                    cost_usd=_add_opt_float(outcome.usage.cost_usd, usage.cost_usd),
                    cost_source=usage.cost_source or outcome.usage.cost_source,
                    is_cumulative=False,
                    is_test_data=True,
                )
            return RunEvent(
                run_id=run_id,
                sequence=0,
                type=RunEventType.USAGE,
                timestamp=_now(),
                usage=usage,
            )
        if etype == "result":
            text = data.get("result")
            if text is None:
                text = data.get("text")
            outcome.result_text = None if text is None else str(text)
            if "is_error" in data:
                outcome.is_error = bool(data["is_error"])
            if data.get("session_ref"):
                outcome.session_ref = str(data["session_ref"])
            if text is not None:
                return RunEvent(
                    run_id=run_id,
                    sequence=0,
                    type=RunEventType.OUTPUT,
                    timestamp=_now(),
                    text=str(text),
                )
            return None
        if etype == "error":
            return RunEvent(
                run_id=run_id,
                sequence=0,
                type=RunEventType.ERROR,
                timestamp=_now(),
                error=RunErrorInfo(
                    category=ErrorCategory.EXECUTION,
                    message=str(data.get("message", "mock CLI error")),
                ),
            )
        return None


def _add_opt(a: int | None, b: int | None) -> int | None:
    if a is None and b is None:
        return None
    return (a or 0) + (b or 0)


def _add_opt_float(a: float | None, b: float | None) -> float | None:
    if a is None and b is None:
        return None
    return (a or 0.0) + (b or 0.0)


def _now() -> datetime:
    return datetime.now(timezone.utc)
