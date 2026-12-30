"""Thin adapter delegating to comsol_mcp_core.restart_timescale for COMSOL 6.4."""

from __future__ import annotations

from pathlib import Path

import comsol_mcp_core.restart_timescale as _core
from comsol_mcp_core.compatibility import PROFILE_64
from comsol_mcp_core.restart_timescale import _MARKER, validate_fields

from ..comsol_java.bridge import compute_file_hash
from ..comsol_toolbox.toolbox import execute_java


def _snippet(tag: str, fields: list[str]) -> str:
    return _core._snippet(tag, fields, profile=PROFILE_64)


def _decode(log: str, cp: dict, fields: list[str]) -> dict:
    return _core._decode(log, cp, fields, profile=PROFILE_64)


def estimate(d: Path, job: dict, index: int, fields: list[str], timeout: float) -> dict:
    return _core.estimate(
        d,
        job,
        index,
        fields,
        timeout,
        execute_java_fn=execute_java,
        compute_hash_fn=compute_file_hash,
        profile=PROFILE_64,
    )


__all__ = [
    "_MARKER",
    "_decode",
    "_snippet",
    "compute_file_hash",
    "estimate",
    "execute_java",
    "validate_fields",
]
