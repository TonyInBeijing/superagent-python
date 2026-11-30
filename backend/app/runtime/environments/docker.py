from __future__ import annotations

import asyncio
import logging
import shutil
from collections.abc import AsyncIterator
from typing import Any

from app.runtime.environments.base import EnvironmentPlugin, ProcessHandle, SelfCheckResult
from app.runtime.errors import RuntimeValidationError
from app.runtime.models import EnvironmentCapabilities, ErrorCategory, LaunchSpec
from app.runtime.settings import RuntimeSettings

logger = logging.getLogger("superagent.runtime.docker")


class DockerProcessHandle(ProcessHandle):
    def __init__(
        self,
        container_id: str,
        proc: asyncio.subprocess.Process,
        *,
        attach_proc: asyncio.subprocess.Process | None = None,
    ) -> None:
        self._container_id = container_id
        self._proc = proc  # docker run 前台进程（附带 attach）
        self._stdout_q: asyncio.Queue[bytes | None] = asyncio.Queue()
        self._stderr_q: asyncio.Queue[bytes | None] = asyncio.Queue()
        self._pump_tasks: list[asyncio.Task[None]] = []
        self._removed = False

    def resource_locator(self) -> str:
        return f"container={self._container_id[:12]}"

    def start_pumps(self) -> None:
        assert self._proc.stdout is not None and self._proc.stderr is not None
        self._pump_tasks = [
            asyncio.create_task(self._pump(self._proc.stdout, self._stdout_q)),
            asyncio.create_task(self._pump(self._proc.stderr, self._stderr_q)),
        ]

    async def _pump(self, stream: asyncio.StreamReader, q: asyncio.Queue[bytes | None]) -> None:
        try:
            while True:
                chunk = await stream.read(65536)
                if not chunk:
                    break
                await q.put(chunk)
        finally:
            await q.put(None)

    async def _iter_q(self, q: asyncio.Queue[bytes | None]) -> AsyncIterator[bytes]:
        while True:
            item = await q.get()
            if item is None:
                break
            yield item

    def stdout_chunks(self) -> AsyncIterator[bytes]:
        return self._iter_q(self._stdout_q)

    def stderr_chunks(self) -> AsyncIterator[bytes]:
        return self._iter_q(self._stderr_q)

    async def wait(self) -> int:
        code = await self._proc.wait()
        await asyncio.gather(*self._pump_tasks, return_exceptions=True)
        return code

    async def stop_graceful(self) -> None:
        await _docker_cmd("stop", "-t", "5", self._container_id, check=False)

    async def stop_force(self) -> None:
        await _docker_cmd("kill", self._container_id, check=False)

    async def has_exited(self) -> bool:
        if self._proc.returncode is not None:
            return True
        state = await _docker_inspect_state(self._container_id)
        if state is None:
            return True
        return not bool(state.get("Running"))

    async def cleanup(self) -> bool:
        if not await self.has_exited():
            return False
        if not self._removed:
            await _docker_cmd("rm", "-f", self._container_id, check=False)
            self._removed = True
        return True


class DockerEnvironmentPlugin(EnvironmentPlugin):
    def name(self) -> str:
        return "docker"

    def capabilities(self) -> EnvironmentCapabilities:
        return EnvironmentCapabilities(
            name="docker",
            needs_external_service=True,
            provides_isolation=False,  # 不把容器写成强隔离
            supports_session_resume=False,
        )

    async def self_check(self, settings: RuntimeSettings) -> SelfCheckResult:
        if shutil.which("docker") is None:
            return SelfCheckResult(
                registered=True,
                dependency_available=False,
                config_valid=False,
                details="docker CLI not found",
            )
        code, out, err = await _docker_cmd_capture("info", "--format", "{{.ServerVersion}}")
        if code != 0:
            return SelfCheckResult(
                registered=True,
                dependency_available=False,
                config_valid=False,
                details=f"docker engine unavailable: {(err or out)[:200]}",
            )
        img_code, _, _ = await _docker_cmd_capture(
            "image", "inspect", settings.runtime_docker_image
        )
        image_ok = img_code == 0
        return SelfCheckResult(
            registered=True,
            dependency_available=True,
            config_valid=image_ok,
            details=(
                f"docker engine ok; image={settings.runtime_docker_image} "
                f"present={image_ok}; isolation=not_enterprise"
            ),
        )

    async def start(
        self,
        spec: LaunchSpec,
        *,
        settings: RuntimeSettings,
        start_gate: Any | None = None,
    ) -> ProcessHandle:
        if start_gate is not None:
            await start_gate.wait()

        check = await self.self_check(settings)
        if not check.dependency_available or not check.config_valid:
            raise RuntimeValidationError(
                f"docker environment not ready: {check.details}",
                ErrorCategory.START_FAILED,
            )

        workdir = spec.working_dir_in_env or "/workspace"
        create_args = [
            "create",
            "-i",
            "--network", settings.runtime_docker_network,
            "--user", settings.runtime_docker_user,
            "--memory", settings.runtime_docker_memory,
            "--cpus", settings.runtime_docker_cpus,
            "--workdir", workdir,
            "-v", f"{spec.workspace_path}:{workdir}:rw",
        ]
        for k, v in spec.env.items():
            create_args.extend(["-e", f"{k}={v}"])
        create_args.append(settings.runtime_docker_image)
        create_args.append(spec.program)
        create_args.extend(spec.args)

        code, out, err = await _docker_cmd_capture(*create_args)
        if code != 0:
            raise RuntimeValidationError(
                f"docker create failed: {(err or out)[:300]}",
                ErrorCategory.START_FAILED,
            )
        container_id = out.strip()
        if not container_id:
            raise RuntimeValidationError(
                "docker create returned empty container id",
                ErrorCategory.START_FAILED,
            )

        # 写入 stdin：docker start -i 会 attach；先 start 再 attach 复杂，使用 start -a -i
        proc = await asyncio.create_subprocess_exec(
            "docker",
            "start",
            "-a",
            "-i",
            container_id,
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        if spec.stdin_text is not None and proc.stdin is not None:
            proc.stdin.write(spec.stdin_text.encode("utf-8"))
            await proc.stdin.drain()
        if spec.close_stdin and proc.stdin is not None:
            proc.stdin.close()

        handle = DockerProcessHandle(container_id, proc)
        handle.start_pumps()
        return handle


async def _docker_cmd(*args: str, check: bool = True) -> int:
    code, out, err = await _docker_cmd_capture(*args)
    if check and code != 0:
        logger.warning("docker cmd failed", extra={"error_type": (err or out)[:200]})
    return code


async def _docker_cmd_capture(*args: str) -> tuple[int, str, str]:
    proc = await asyncio.create_subprocess_exec(
        "docker",
        *args,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    out_b, err_b = await proc.communicate()
    return (
        proc.returncode or 0,
        out_b.decode("utf-8", errors="replace"),
        err_b.decode("utf-8", errors="replace"),
    )


async def _docker_inspect_state(container_id: str) -> dict[str, Any] | None:
    code, out, _ = await _docker_cmd_capture(
        "inspect", "-f", "{{.State.Running}}|{{.State.Status}}", container_id
    )
    if code != 0:
        return None
    parts = out.strip().split("|", 1)
    running = parts[0].lower() == "true"
    return {"Running": running, "Status": parts[1] if len(parts) > 1 else ""}
