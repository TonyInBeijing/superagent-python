from __future__ import annotations

import json
import os
import sys
import time


def _emit(obj: dict) -> None:
    sys.stdout.write(json.dumps(obj, ensure_ascii=False) + "\n")
    sys.stdout.flush()


def _stderr(text: str) -> None:
    sys.stderr.write(text + "\n")
    sys.stderr.flush()


def main() -> int:
    scenario = os.environ.get("MOCK_CLI_SCENARIO", "success")
    run_id = os.environ.get("MOCK_CLI_RUN_ID", "unknown")
    session_in = os.environ.get("MOCK_CLI_SESSION_REF")
    goal = sys.stdin.read()

    if scenario == "success":
        _emit({"type": "output", "text": f"[mock] start run={run_id}"})
        _emit({"type": "output", "text": f"[mock] goal={goal.strip()[:200]}"})
        if session_in:
            _emit({"type": "output", "text": f"[mock] resume session={session_in}"})
            session_ref = session_in
        else:
            session_ref = f"mock-sess-{run_id}"
        _emit(
            {
                "type": "usage",
                "input_tokens": 10,
                "output_tokens": 20,
                "cache_tokens": None,
                "cost_usd": 0.0,
                "cost_source": "mock_test",
                "is_cumulative": True,
            }
        )
        _emit(
            {
                "type": "result",
                "result": f"mock analysis complete for: {goal.strip()[:80]}",
                "is_error": False,
                "session_ref": session_ref,
            }
        )
        return 0

    if scenario == "stderr":
        _stderr("mock warning on stderr")
        _emit({"type": "output", "text": "[mock] continuing after stderr"})
        _emit(
            {
                "type": "result",
                "result": "ok with stderr",
                "is_error": False,
                "session_ref": f"mock-sess-{run_id}",
            }
        )
        return 0

    if scenario == "nonzero":
        _emit({"type": "output", "text": "[mock] about to fail"})
        _emit(
            {
                "type": "result",
                "result": "mock failed intentionally",
                "is_error": True,
                "session_ref": f"mock-sess-{run_id}",
            }
        )
        return 2

    if scenario == "result_error_exit0":
        _emit(
            {
                "type": "result",
                "result": "logical error",
                "is_error": True,
                "session_ref": f"mock-sess-{run_id}",
            }
        )
        return 0

    if scenario == "slow":
        for i in range(5):
            _emit({"type": "output", "text": f"[mock] slow tick {i}"})
            time.sleep(0.2)
        _emit(
            {
                "type": "result",
                "result": "slow done",
                "is_error": False,
                "session_ref": f"mock-sess-{run_id}",
            }
        )
        return 0

    if scenario == "flood":
        # 大量输出，用于缓冲/截断测试
        chunk = "x" * 1024
        for i in range(2000):
            _emit({"type": "output", "text": f"{i}:{chunk}"})
        _emit(
            {
                "type": "result",
                "result": "flood done",
                "is_error": False,
                "session_ref": f"mock-sess-{run_id}",
            }
        )
        return 0

    if scenario == "hang":
        # 供超时/取消测试：长时间阻塞
        _emit({"type": "output", "text": "[mock] hanging"})
        time.sleep(3600)
        return 0

    if scenario == "unknown_event":
        _emit({"type": "future_unknown", "payload": 1})
        _emit(
            {
                "type": "result",
                "result": "ok after unknown",
                "is_error": False,
                "session_ref": f"mock-sess-{run_id}",
            }
        )
        return 0

    _emit({"type": "error", "message": f"unknown scenario: {scenario}"})
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
