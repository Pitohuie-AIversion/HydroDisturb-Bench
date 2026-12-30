"""Thin adapter delegating to comsol_mcp_core.restart_history for COMSOL 6.4."""

from __future__ import annotations

import comsol_mcp_core.restart_history as _core
from comsol_mcp_core.compatibility import PROFILE_64
from comsol_mcp_core.restart_history import (
    _TAG,
    FEATURE,
    KEY,
    MARKER,
    PIN,
    configure,
    verify_plan,
)


def readback(stage: dict, controls: str) -> dict:
    return _core.readback(stage, controls, profile=PROFILE_64)


def snippet(stage: dict) -> str:
    return _core.snippet(stage, profile=PROFILE_64)


__all__ = [
    "FEATURE",
    "KEY",
    "MARKER",
    "PIN",
    "_TAG",
    "configure",
    "readback",
    "snippet",
    "verify_plan",
]
