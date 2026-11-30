from __future__ import annotations

import asyncio
from collections import deque

from app.runtime.models import RunEvent, RunEventType


class BoundedEventBuffer:
    """
    有界事件缓冲。可展示输出计入体积上限；终态与错误事件始终保留。
    超过上限后丢弃后续展示输出并标记 truncated_dropped。
    """

    def __init__(self, max_bytes: int) -> None:
        self.max_bytes = max_bytes
        self._events: deque[RunEvent] = deque()
        self._bytes = 0
        self._dropped_display = False
        self._closed = False
        self._waiter: asyncio.Future[None] | None = None

    @property
    def dropped_display(self) -> bool:
        return self._dropped_display

    def _event_bytes(self, event: RunEvent) -> int:
        if event.text:
            return len(event.text.encode("utf-8"))
        return 64

    def _is_essential(self, event: RunEvent) -> bool:
        return event.type in (RunEventType.STARTED, RunEventType.ERROR, RunEventType.FINISHED)

    def push(self, event: RunEvent) -> bool:
        """返回是否实际入队（展示输出可能被丢弃）。"""
        essential = self._is_essential(event)
        size = self._event_bytes(event)
        if not essential and event.type == RunEventType.OUTPUT:
            if self._bytes + size > self.max_bytes:
                self._dropped_display = True
                self._wake()
                return False
        self._events.append(event)
        if event.type in (RunEventType.OUTPUT, RunEventType.USAGE):
            self._bytes += size
        self._wake()
        return True

    def _wake(self) -> None:
        if self._waiter is not None and not self._waiter.done():
            self._waiter.set_result(None)

    def close(self) -> None:
        self._closed = True
        self._wake()

    async def get(self) -> RunEvent | None:
        while True:
            if self._events:
                return self._events.popleft()
            if self._closed:
                return None
            loop = asyncio.get_running_loop()
            self._waiter = loop.create_future()
            try:
                await self._waiter
            finally:
                self._waiter = None
