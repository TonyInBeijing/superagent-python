"""无需前端的最小演示：Mock + local。"""

from __future__ import annotations

import argparse
import asyncio
import json
from pathlib import Path

from app.runtime.manager import RuntimeManager
from app.runtime.models import AgentType, EnvironmentType, RunRequest
from app.runtime.settings import ensure_default_workspace_root, get_runtime_settings


async def run_demo(goal: str, scenario: str) -> int:
    settings = get_runtime_settings()
    root = ensure_default_workspace_root(settings)
    workspace = root / "demo"
    workspace.mkdir(parents=True, exist_ok=True)

    manager = RuntimeManager(settings=settings)
    handle = await manager.submit(
        RunRequest(
            goal=goal,
            timeout_seconds=120,
            agent_type=AgentType.MOCK,
            environment_type=EnvironmentType.LOCAL,
            workspace_path=str(workspace),
            mock_scenario=scenario,
        )
    )
    print(f"run_id={handle.run_id}")

    async for event in handle.events():
        payload = event.model_dump(mode="json")
        print(json.dumps(payload, ensure_ascii=False))

    result = await handle.wait_result()
    print("--- result ---")
    print(json.dumps(result.model_dump(mode="json"), ensure_ascii=False, indent=2))
    await handle.release()
    return 0 if result.status == "succeeded" else 1


def main() -> None:
    parser = argparse.ArgumentParser(description="SuperAgent Runtime demo (Mock CLI + local)")
    parser.add_argument(
        "--goal",
        default="分析会员提醒规则",
        help="运行目标文本",
    )
    parser.add_argument("--scenario", default="success", help="Mock 场景名")
    args = parser.parse_args()
    raise SystemExit(asyncio.run(run_demo(args.goal, args.scenario)))


if __name__ == "__main__":
    main()
