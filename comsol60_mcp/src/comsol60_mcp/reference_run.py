"""COMSOL 6.0 continuous reference adapter delegating to comsol_mcp_core.reference_run."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import comsol_mcp_core.reference_run as _core
from comsol_mcp_core.compatibility import PROFILE_60 as _PROFILE
from comsol_mcp_core.compatibility import ComsolVersionProfile
from comsol_mcp_core.reference_run import (
    acceptance_digest,
    check_request,
    failure_guidance,
    history_summary,
    series_digest,
)

_METRIC_PREFIX = _PROFILE.metric_marker.encode("ascii")


def read_metrics(
    lines: Any,
    count: int,
    frames: int | None,
    *,
    metric_prefix: bytes | str | None = None,
    profile: ComsolVersionProfile = _PROFILE,
) -> list[list[float]]:
    resolved_prefix = (
        _METRIC_PREFIX if metric_prefix is None and profile is _PROFILE else metric_prefix
    )
    return _core.read_metrics(
        lines, count, frames, metric_prefix=resolved_prefix, profile=profile
    )


def verified_window(
    lines: Any,
    stage: dict[str, Any],
    checks: list[dict[str, Any]],
    frames: int,
    digest: str,
    index: int,
    offset: int,
    limit: int,
    *,
    metric_prefix: bytes | str | None = None,
    profile: ComsolVersionProfile = _PROFILE,
) -> list[float]:
    resolved_prefix = (
        _METRIC_PREFIX if metric_prefix is None and profile is _PROFILE else metric_prefix
    )
    return _core.verified_window(
        lines,
        stage,
        checks,
        frames,
        digest,
        index,
        offset,
        limit,
        metric_prefix=resolved_prefix,
        profile=profile,
    )


def verify_fixed_log(
    stage: dict[str, Any],
    cp: dict[str, Any],
    path: Path,
    *,
    profile: ComsolVersionProfile = _PROFILE,
) -> int | None:
    return _core.verify_fixed_log(stage, cp, path, profile=profile)


def bind_reference(
    directory: Path,
    ref: dict[str, Any],
    source_sha256: str,
    plan: list[dict[str, Any]],
    checks: list[dict[str, Any]],
    *,
    window: tuple[str, int, int] | None = None,
    mode: str = "segmentation",
    profile: ComsolVersionProfile = _PROFILE,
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
    "_METRIC_PREFIX",
    "acceptance_digest",
    "bind_reference",
    "check_request",
    "failure_guidance",
    "history_summary",
    "read_metrics",
    "series_digest",
    "verified_window",
    "verify_fixed_log",
]
