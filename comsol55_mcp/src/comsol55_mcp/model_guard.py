"""Read-only COMSOL 5.5 model check adapter delegating to comsol_mcp_core.model_guard."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import comsol_mcp_core.model_guard as _core
from comsol_mcp_core.compatibility import PROFILE_55 as _PROFILE

from .toolbox import execute_java


def snippet(plan: list[dict[str, Any]], mode: str, checks: list[dict[str, Any]]) -> str:
    return _core.snippet(plan, mode, checks, profile=_PROFILE)


def inspect(
    report: dict[str, Any],
    source: Path,
    digest: str,
    plan: list[dict[str, Any]],
    mode: str,
    checks: list[dict[str, Any]],
    timeout: float | None,
) -> None:
    _core.inspect(
        report,
        source,
        digest,
        plan,
        mode,
        checks,
        timeout,
        profile=_PROFILE,
        execute_java_fn=execute_java,
    )


__all__ = ["inspect", "snippet"]
