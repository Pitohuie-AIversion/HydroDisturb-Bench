"""Thin adapter delegating to comsol_mcp_core.fixed_bdf for COMSOL 6.4."""

from __future__ import annotations

from pathlib import Path

import comsol_mcp_core.fixed_bdf as _core
from comsol_mcp_core.compatibility import PROFILE_64
from comsol_mcp_core.fixed_bdf import (
    MARKER,
    ORDER,
    consistent_counts,
    order,
    settings,
    stage_steps,
    step_budget,
    steps,
    verify_plan,
)


def verify(stage: dict, progress: Path) -> dict:
    return _core.verify(stage, progress, profile=PROFILE_64)


__all__ = [
    "MARKER",
    "ORDER",
    "consistent_counts",
    "order",
    "settings",
    "stage_steps",
    "step_budget",
    "steps",
    "verify",
    "verify_plan",
]
