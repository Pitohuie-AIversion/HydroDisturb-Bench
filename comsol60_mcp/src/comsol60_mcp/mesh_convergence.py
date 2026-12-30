"""COMSOL 6.0 mesh convergence adapter delegating to comsol_mcp_core.mesh_convergence."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from typing import Any

import comsol_mcp_core.mesh_convergence as _core
from comsol_mcp_core.file_transactions import compute_file_hash
from comsol_mcp_core.mesh_convergence import (
    Snapshot,
    _cache,
    _lock,
    _remember,
    _snapshot,
    remember_inspection,
)

from . import java_bridge

inspect_model = java_bridge.inspect_model


def _read(path: Path, digest: str) -> tuple[Snapshot, bool]:
    return _core._read(path, digest, inspect_model_fn=inspect_model)


def _verify_sources(
    levels: list[Any],
    *,
    compute_hash_fn: Callable[[Path], str] = compute_file_hash,
) -> list[tuple[Path, str, int]]:
    return _core._verify_sources(levels, compute_hash_fn=compute_hash_fn)


def assess(
    levels: list[Any],
    component: str,
    mesh: str,
    limit: float,
    first_limit: float | None,
    peak_limit: float | None,
    *,
    compute_hash_fn: Callable[[Path], str] = compute_file_hash,
) -> dict[str, Any]:
    return _core.assess(
        levels,
        component,
        mesh,
        limit,
        first_limit,
        peak_limit,
        inspect_model_fn=inspect_model,
        compute_hash_fn=compute_hash_fn,
    )


__all__ = [
    "Snapshot",
    "_cache",
    "_lock",
    "_read",
    "_remember",
    "_snapshot",
    "_verify_sources",
    "assess",
    "inspect_model",
    "remember_inspection",
]
