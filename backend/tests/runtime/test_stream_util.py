from __future__ import annotations

import json

import pytest

from app.runtime.stream_util import LineAssembler


def test_fragmented_json_and_chinese():
    assembler = LineAssembler(max_record_bytes=1024)
    payload = {"type": "output", "text": "你好世界"}
    raw = (json.dumps(payload, ensure_ascii=False) + "\n").encode("utf-8")
    mid = len(raw) // 2
    # 故意从多字节字符中间切开
    lines = assembler.feed(raw[:mid])
    assert lines == []
    lines = assembler.feed(raw[mid:])
    assert len(lines) == 1
    assert json.loads(lines[0])["text"] == "你好世界"


def test_record_over_limit():
    assembler = LineAssembler(max_record_bytes=16)
    with pytest.raises(ValueError):
        assembler.feed(b"x" * 32)
