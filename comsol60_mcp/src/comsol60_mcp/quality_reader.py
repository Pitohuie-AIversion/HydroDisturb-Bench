"""COMSOL 6.0 stage-local scalar evaluation adapter delegating to comsol_mcp_core.quality_reader."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import comsol_mcp_core.quality_reader as _core
from comsol_mcp_core.compatibility import PROFILE_60 as _PROFILE
from comsol_mcp_core.quality_reader import evaluate_reference

from .reference_run import read_metrics, series_digest


def evaluation_code(
    checks: list[dict[str, Any]],
    *,
    study: bool = False,
    profile: Any = _PROFILE,
) -> str:
    return _core.evaluation_code(checks, study=study, profile=profile)


def check_result(
    checks: list[dict[str, Any]],
    progress: Path,
    log: str,
    frames: int | None,
    previous: dict[str, Any] | None,
    *,
    stage: dict[str, Any] | None = None,
    reference: dict[str, Any] | None = None,
    profile: Any = _PROFILE,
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
        evaluate_ref_fn=evaluate_reference,
        read_metrics_fn=read_metrics,
        series_digest_fn=series_digest,
    )


__all__ = ["check_result", "evaluate_reference", "evaluation_code"]
