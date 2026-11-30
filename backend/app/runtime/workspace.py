from __future__ import annotations

from pathlib import Path

from app.runtime.errors import RuntimeValidationError
from app.runtime.models import ErrorCategory


def resolve_workspace(path_str: str, allowed_roots: list[str]) -> Path:
    """校验工作区位于允许根目录内；拒绝越界与不当符号链接。不自动改用其他目录。"""
    if not path_str or not path_str.strip():
        raise RuntimeValidationError("workspace_path is required", ErrorCategory.WORKSPACE)
    if not allowed_roots:
        raise RuntimeValidationError("no workspace roots configured", ErrorCategory.WORKSPACE)

    raw = Path(path_str)
    if not raw.is_absolute():
        raise RuntimeValidationError(
            "workspace_path must be an absolute path", ErrorCategory.WORKSPACE
        )

    try:
        resolved = raw.resolve(strict=True)
    except FileNotFoundError as exc:
        raise RuntimeValidationError(
            f"workspace path does not exist: {path_str}", ErrorCategory.WORKSPACE
        ) from exc
    except OSError as exc:
        raise RuntimeValidationError(
            f"workspace path is not accessible: {path_str}", ErrorCategory.WORKSPACE
        ) from exc

    if not resolved.is_dir():
        raise RuntimeValidationError(
            f"workspace path is not a directory: {path_str}", ErrorCategory.WORKSPACE
        )

    # 拒绝指向允许根外的符号链接：比较用户路径的 resolve 结果是否仍在根内
    for root in allowed_roots:
        root_path = Path(root).expanduser()
        try:
            root_resolved = root_path.resolve(strict=True)
        except (FileNotFoundError, OSError):
            continue
        try:
            resolved.relative_to(root_resolved)
            return resolved
        except ValueError:
            continue

    raise RuntimeValidationError(
        "workspace path is outside allowed roots", ErrorCategory.WORKSPACE
    )
