"""Thin adapter delegating to comsol_mcp_core.solver_cores for COMSOL 6.4."""

from __future__ import annotations

from pathlib import Path

import comsol_mcp_core.solver_cores as _core
from comsol_mcp_core.compatibility import PROFILE_64, ComsolVersionProfile
from comsol_mcp_core.solver_cores import (
    KEY,
    MARKER,
    PROOF,
    native_count,
    valid,
    verify_plan,
)

from ..comsol_java import bridge


def capacity() -> int | None:
    return _core.capacity()


def launch(cmd: list[str], cwd: Path, env: dict | None, count: int) -> tuple[list[str], dict]:
    return _core.launch(
        cmd,
        cwd,
        env,
        count,
        profile=PROFILE_64,
        seed_dir_fn=bridge._graphics_preference_seed_dir,
    )


def setup(stage: dict) -> str:
    return _core.setup(stage, profile=PROFILE_64)


def verify(
    requested: int | None,
    controls: str,
    observed: int | None,
    *,
    profile: ComsolVersionProfile = PROFILE_64,
) -> None:
    _core.verify(requested, controls, observed, profile=profile)


__all__ = [
    "KEY",
    "MARKER",
    "PROOF",
    "bridge",
    "capacity",
    "launch",
    "native_count",
    "setup",
    "valid",
    "verify",
    "verify_plan",
]
