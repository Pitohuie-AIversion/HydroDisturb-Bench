"""Thin adapter delegating to comsol_mcp_core.restart_accuracy for COMSOL 6.4."""

from __future__ import annotations

import comsol_mcp_core.restart_accuracy as _core
from comsol_mcp_core.compatibility import PROFILE_64


def assess(snapshots, metric_name: str, limits: dict, load_reference) -> dict:
    return _core.assess(snapshots, metric_name, limits, load_reference, profile=PROFILE_64)


__all__ = ["assess"]
