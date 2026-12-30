"""Thin adapter delegating to comsol_mcp_core.cudss_options for COMSOL 6.4."""

from __future__ import annotations

import comsol_mcp_core.cudss_options as _core
from comsol_mcp_core.cudss_options import (
    _FIELDS,
    KEY,
    MARKER,
    _encode,
    device_mask,
    java,
    marker,
    normalize,
    verify_marker,
    verify_plan,
)

from . import gpu, gpu_memory


def check_devices(backend: dict, options: dict, floor: int) -> None:
    _core.check_devices(backend, options, floor, gpu_mod=gpu, gpu_memory_mod=gpu_memory)


__all__ = [
    "KEY",
    "MARKER",
    "_FIELDS",
    "_encode",
    "check_devices",
    "device_mask",
    "java",
    "marker",
    "normalize",
    "verify_marker",
    "verify_plan",
]
