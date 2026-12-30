"""Thin adapter delegating to comsol_mcp_core.restart_fields for COMSOL 6.4."""

from __future__ import annotations

import comsol_mcp_core.restart_fields as _core
from comsol_mcp_core.compatibility import PROFILE_64
from comsol_mcp_core.restart_fields import (
    FAILURES,
    KEY,
    LIMITS,
    MARKER,
    PIN,
    RESULT,
    ZERO_PEAK,
    assess,
    configure,
    failures,
    validate,
    validate_limits,
    verify_plan,
)


def snippet(fields: list[str], seam_tolerance: float, limits: dict | None = None) -> str:
    return _core.snippet(fields, seam_tolerance, limits, profile=PROFILE_64)


def readback(stage: dict, controls: str, dofs: int | None) -> dict:
    return _core.readback(stage, controls, dofs, profile=PROFILE_64)


def verify_saved(cp: dict, controls: str, dofs: int | None) -> None:
    _core.verify_saved(cp, controls, dofs, profile=PROFILE_64)


__all__ = [
    "FAILURES",
    "KEY",
    "LIMITS",
    "MARKER",
    "PIN",
    "RESULT",
    "ZERO_PEAK",
    "assess",
    "configure",
    "failures",
    "readback",
    "snippet",
    "validate",
    "validate_limits",
    "verify_plan",
    "verify_saved",
]
