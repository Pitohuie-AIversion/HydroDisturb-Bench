"""COMSOL 6.0 restart timescale adapter delegating to comsol_mcp_core.restart_timescale."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from typing import Any

import comsol_mcp_core.restart_timescale as _core
from comsol_mcp_core.compatibility import PROFILE_60 as _PROFILE
from comsol_mcp_core.file_transactions import compute_file_hash
from comsol_mcp_core.restart_timescale import validate_fields

from . import toolbox

_MARKER = _core.marker(_PROFILE)
execute_java = toolbox.execute_java


def _snippet(tag: str, fields: list[str]) -> str:
    return _core._snippet(tag, fields, profile=_PROFILE)


def _decode(log: str, cp: dict[str, Any], fields: list[str]) -> dict[str, Any]:
    return _core._decode(log, cp, fields, profile=_PROFILE)


def estimate(
    d: Path,
    job: dict[str, Any],
    index: int,
    fields: list[str],
    timeout: float,
    *,
    compute_hash_fn: Callable[[Path], str] = compute_file_hash,
) -> dict[str, Any]:
    return _core.estimate(
        d,
        job,
        index,
        fields,
        timeout,
        execute_java_fn=execute_java,
        compute_hash_fn=compute_hash_fn,
        profile=_PROFILE,
    )


__all__ = [
    "_MARKER",
    "_decode",
    "_snippet",
    "estimate",
    "execute_java",
    "validate_fields",
]
