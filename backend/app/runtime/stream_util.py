from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator


class LineAssembler:
    """UTF-8 流分片拼行；单条协议记录超限时报错。"""

    def __init__(self, max_record_bytes: int) -> None:
        self.max_record_bytes = max_record_bytes
        self._buf = bytearray()
        self._decoder_errors = "surrogatepass"

    def feed(self, chunk: bytes) -> list[str]:
        if not chunk:
            return []
        self._buf.extend(chunk)
        if len(self._buf) > self.max_record_bytes and b"\n" not in self._buf:
            raise ValueError(
                f"protocol record exceeds limit ({self.max_record_bytes} bytes)"
            )
        lines: list[str] = []
        while True:
            idx = self._buf.find(b"\n")
            if idx < 0:
                if len(self._buf) > self.max_record_bytes:
                    raise ValueError(
                        f"protocol record exceeds limit ({self.max_record_bytes} bytes)"
                    )
                break
            raw = bytes(self._buf[:idx])
            del self._buf[: idx + 1]
            if len(raw) > self.max_record_bytes:
                raise ValueError(
                    f"protocol record exceeds limit ({self.max_record_bytes} bytes)"
                )
            lines.append(raw.decode("utf-8", errors="replace"))
        return lines

    def flush(self) -> list[str]:
        if not self._buf:
            return []
        if len(self._buf) > self.max_record_bytes:
            raise ValueError(
                f"protocol record exceeds limit ({self.max_record_bytes} bytes)"
            )
        raw = bytes(self._buf)
        self._buf.clear()
        return [raw.decode("utf-8", errors="replace")]


async def merge_byte_streams(
    stdout: AsyncIterator[bytes],
    stderr: AsyncIterator[bytes],
) -> AsyncIterator[tuple[str, bytes]]:
    """并发读取两路流；按接收顺序合并，不承诺跨流绝对顺序。"""
    queue: asyncio.Queue[tuple[str, bytes] | None] = asyncio.Queue()

    async def _pump(name: str, stream: AsyncIterator[bytes]) -> None:
        try:
            async for chunk in stream:
                await queue.put((name, chunk))
        finally:
            await queue.put(None)

    t1 = asyncio.create_task(_pump("stdout", stdout))
    t2 = asyncio.create_task(_pump("stderr", stderr))
    finished = 0
    try:
        while finished < 2:
            item = await queue.get()
            if item is None:
                finished += 1
                continue
            yield item
    finally:
        await asyncio.gather(t1, t2, return_exceptions=True)
