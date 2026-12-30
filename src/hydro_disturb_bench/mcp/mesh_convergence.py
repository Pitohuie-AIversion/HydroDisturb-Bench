"""Thin adapter delegating to comsol_mcp_core.mesh_convergence for COMSOL 6.4."""

from __future__ import annotations

from pathlib import Path

import comsol_mcp_core.mesh_convergence as _core
from comsol_mcp_core.mesh_convergence import Snapshot, _remember, _snapshot, remember_inspection

from ..comsol_java.bridge import compute_file_hash, inspect_model
from . import time_convergence


def _verify_sources(levels: list[time_convergence.Level]) -> list[tuple[Path, str, int]]:
    return _core._verify_sources(levels, compute_hash_fn=compute_file_hash)


def assess(
    levels: list[time_convergence.Level],
    component: str,
    mesh: str,
    limit: float,
    first_limit: float | None,
    peak_limit: float | None,
) -> dict:
    return _core.assess(
        levels,
        component,
        mesh,
        limit,
        first_limit,
        peak_limit,
        inspect_model_fn=inspect_model,
        compute_hash_fn=compute_file_hash,
    )


__all__ = [
    "Snapshot",
    "_remember",
    "_snapshot",
    "_verify_sources",
    "assess",
    "compute_file_hash",
    "inspect_model",
    "remember_inspection",
]
