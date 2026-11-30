from __future__ import annotations

import asyncio
import logging
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any

from app.runtime.adapters.base import AgentAdapter, ParsedCliOutcome
from app.runtime.adapters.registry import AdapterRegistry, build_default_adapter_registry
from app.runtime.environments.base import EnvironmentPlugin, ProcessHandle
from app.runtime.environments.registry import (
    EnvironmentRegistry,
    build_default_environment_registry,
)
from app.runtime.errors import RuntimeConflictError, RuntimeNotFoundError, RuntimeValidationError
from app.runtime.event_buffer import BoundedEventBuffer
from app.runtime.models import (
    ErrorCategory,
    FinalStatus,
    InternalRunState,
    RunErrorInfo,
    RunEvent,
    RunEventType,
    RunRequest,
    RunResult,
)
from app.runtime.settings import RuntimeSettings, get_runtime_settings
from app.runtime.workspace import resolve_workspace

logger = logging.getLogger("superagent.runtime")


def _now() -> datetime:
    return datetime.now(timezone.utc)


@dataclass
class _EndReason:
    status: FinalStatus
    error: RunErrorInfo | None = None


@dataclass
class _RunRecord:
    run_id: str
    request: RunRequest
    state: InternalRunState = InternalRunState.CREATED
    buffer: BoundedEventBuffer = field(default=None)  # type: ignore[assignment]
    sequence: int = 0
    consumer_taken: bool = False
    result: RunResult | None = None
    started_at: datetime | None = None
    ended_at: datetime | None = None
    end_reason: _EndReason | None = None
    end_lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    result_event: asyncio.Event = field(default_factory=asyncio.Event)
    cancel_requested: bool = False
    process: ProcessHandle | None = None
    task: asyncio.Task[None] | None = None
    cleanup_confirmed: bool = True
    resource_locator: str | None = None
    finished_emitted: bool = False
    reclaimed_at: datetime | None = None

    def __post_init__(self) -> None:
        if self.buffer is None:
            raise ValueError("buffer required")


class RunHandle:
    def __init__(self, manager: RuntimeManager, run_id: str) -> None:
        self._manager = manager
        self.run_id = run_id

    async def events(self):
        async for event in self._manager.iter_events(self.run_id):
            yield event

    async def cancel(self) -> None:
        await self._manager.cancel(self.run_id)

    async def wait_result(self) -> RunResult:
        return await self._manager.wait_result(self.run_id)

    async def release(self) -> None:
        await self._manager.release(self.run_id)


