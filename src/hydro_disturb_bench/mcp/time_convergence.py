"""Thin adapter delegating to comsol_mcp_core.time_convergence for COMSOL 6.4."""

from __future__ import annotations

from pathlib import Path

import comsol_mcp_core.time_convergence as _core
from comsol_mcp_core.compatibility import PROFILE_64
from comsol_mcp_core.time_convergence import Comparison, Level, assess, match


def level(directory: Path, job: dict, metric: int) -> Level:
    return _core.level(directory, job, metric, profile=PROFILE_64)


__all__ = ["Comparison", "Level", "assess", "level", "match"]
