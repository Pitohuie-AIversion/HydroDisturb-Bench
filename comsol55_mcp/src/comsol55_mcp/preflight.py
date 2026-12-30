"""Host snapshots and optional short-lived license probes for COMSOL 5.5 work."""

from __future__ import annotations

import shutil
from pathlib import Path
from typing import Any

import comsol_mcp_core.preflight as _core
from comsol_mcp_core.compatibility import PROFILE_55 as _PROFILE
from comsol_mcp_core.preflight import failure_code, validate_limits

from . import identity, license_probe
from .java_bridge import java_temp_roots
from .license_probe import LicenseMode

_available_memory = _core._available_memory


def version_block(preview: bool, **extra: Any) -> dict[str, Any] | None:
    return _core.version_block(
        preview,
        profile=_PROFILE,
        server_identity_fn=identity.server_identity,
        **extra,
    )


def check_resources(
    source: Path | None,
    output: Path | None,
    job_root: Path | None,
    *,
    min_free_disk_bytes: int | None = None,
    min_available_memory_bytes: int | None = None,
    publish_only: bool = False,
    memory_profile: dict[str, Any] | None = None,
    license_check: LicenseMode = "off",
    license_products: list[str] | None = None,
    process_runner: Any = None,
) -> dict[str, Any]:
    return _core.check_resources(
        source,
        output,
        job_root,
        min_free_disk_bytes=min_free_disk_bytes,
        min_available_memory_bytes=min_available_memory_bytes,
        publish_only=publish_only,
        memory_profile=memory_profile,
        license_check=license_check,
        license_products=license_products,
        process_runner=process_runner,
        profile=_PROFILE,
        available_memory_fn=_available_memory,
        shutil_mod=shutil,
        license_validate_fn=license_probe.validate_request,
        license_probe_fn=license_probe.probe,
        java_temp_roots_fn=java_temp_roots,
    )


__all__ = [
    "_available_memory",
    "check_resources",
    "failure_code",
    "shutil",
    "validate_limits",
    "version_block",
]
