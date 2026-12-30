"""COMSOL 5.5 mesh convergence adapter delegating to comsol_mcp_core.mesh_convergence."""

from __future__ import annotations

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
    _verify_sources,
    remember_inspection,
)

from . import java_bridge

inspect_model = java_bridge.inspect_model
_ORIG_INSPECT_MODEL = inspect_model


def _inspect_model(path: Path) -> dict[str, Any]:
    if inspect_model is not _ORIG_INSPECT_MODEL:
        return inspect_model(path)
    return java_bridge.inspect_model(path)


def _read(path: Path, digest: str) -> tuple[Snapshot, bool]:
    return _core._read(path, digest, inspect_model_fn=_inspect_model)


def assess(
    levels: list[Any],
    component: str,
    mesh: str,
    limit: float,
    first_limit: float | None,
    peak_limit: float | None,
) -> dict[str, Any]:
    return _core.assess(
        levels,
        component,
        mesh,
        limit,
        first_limit,
        peak_limit,
        inspect_model_fn=_inspect_model,
        compute_hash_fn=compute_file_hash,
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
