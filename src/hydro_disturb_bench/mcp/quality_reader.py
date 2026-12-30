"""Thin adapter delegating to comsol_mcp_core.quality_reader for COMSOL 6.4."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import comsol_mcp_core.quality_reader as _core
from comsol_mcp_core.compatibility import PROFILE_64

from . import reference_error, reference_run


def evaluation_code(
    checks: list[dict[str, Any]],
    *,
    study: bool = False,
    profile: Any = PROFILE_64,
) -> str:
    return (
        _core.evaluation_code(checks, study=study, profile=profile)
        .replace('ds.set("solution", hdSolver)', 'ds.set("solution",hdSolver)')
        .replace("data.length != 1", "data.length!=1")
    )


def check_result(
    checks: list[dict[str, Any]],
    progress: Path,
    log: str,
    frames: int | None,
    previous: dict[str, Any] | None,
    *,
    stage: dict[str, Any] | None = None,
    reference: dict[str, Any] | None = None,
    profile: Any = PROFILE_64,
) -> dict[str, Any]:
    return _core.check_result(
        checks,
        progress,
        log,
        frames,
        previous,
        stage=stage,
        reference=reference,
        profile=profile,
        evaluate_ref_fn=reference_error.evaluate_reference,
        read_metrics_fn=reference_run.read_metrics,
        series_digest_fn=reference_run.series_digest,
    )


__all__ = ["check_result", "evaluation_code"]
