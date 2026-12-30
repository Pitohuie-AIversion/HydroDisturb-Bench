"""Thin adapter delegating to comsol_mcp_core.bdf_tolerance for COMSOL 6.4."""

from __future__ import annotations

import comsol_mcp_core.bdf_tolerance as _core
from comsol_mcp_core.bdf_tolerance import (
    FACTOR,
    JACOBIAN,
    JACOBIAN_MARKER,
    KEY,
    KEYS,
    JacobianUpdate,
    check,
    settings,
    valid,
    valid_factor,
    valid_update,
    verify_plan,
)
from comsol_mcp_core.compatibility import PROFILE_64


def segregated(
    stage: dict,
    *,
    apply: bool = False,
    emit: bool = False,
    inspect: bool = False,
) -> str:
    return _core.segregated(
        stage,
        apply=apply,
        emit=emit,
        inspect=inspect,
        profile=PROFILE_64,
    )


def readback(stage: dict) -> str:
    return _core.readback(stage, profile=PROFILE_64)


def verify_marker(record: dict, controls: str) -> dict:
    return _core.verify_marker(record, controls, profile=PROFILE_64)


__all__ = [
    "FACTOR",
    "JACOBIAN",
    "JACOBIAN_MARKER",
    "KEY",
    "KEYS",
    "JacobianUpdate",
    "check",
    "readback",
    "segregated",
    "settings",
    "valid",
    "valid_factor",
    "valid_update",
    "verify_marker",
    "verify_plan",
]
