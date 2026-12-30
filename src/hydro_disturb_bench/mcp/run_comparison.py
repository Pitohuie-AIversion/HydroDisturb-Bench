"""Thin adapter delegating to comsol_mcp_core.run_comparison for COMSOL 6.4."""

from __future__ import annotations

import comsol_mcp_core.run_comparison as _core
from comsol_mcp_core.compatibility import PROFILE_64
from comsol_mcp_core.time_convergence import Level


def compare(left: Level, right: Level, limit: float, first_limit: float | None) -> dict:
    return _core.compare(left, right, limit, first_limit, profile=PROFILE_64)


def repeatability(levels: list[Level], limit: float, first_limit: float | None) -> dict:
    return _core.repeatability(levels, limit, first_limit, profile=PROFILE_64)


__all__ = ["compare", "repeatability"]
