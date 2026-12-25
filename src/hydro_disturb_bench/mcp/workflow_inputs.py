"""Validate workflow arguments before accessing COMSOL or probing a license."""

from __future__ import annotations

import sys
from pathlib import Path
from typing import Any

from ..comsol_toolbox.toolbox import _RAW_WIRE_LIST_KEYS
from .safety import (
    ERR_COW_VIOLATION,
    ERR_INVALID_PARAMETER,
    exception_to_error_response,
    format_error,
    validate_cow_paths,
)


def invalid(message: str) -> dict[str, Any]:
    return format_error(ERR_INVALID_PARAMETER, message)


def check_paths(
    source: str | None,
    output: str | None,
    timeout_sec: float = 120.0,
    *,
    allow_overwrite: bool = False,
    lock_dir: str | None = None,
    require_source: bool = False,
    require_output: bool = False,
    suffix: str = ".mph",
) -> dict[str, Any] | None:
    """Use identical path checks for direct Python and MCP calls, including optional paths."""
    if type(timeout_sec) not in (int, float) or not 0 < timeout_sec <= sys.float_info.max:
        return invalid("timeout_sec must be a finite positive number")
    if type(allow_overwrite) is not bool:
        return invalid("allow_overwrite must be a boolean")
    for name, value, required in (
        ("source model", source, require_source),
        ("output file", output, require_output),
        ("lock_dir", lock_dir, False),
    ):
        if value is None and not required:
            continue
        if not isinstance(value, (str, Path)) or not str(value).strip() or "\0" in str(value):
            return invalid(f"Expected a nonblank path for {name}")
    try:
        err = validate_cow_paths(source, output, allow_overwrite=allow_overwrite)
        if err:
            return err
        if output is not None:
            dst = Path(output)
            if dst.suffix.lower() != suffix:
                return invalid(f"Expected a {suffix} output file")
            if dst.exists():
                if not dst.is_file():
                    return invalid("Expected a regular output file")
                if source is not None and dst.samefile(source):
                    return format_error(ERR_COW_VIOLATION, "Output aliases the source model")
            if dst.parent.exists() and not dst.parent.is_dir():
                return invalid("The output parent must be a directory")
        if lock_dir is not None:
            lock = Path(lock_dir)
            if lock.exists() and not lock.is_dir():
                return invalid("lock_dir must be a directory")
    except (OSError, ValueError, RuntimeError) as exc:
        return exception_to_error_response(exc)
    return None


def check_operations(name: str, items: Any) -> dict[str, Any] | None:
    """Flat Java workflows must not silently drop malformed entries."""
    if not isinstance(items, list):
        return invalid(f"{name} must be an array of objects")
    for index, item in enumerate(items):
        if not isinstance(item, dict):
            return invalid(f"{name}[{index}] must be an object")
        if "action" in item and (not isinstance(item["action"], str) or not item["action"].strip()):
            return invalid(f"{name}[{index}].action must be a nonblank string")
    return None


def check_plan(plan: dict[str, Any]) -> dict[str, Any] | None:
    """Check both typed workflow sections and flat Java action arrays."""
    if not isinstance(plan, dict):
        return invalid("plan must be an object")
    for key in (*_RAW_WIRE_LIST_KEYS, "postprocess", "parameters"):
        if key not in plan:
            continue
        value = plan[key]
        if key in ("mesh", "study", "postprocess"):
            if value is None:
                continue
            if isinstance(value, dict):
                value = [value]
        if key == "parameters" and isinstance(value, dict):
            if "actions" not in value or not isinstance(value["actions"], list):
                continue
            value = value["actions"]
        if err := check_operations(key, value):
            return err
    return None
