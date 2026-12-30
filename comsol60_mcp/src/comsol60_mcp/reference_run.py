"""COMSOL 6.0 continuous reference adapter delegating to comsol_mcp_core.reference_run."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import comsol_mcp_core.reference_run as _core
from comsol_mcp_core.compatibility import PROFILE_60 as _PROFILE
from comsol_mcp_core.reference_run import acceptance_digest, check_request, series_digest

_METRIC_PREFIX = _PROFILE.metric_marker.encode("ascii")


def read_metrics(lines: Any, count: int, frames: int | None) -> list[list[float]]:
    return _core.read_metrics(lines, count, frames, metric_prefix=_METRIC_PREFIX, profile=_PROFILE)


def bind_reference(
    directory: Path,
    ref: dict[str, Any],
    source_sha256: str,
    plan: list[dict[str, Any]],
    checks: list[dict[str, Any]],
) -> dict[str, Any]:
    return _core.bind_reference(
        directory, ref, source_sha256, plan, checks, profile=_PROFILE
    )


__all__ = [
    "_METRIC_PREFIX",
    "acceptance_digest",
    "bind_reference",
    "check_request",
    "read_metrics",
    "series_digest",
]
