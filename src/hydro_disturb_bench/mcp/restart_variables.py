"""Thin adapter delegating to comsol_mcp_core.restart_variables for COMSOL 6.4."""

from __future__ import annotations

import comsol_mcp_core.restart_variables as _core
from comsol_mcp_core.compatibility import PROFILE_64
from comsol_mcp_core.restart_variables import (
    CAPTURE,
    INTERVAL_FACTOR,
    INTERVAL_FACTORS,
    KEY,
    MARKER,
    MODEL_CHECK,
    resolve,
    validate,
)


def baseline(start: float, initial: float) -> str:
    return _core.baseline(start, initial, profile=PROFILE_64)


def setup(stage: dict) -> str:
    return _core.setup(stage, profile=PROFILE_64)


def readback(stage: dict, initial: float, *, after: bool) -> str:
    return _core.readback(stage, initial, after=after, profile=PROFILE_64)


def verify_marker(record: dict, controls: str) -> dict:
    return _core.verify_marker(record, controls, profile=PROFILE_64)


__all__ = [
    "CAPTURE",
    "INTERVAL_FACTOR",
    "INTERVAL_FACTORS",
    "KEY",
    "MARKER",
    "MODEL_CHECK",
    "baseline",
    "readback",
    "resolve",
    "setup",
    "validate",
    "verify_marker",
]