class RuntimeManager:
    def __init__(
        self,
        *,
        settings: RuntimeSettings | None = None,
        adapters: AdapterRegistry | None = None,
        environments: EnvironmentRegistry | None = None,
        clock: Any | None = None,
    ) -> None:
        self.settings = settings or get_runtime_settings()
        self.adapters = adapters or build_default_adapter_registry()
        self.environments = environments or build_default_environment_registry()
        self._clock = clock or _now
        self._runs: dict[str, _RunRecord] = {}
        self._lock = asyncio.Lock()
        # 测试钩子：延迟真正创建进程
        self._start_gates: dict[str, asyncio.Event] = {}
        # 测试钩子：替换 process cleanup 行为
        self._force_cleanup_unconfirmed: set[str] = set()

    def set_start_gate(self, run_id: str, gate: asyncio.Event) -> None:
        self._start_gates[run_id] = gate

    def mark_cleanup_unconfirmed(self, run_id: str) -> None:
        self._force_cleanup_unconfirmed.add(run_id)

    async def submit(self, request: RunRequest, *, run_id: str | None = None) -> RunHandle:
        adapter = self.adapters.get(request.agent_type.value)
        plugin = self.environments.get(request.environment_type.value)
        adapter.validate_request(request, request.environment_type)
        workspace = resolve_workspace(request.workspace_path, self.settings.workspace_roots())

        rid = run_id or str(uuid.uuid4())
        record = _RunRecord(
            run_id=rid,
            request=request.model_copy(deep=True),
            buffer=BoundedEventBuffer(self.settings.runtime_event_buffer_bytes),
        )
        async with self._lock:
            if rid in self._runs:
                raise RuntimeConflictError(f"run_id already exists: {rid}")
            self._runs[rid] = record

        record.task = asyncio.create_task(
            self._execute(record, adapter, plugin, str(workspace)),
            name=f"runtime-run-{rid}",
        )
        return RunHandle(self, rid)

    async def iter_events(self, run_id: str):
        record = self._require(run_id)
        if record.consumer_taken:
            raise RuntimeConflictError("only one event consumer is allowed per run")
        record.consumer_taken = True
        truncation_notified = False
        try:
            while True:
                event = await record.buffer.get()
                if event is None:
                    break
                if record.buffer.dropped_display and not truncation_notified:
                    truncation_notified = True
                    # 在下一条之前插入截断提示（若当前不是 finished）
                    if event.type != RunEventType.FINISHED:
                        notice = await self._numbered(
                            record,
                            RunEvent(
                                run_id=run_id,
                                sequence=0,
                                type=RunEventType.OUTPUT,
                                timestamp=self._clock(),
                                text="[runtime] display output truncated due to buffer limit",
                                truncated=True,
                            ),
                        )
                        yield notice
                yield event
        finally:
            # 消费者退出不取消运行；标记可再取？文档：只允许一个消费者，不实现重放
            pass

    async def cancel(self, run_id: str) -> None:
        record = self._require(run_id)
        record.cancel_requested = True
        registered = await self._try_register_end(
            record,
            _EndReason(
                status=FinalStatus.CANCELLED,
                error=RunErrorInfo(
                    category=ErrorCategory.CANCELLED,
                    message="cancel requested",
                ),
            ),
            only_if_no_end=True,
        )
        if not registered:
            return
        async with record.end_lock:
            if record.state in (
                InternalRunState.STARTING,
                InternalRunState.RUNNING,
            ):
                record.state = InternalRunState.STOPPING
        if record.process is not None:
            await self._stop_process(record)

    async def wait_result(self, run_id: str) -> RunResult:
        record = self._require(run_id)
        await record.result_event.wait()
        if record.result is None:
            raise RuntimeNotFoundError()
        return record.result

    async def release(self, run_id: str) -> None:
        async with self._lock:
            record = self._runs.get(run_id)
            if record is None:
                raise RuntimeNotFoundError()
            if record.result is None:
                raise RuntimeConflictError("cannot release an unfinished run")
            if not record.cleanup_confirmed:
                raise RuntimeConflictError(
                    "cannot reclaim run with unconfirmed cleanup"
                )
            del self._runs[run_id]

    async def reclaim_expired(self) -> list[str]:
        """终态超过 TTL 后回收（清理未确认的不回收）。"""
        now = self._clock()
        removed: list[str] = []
        async with self._lock:
            for rid, record in list(self._runs.items()):
                if record.result is None or record.ended_at is None:
                    continue
                if not record.cleanup_confirmed:
                    continue
                age = (now - record.ended_at).total_seconds()
                if age >= self.settings.runtime_handle_ttl_seconds:
                    del self._runs[rid]
                    removed.append(rid)
        return removed

    async def shutdown(self) -> list[str]:
        """尝试停止本进程启动的运行；返回未能确认停止的资源标识。"""
        unresolved: list[str] = []
        for record in list(self._runs.values()):
            if record.result is not None:
                if not record.cleanup_confirmed and record.resource_locator:
                    unresolved.append(record.resource_locator)
                continue
            await self.cancel(record.run_id)
            try:
                await asyncio.wait_for(record.result_event.wait(), timeout=15)
            except asyncio.TimeoutError:
                pass
            if not record.cleanup_confirmed and record.resource_locator:
                unresolved.append(record.resource_locator)
        return unresolved

    def _require(self, run_id: str) -> _RunRecord:
        record = self._runs.get(run_id)
        if record is None:
            raise RuntimeNotFoundError()
        return record

    async def _numbered(self, record: _RunRecord, event: RunEvent) -> RunEvent:
        record.sequence += 1
        return event.model_copy(update={"sequence": record.sequence, "run_id": record.run_id})

    async def _emit(self, record: _RunRecord, event: RunEvent) -> None:
        numbered = await self._numbered(record, event)
        record.buffer.push(numbered)

    async def _try_register_end(
        self,
        record: _RunRecord,
        reason: _EndReason,
        *,
        only_if_no_end: bool,
    ) -> bool:
        """原子登记首次有效结束原因。返回是否成功登记。"""
        async with record.end_lock:
            if record.end_reason is not None:
                return False if only_if_no_end else False
            record.end_reason = reason
            if record.state not in (
                InternalRunState.STOPPING,
                InternalRunState.FINISHED,
            ):
                if reason.status in (FinalStatus.CANCELLED, FinalStatus.TIMED_OUT):
                    record.state = InternalRunState.STOPPING
            return True

    async def _execute(
        self,
        record: _RunRecord,
        adapter: AgentAdapter,
        plugin: EnvironmentPlugin,
        workspace: str,
    ) -> None:
        outcome = ParsedCliOutcome()
        exit_code: int | None = None
        exit_unavailable: str | None = None
        try:
            record.state = InternalRunState.STARTING
            if record.cancel_requested or (
                record.end_reason and record.end_reason.status == FinalStatus.CANCELLED
            ):
                await self._finalize(
                    record,
                    exit_code=None,
                    exit_unavailable="cancelled before start",
                    outcome=outcome,
                    cleanup_ok=True,
                )
                return

            spec = adapter.build_launch_spec(
                record.request,
                run_id=record.run_id,
                workspace_path=workspace,
                settings=self.settings,
                environment=record.request.environment_type,
            )
            gate = self._start_gates.get(record.run_id)
            if gate is not None:
                await gate.wait()
            if record.cancel_requested or (
                record.end_reason and record.end_reason.status == FinalStatus.CANCELLED
            ):
                await self._finalize(
                    record,
                    exit_code=None,
                    exit_unavailable="cancelled before start",
                    outcome=outcome,
                    cleanup_ok=True,
                    started=False,
                )
                return
            try:
                handle = await plugin.start(spec, settings=self.settings, start_gate=None)
            except Exception as exc:
                await self._try_register_end(
                    record,
                    _EndReason(
                        status=FinalStatus.FAILED,
                        error=RunErrorInfo(
                            category=ErrorCategory.START_FAILED,
                            message=str(exc),
                        ),
                    ),
                    only_if_no_end=True,
                )
                await self._finalize(
                    record,
                    exit_code=None,
                    exit_unavailable="start failed",
                    outcome=outcome,
                    cleanup_ok=True,
                    started=False,
                )
                return

            record.process = handle
            record.resource_locator = handle.resource_locator()
            # 启动后若已取消，立即停止
            if record.cancel_requested or (
                record.end_reason and record.end_reason.status == FinalStatus.CANCELLED
            ):
                record.state = InternalRunState.STOPPING
                await self._stop_process(record)
            else:
                record.state = InternalRunState.RUNNING
                record.started_at = self._clock()
                await self._emit(
                    record,
                    RunEvent(
                        run_id=record.run_id,
                        sequence=0,
                        type=RunEventType.STARTED,
                        timestamp=self._clock(),
                    ),
                )

            timeout = record.request.timeout_seconds
            parse_task = asyncio.create_task(
                self._consume_parsed(record, adapter, handle, outcome),
                name=f"parse-{record.run_id}",
            )
            wait_task = asyncio.create_task(handle.wait(), name=f"wait-{record.run_id}")
            timer_task = asyncio.create_task(
                self._timeout_watch(record, timeout), name=f"timeout-{record.run_id}"
            )

            done, pending = await asyncio.wait(
                {wait_task, timer_task},
                return_when=asyncio.FIRST_COMPLETED,
            )
            if wait_task in done:
                try:
                    exit_code = wait_task.result()
                except Exception as exc:
                    exit_unavailable = str(exc)
                # 取消定时器
                timer_task.cancel()
            else:
                # 超时先完成
                if not wait_task.done():
                    await self._stop_process(record)
                    try:
                        exit_code = await asyncio.wait_for(
                            wait_task,
                            timeout=self.settings.runtime_graceful_stop_seconds
                            + self.settings.runtime_force_stop_seconds
                            + 1,
                        )
                    except asyncio.TimeoutError:
                        exit_unavailable = "process did not exit after stop"
                timer_task.cancel()

            for t in pending:
                t.cancel()
            await parse_task

            cleanup_ok = await self._confirm_cleanup(record)
            await self._finalize(
                record,
                exit_code=exit_code,
                exit_unavailable=exit_unavailable,
                outcome=outcome,
                cleanup_ok=cleanup_ok,
                started=record.started_at is not None,
            )
        except Exception as exc:
            logger.exception("runtime execute failed run_id=%s", record.run_id)
            await self._try_register_end(
                record,
                _EndReason(
                    status=FinalStatus.FAILED,
                    error=RunErrorInfo(
                        category=ErrorCategory.INTERNAL,
                        message=str(exc),
                    ),
                ),
                only_if_no_end=True,
            )
            await self._finalize(
                record,
                exit_code=exit_code,
                exit_unavailable=exit_unavailable,
                outcome=outcome,
                cleanup_ok=True,
            )

    async def _consume_parsed(
        self,
        record: _RunRecord,
        adapter: AgentAdapter,
        handle: ProcessHandle,
        outcome: ParsedCliOutcome,
    ) -> None:
        async for event in adapter.parse_streams(
            handle,
            run_id=record.run_id,
            settings=self.settings,
            outcome=outcome,
        ):
            # sequence 由 _emit 分配；丢弃展示时不占序号
            if event.type == RunEventType.OUTPUT:
                # 先检查是否还能入队
                probe = event.model_copy()
                record.sequence += 1
                probe = probe.model_copy(
                    update={"sequence": record.sequence, "run_id": record.run_id}
                )
                if not record.buffer.push(probe):
                    # 丢弃：回退序号
                    record.sequence -= 1
                continue
            await self._emit(record, event)

    async def _timeout_watch(self, record: _RunRecord, timeout: float) -> None:
        try:
            await asyncio.sleep(timeout)
        except asyncio.CancelledError:
            return
        await self._try_register_end(
            record,
            _EndReason(
                status=FinalStatus.TIMED_OUT,
                error=RunErrorInfo(
                    category=ErrorCategory.TIMEOUT,
                    message=f"timed out after {timeout}s",
                ),
            ),
            only_if_no_end=True,
        )
        if record.process is not None:
            record.state = InternalRunState.STOPPING
            await self._stop_process(record)

    async def _stop_process(self, record: _RunRecord) -> None:
        proc = record.process
        if proc is None:
            return
        await proc.stop_graceful()
        deadline = asyncio.get_running_loop().time() + self.settings.runtime_graceful_stop_seconds
        while asyncio.get_running_loop().time() < deadline:
            if await proc.has_exited():
                return
            await asyncio.sleep(0.05)
        await proc.stop_force()
        force_deadline = (
            asyncio.get_running_loop().time() + self.settings.runtime_force_stop_seconds
        )
        while asyncio.get_running_loop().time() < force_deadline:
            if await proc.has_exited():
                return
            await asyncio.sleep(0.05)

    async def _confirm_cleanup(self, record: _RunRecord) -> bool:
        if record.run_id in self._force_cleanup_unconfirmed:
            record.cleanup_confirmed = False
            return False
        if record.process is None:
            record.cleanup_confirmed = True
            return True
        ok = await record.process.cleanup()
        record.cleanup_confirmed = ok
        return ok

    async def _finalize(
        self,
        record: _RunRecord,
        *,
        exit_code: int | None,
        exit_unavailable: str | None,
        outcome: ParsedCliOutcome,
        cleanup_ok: bool,
        started: bool = True,
    ) -> None:
        # 若尚未登记结束原因，根据退出与协议判定
        if record.end_reason is None:
            if not cleanup_ok:
                await self._try_register_end(
                    record,
                    _EndReason(
                        status=FinalStatus.FAILED,
                        error=RunErrorInfo(
                            category=ErrorCategory.CLEANUP_UNCONFIRMED,
                            message="cleanup unconfirmed; resource may still be running",
                            resource_may_still_run=True,
                            resource_locator=record.resource_locator,
                            exit_code=exit_code,
                            exit_code_unavailable_reason=exit_unavailable,
                        ),
                    ),
                    only_if_no_end=True,
                )
            elif outcome.protocol_error:
                await self._try_register_end(
                    record,
                    _EndReason(
                        status=FinalStatus.FAILED,
                        error=RunErrorInfo(
                            category=ErrorCategory.PROTOCOL,
                            message=outcome.protocol_error,
                            exit_code=exit_code,
                        ),
                    ),
                    only_if_no_end=True,
                )
            elif outcome.is_error is True or (exit_code is not None and exit_code != 0):
                await self._try_register_end(
                    record,
                    _EndReason(
                        status=FinalStatus.FAILED,
                        error=RunErrorInfo(
                            category=ErrorCategory.EXECUTION,
                            message=outcome.result_text or "CLI reported failure",
                            exit_code=exit_code,
                            exit_code_unavailable_reason=exit_unavailable,
                        ),
                    ),
                    only_if_no_end=True,
                )
            elif exit_code is None and exit_unavailable:
                await self._try_register_end(
                    record,
                    _EndReason(
                        status=FinalStatus.FAILED,
                        error=RunErrorInfo(
                            category=ErrorCategory.EXECUTION,
                            message=exit_unavailable,
                            exit_code_unavailable_reason=exit_unavailable,
                        ),
                    ),
                    only_if_no_end=True,
                )
            else:
                await self._try_register_end(
                    record,
                    _EndReason(status=FinalStatus.SUCCEEDED),
                    only_if_no_end=True,
                )

        # 取消/超时后若清理未确认，覆盖为 failed/cleanup_unconfirmed
        if not cleanup_ok:
            async with record.end_lock:
                record.end_reason = _EndReason(
                    status=FinalStatus.FAILED,
                    error=RunErrorInfo(
                        category=ErrorCategory.CLEANUP_UNCONFIRMED,
                        message="cleanup unconfirmed; resource may still be running",
                        resource_may_still_run=True,
                        resource_locator=record.resource_locator,
                        exit_code=exit_code,
                        exit_code_unavailable_reason=exit_unavailable,
                    ),
                )
                record.cleanup_confirmed = False

        assert record.end_reason is not None
        reason = record.end_reason
        # 补充退出码信息
        if reason.error and reason.error.exit_code is None and exit_code is not None:
            reason.error = reason.error.model_copy(update={"exit_code": exit_code})

        if not started and reason.status == FinalStatus.CANCELLED:
            # 启动前取消：不发 started
            pass

        record.ended_at = self._clock()
        record.state = InternalRunState.FINISHED
        result = RunResult(
            run_id=record.run_id,
            status=reason.status,
            result_text=outcome.result_text if reason.status == FinalStatus.SUCCEEDED else (
                outcome.result_text
            ),
            started_at=record.started_at,
            ended_at=record.ended_at,
            session_ref=outcome.session_ref,
            usage=outcome.usage,
            error=reason.error,
        )
        record.result = result

        if not record.finished_emitted:
            record.finished_emitted = True
            await self._emit(
                record,
                RunEvent(
                    run_id=record.run_id,
                    sequence=0,
                    type=RunEventType.FINISHED,
                    timestamp=self._clock(),
                    status=reason.status,
                    text=result.result_text,
                    usage=result.usage,
                    error=result.error,
                ),
            )
        record.buffer.close()
        record.result_event.set()

