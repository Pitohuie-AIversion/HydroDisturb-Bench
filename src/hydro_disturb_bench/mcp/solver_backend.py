"""Thin adapter delegating to comsol_mcp_core.solver_backend for COMSOL 6.4."""

from __future__ import annotations

from pathlib import Path

import comsol_mcp_core.solver_backend as _core
from comsol_mcp_core.compatibility import PROFILE_64
from comsol_mcp_core.solver_backend import (
    DIRECT_LOOKUP,
    MODEL_CHECK,
    check_assignment,
    evidence_digest,
    verify_routes,
)

from . import solver_cores

_CONTROL_LINES = _core.control_lines(PROFILE_64)


def configure(backend: str, *, study: bool, options: dict | None = None) -> str:
    return _core.configure(backend, study=study, options=options, profile=PROFILE_64)


def readback(*, study: bool, options: dict | None = None) -> str:
    return _core.readback(study=study, options=options, profile=PROFILE_64)


def route_report(log: str) -> dict:
    return _core.route_report(log, profile=PROFILE_64)


def dof_count(log: str) -> int | None:
    return _core.dof_count(log, profile=PROFILE_64)


def direct_count(log: str, backend: str) -> int:
    return _core.direct_count(log, backend, profile=PROFILE_64)


def runtime_readback(
    progress: Path,
    backend: str,
    fallback: str,
    *,
    requested_cores: int | None = None,
    require_log: bool = False,
) -> tuple[str, str]:
    return _core.runtime_readback(
        progress,
        backend,
        fallback,
        requested_cores=requested_cores,
        require_log=require_log,
        profile=PROFILE_64,
        solver_cores_mod=solver_cores,
    )


def runtime_evidence(progress: Path, backend: str) -> str:
    return runtime_readback(progress, backend, "")[0]


def comparison_route(cp: dict) -> tuple:
    return _core.comparison_route(cp, profile=PROFILE_64)


def verify_saved_log(cp: dict, path: Path) -> None:
    _core.verify_saved_log(cp, path, profile=PROFILE_64, solver_cores_mod=solver_cores)


__all__ = [
    "DIRECT_LOOKUP",
    "MODEL_CHECK",
    "check_assignment",
    "comparison_route",
    "configure",
    "direct_count",
    "dof_count",
    "evidence_digest",
    "readback",
    "route_report",
    "runtime_evidence",
    "runtime_readback",
    "verify_routes",
    "verify_saved_log",
]
