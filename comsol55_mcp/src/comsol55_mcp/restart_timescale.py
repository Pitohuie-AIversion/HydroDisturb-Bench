"""COMSOL 5.5 restart timescale estimation adapter delegating to comsol_mcp_core.restart_timescale."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import comsol_mcp_core.restart_timescale as _core
from comsol_mcp_core.compatibility import PROFILE_55 as _PROFILE
from comsol_mcp_core.file_transactions import compute_file_hash
from comsol_mcp_core.restart_timescale import validate_fields

from . import toolbox

_MARKER = _core.marker(_PROFILE)
execute_java = toolbox.execute_java
_ORIG_EXECUTE_JAVA = execute_java


def _execute_java(*args: Any, **kwargs: Any) -> dict[str, Any]:
    if execute_java is not _ORIG_EXECUTE_JAVA:
        return execute_java(*args, **kwargs)
    return toolbox.execute_java(*args, **kwargs)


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
) -> dict[str, Any]:
    return _core.estimate(
        d,
        job,
        index,
        fields,
        timeout,
        execute_java_fn=_execute_java,
        compute_hash_fn=compute_file_hash,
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
