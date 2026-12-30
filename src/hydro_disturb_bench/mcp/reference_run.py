"""Thin adapter delegating to comsol_mcp_core.reference_run for COMSOL 6.4."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import comsol_mcp_core.reference_run as _core
from comsol_mcp_core.compatibility import PROFILE_64, ComsolVersionProfile
from comsol_mcp_core.reference_run import (
    acceptance_digest,
    check_request,
    failure_guidance,
    history_summary,
    metric_key,
    series_digest,
)


def read_metrics(
    lines: Any,
    count: int,
    frames: int | None,
    *,
    profile: ComsolVersionProfile = PROFILE_64,
) -> list[list[float]]:
    return _core.read_metrics(lines, count, frames, profile=profile)


def verified_window(
    lines: Any,
    stage: dict,
    checks: list[dict],
    frames: int,
    digest: str,
    index: int,
    offset: int,
    limit: int,
    *,
    profile: ComsolVersionProfile = PROFILE_64,
) -> list[float]:
    return _core.verified_window(
        lines,
        stage,
        checks,
        frames,
        digest,
        index,
        offset,
        limit,
        profile=profile,
    )


def verify_fixed_log(
    stage: dict,
    cp: dict,
    path: Path,
    *,
    profile: ComsolVersionProfile = PROFILE_64,
) -> int | None:
    return _core.verify_fixed_log(stage, cp, path, profile=profile)


def bind_reference(
    directory: Path,
    ref: dict,
    source_sha256: str,
    plan: list[dict],
    checks: list[dict],
    *,
    window: tuple[str, int, int] | None = None,
    mode: str = "segmentation",
    profile: ComsolVersionProfile = PROFILE_64,
) -> dict[str, Any]:
    return _core.bind_reference(
        directory,
        ref,
        source_sha256,
        plan,
        checks,
        window=window,
        mode=mode,
        profile=profile,
    )


__all__ = [
    "acceptance_digest",
    "bind_reference",
    "check_request",
    "failure_guidance",
    "history_summary",
    "metric_key",
    "read_metrics",
    "series_digest",
    "verified_window",
    "verify_fixed_log",
]
