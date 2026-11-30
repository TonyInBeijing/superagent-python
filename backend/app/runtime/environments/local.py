from __future__ import annotations

import asyncio
import os
import signal
from collections.abc import AsyncIterator
from typing import Any

from app.runtime.environments.base import EnvironmentPlugin, ProcessHandle, SelfCheckResult
from app.runtime.errors import RuntimeValidationError
from app.runtime.models import EnvironmentCapabilities, ErrorCategory, LaunchSpec
from app.runtime.settings import RuntimeSettings

# 启动进程所需的最小系统变量
_SYSTEM_ENV_ALLOW = ("PATH", "HOME", "USER", "LANG", "LC_ALL", "LC_CTYPE", "TZ", "TERM")


class LocalProcessHandle(ProcessHandle):
    def __init__(self, proc: asyncio.subprocess.Process, *, pgid: int | None) -> None:
        self._proc = proc
        self._pgid = pgid
        self._stdout_q: asyncio.Queue[bytes | None] = asyncio.Queue()
        self._stderr_q: asyncio.Queue[bytes | None] = asyncio.Queue()
        self._pump_tasks: list[asyncio.Task[None]] = []
        self._waited = False
        self._exit_code: int | None = None

    def resource_locator(self) -> str:
        return f"pid={self._proc.pid} pgid={self._pgid}"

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
        if self._waited:
            assert self._exit_code is not None
            return self._exit_code
        code = await self._proc.wait()
        self._exit_code = code
        self._waited = True
        await asyncio.gather(*self._pump_tasks, return_exceptions=True)
        return code

    def _signal_group(self, sig: signal.Signals) -> None:
        if self._pgid is not None:
            try:
                os.killpg(self._pgid, sig)
                return
            except ProcessLookupError:
                return
            except PermissionError:
                pass
        if self._proc.returncode is None:
            try:
                self._proc.send_signal(sig)
            except ProcessLookupError:
                pass

    async def stop_graceful(self) -> None:
        self._signal_group(signal.SIGTERM)

    async def stop_force(self) -> None:
        self._signal_group(signal.SIGKILL)

    async def has_exited(self) -> bool:
        return self._proc.returncode is not None

    async def cleanup(self) -> bool:
        if self._proc.returncode is not None:
            await asyncio.gather(*self._pump_tasks, return_exceptions=True)
            return True
        return False


class LocalEnvironmentPlugin(EnvironmentPlugin):
    def name(self) -> str:
        return "local"

    def capabilities(self) -> EnvironmentCapabilities:
        return EnvironmentCapabilities(
            name="local",
            needs_external_service=False,
            provides_isolation=False,
            supports_session_resume=True,
        )

    async def self_check(self, settings: RuntimeSettings) -> SelfCheckResult:
        python = settings.local_python()
        ok = os.path.isfile(python) and os.access(python, os.X_OK)
        return SelfCheckResult(
            registered=True,
            dependency_available=ok,
            config_valid=ok,
            details=f"local python={python} available={ok}; isolation=false",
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

        env = {k: os.environ[k] for k in _SYSTEM_ENV_ALLOW if k in os.environ}
        env.update(spec.env)
        cwd = spec.working_dir_in_env or spec.workspace_path

        try:
            proc = await asyncio.create_subprocess_exec(
                spec.program,
                *spec.args,
                stdin=asyncio.subprocess.PIPE,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
                cwd=cwd,
                env=env,
                start_new_session=True,
            )
        except FileNotFoundError as exc:
            raise RuntimeValidationError(
                f"failed to start local process: {exc}", ErrorCategory.START_FAILED
            ) from exc
        except OSError as exc:
            raise RuntimeValidationError(
                f"failed to start local process: {exc}", ErrorCategory.START_FAILED
            ) from exc

        pgid: int | None
        try:
            pgid = os.getpgid(proc.pid)
        except OSError:
            pgid = None

        if spec.stdin_text is not None and proc.stdin is not None:
            proc.stdin.write(spec.stdin_text.encode("utf-8"))
            await proc.stdin.drain()
        if spec.close_stdin and proc.stdin is not None:
            proc.stdin.close()

        handle = LocalProcessHandle(proc, pgid=pgid)
        handle.start_pumps()
        return handle
