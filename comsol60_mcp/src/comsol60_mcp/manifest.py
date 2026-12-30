"""COMSOL 6.0 Model API subsystem manifest adapter delegating to comsol_mcp_core.manifest."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import comsol_mcp_core.manifest as _core
from comsol_mcp_core.compatibility import PROFILE_60 as _PROFILE
from comsol_mcp_core.manifest import MODEL_API_SUBSYSTEMS, UNSUPPORTED_IN_60, get_subsystem_manifest


def get_unsupported_60_summary() -> dict[str, Any]:
    return _core.get_unsupported_summary(_PROFILE)


def verify_layer_manifest_parity() -> dict[str, Any]:
    pkg_dir = Path(__file__).resolve().parent
    return _core.verify_layer_manifest_parity_for_profile(
        _PROFILE,
        pkg_dir=pkg_dir,
        java_dir=pkg_dir / "java",
        mcp_dir=pkg_dir,
    )


__all__ = [
    "MODEL_API_SUBSYSTEMS",
    "UNSUPPORTED_IN_60",
    "get_subsystem_manifest",
    "get_unsupported_60_summary",
    "verify_layer_manifest_parity",
]
