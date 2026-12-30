"""Per-job cuDSS controls. Never change the MCP process's CUDA visibility."""

from __future__ import annotations

import json
import os
import re
from typing import Any

from .compatibility import PROFILE_64, ComsolVersionProfile
from .errors import ModelValidationError

KEY = "gpu_options"
MARKER = "HYDRO_CUDSS_OPTIONS="
_FIELDS = {
    "gpu_ids",
    "use_multiple_gpus",
    "hybrid_compute",
    "hybrid_memory_mode",
    "gpu_memory_fraction",
    "precision",
}


def marker_prefix(profile: ComsolVersionProfile = PROFILE_64) -> str:
    return f"{profile.log_prefix}_CUDSS_OPTIONS="


def normalize(request: dict, backend: str) -> dict:
    if backend != "cudss":
        raise ValueError("Explicit GPU controls require solver_backend='cudss'")
    if not isinstance(request, dict) or not request or request.keys() - _FIELDS:
        raise ValueError("Invalid cuDSS options")
    options = {k: v for k, v in request.items() if v is not None}
    ids = options.get("gpu_ids")
    if ids is not None and (
        not isinstance(ids, list)
        or not ids
        or len(ids) > 256
        or any(type(i) is not int or not 0 <= i < 2**31 for i in ids)
        or len(set(ids)) != len(ids)
    ):
        raise ValueError("gpu_ids must be a nonempty list of distinct nonnegative CUDA indices")
    multi = options.setdefault("use_multiple_gpus", ids is not None and len(ids) > 1)
    if type(multi) is not bool or type(options.setdefault("hybrid_compute", False)) is not bool:
        raise ValueError("use_multiple_gpus and hybrid_compute must be boolean")
    if ids is not None and multi != (len(ids) > 1):
        raise ValueError("use_multiple_gpus must agree with the number of gpu_ids")
    if options.setdefault("precision", "double") != "double":
        raise ValueError("This solver path requires double precision")
    if options.get("hybrid_memory_mode", "auto") not in ("auto", "always", "never"):
        raise ValueError("Unknown cuDSS hybrid_memory_mode")
    if "gpu_memory_fraction" in options:
        value = options["gpu_memory_fraction"]
        if type(value) not in (float, int) or not 0 < value <= 1:
            raise ValueError("gpu_memory_fraction must be in (0, 1]")
        if options.setdefault("hybrid_memory_mode", "auto") != "auto":
            raise ValueError("gpu_memory_fraction requires hybrid_memory_mode='auto'")
        options["gpu_memory_fraction"] = float(value)
    return options


def verify_plan(job: dict) -> None:
    expected = job.get(KEY)
    try:
        if KEY in job and normalize(expected, job.get("solver_backend")) != expected:
            raise ValueError("Inconsistent settings")
        for row in [job.get("resource_limits", {}), *job["plan"], *job["checkpoints"]]:
            if (KEY in row) != (KEY in job) or _encode(row.get(KEY)) != _encode(expected):
                raise ValueError("GPU options changed between stages")
    except (TypeError, ValueError) as exc:
        raise ModelValidationError("Invalid or inconsistent saved cuDSS options") from exc


def device_mask(ids: list[int]) -> str:
    """Indices refer to the caller's CUDA-visible devices, including scheduler masks."""
    parent = os.environ.get("CUDA_VISIBLE_DEVICES")
    if parent is None:
        return ",".join(map(str, ids))
    visible = [token.strip() for token in parent.split(",")]
    if max(ids) >= len(visible) or not all(
        re.fullmatch(r"(?:[0-9]+|(?:GPU|MIG)-[A-Za-z0-9/-]+)", v) for v in visible[: max(ids) + 1]
    ):
        raise ValueError("gpu_ids exceed inherited CUDA_VISIBLE_DEVICES")
    return ",".join(visible[i] for i in ids)


def check_devices(
    backend: dict,
    options: dict,
    floor: int,
    *,
    gpu_mod: Any,
    gpu_memory_mod: Any,
) -> None:
    """Probe the actual mask. A free-memory threshold applies per selected card."""
    if not backend["ready"]:
        return
    cap = backend["capability"]
    count = cap.get("visible_device_count")
    ids = options.get("gpu_ids")
    multi = options["use_multiple_gpus"]
    try:
        if not count or (multi and count < 2) or (ids and max(ids) >= count):
            raise ValueError(f"Requested GPU selection unavailable: {count} visible CUDA device(s)")
        if ids:
            mask = device_mask(ids)
            cap = gpu_mod.inspect(device_mask=mask)
            backend["capability"] = cap
            if not cap["ready"] or cap.get("visible_device_count") != len(ids):
                raise ValueError("Requested CUDA device mask failed validation")
        if multi and floor:
            for i in (ids or range(count))[1:]:
                other = gpu_mod.select("cudss", gpu_mod.inspect(device_mask=device_mask([i])))
                gpu_memory_mod.apply_limit(other, floor)
                if not other["ready"]:
                    raise ValueError(f"GPU {i}: {other['reason']}")
    except ValueError as exc:
        backend.update(ready=False, selected=None, reason=str(exc))


def _encode(options: dict | None) -> str:
    return json.dumps(options, sort_keys=True, separators=(",", ":"), allow_nan=False)


def java(options: dict | None, *, verify: bool) -> str:
    """Set or independently read back each active Direct node."""
    opts = normalize(options or {"precision": "double"}, "cudss")
    values = {
        "cudssprecision": "double",
        "cudssmultigpusinglenode": "on" if opts["use_multiple_gpus"] else "off",
        "cudssusehybridcompute": "on" if opts["hybrid_compute"] else "off",
    }
    if "hybrid_memory_mode" in opts:
        values["cudsshybridmemory"] = opts["hybrid_memory_mode"]
    if "gpu_memory_fraction" in opts:
        # A model's explicit MB limit would otherwise override the fraction.
        values["cudssusermemorylimitactive"] = "off"
        values["cudssmemoryfactor"] = opts["gpu_memory_fraction"]
    lines = []
    for key, value in values.items():
        literal = json.dumps(value)
        if not verify:
            lines.append(f'hdNode.set("{key}", {literal});')
            continue
        mismatch = (
            f'!{literal}.equals(hdNode.getString("{key}"))'
            if isinstance(value, str)
            else f'Double.compare(hdNode.getDouble("{key}"), {literal}) != 0'
        )
        lines.append(f'if ({mismatch}) throw new IllegalStateException("cuDSS {key} readback mismatch");')
    return "\n".join(lines)


def marker(options: dict | None, *, profile: ComsolVersionProfile = PROFILE_64) -> str:
    if not options:
        return ""
    code = ""
    if ids := options.get("gpu_ids"):
        mask = json.dumps(device_mask(ids))
        code = f"""
        if (!{mask}.equals(System.getenv("CUDA_VISIBLE_DEVICES")))
            throw new IllegalStateException("CUDA device visibility mismatch");
        """
    prefix = marker_prefix(profile)
    return code + f"System.out.println({json.dumps(prefix + _encode(options))});\n"


def verify_marker(
    stage: dict,
    log: str,
    *,
    profile: ComsolVersionProfile = PROFILE_64,
) -> None:
    prefix = marker_prefix(profile)
    lines = [line for line in log.splitlines() if line.startswith(prefix)]
    if lines != ([prefix + _encode(stage[KEY])] if KEY in stage else []):
        raise ModelValidationError("Missing or inconsistent cuDSS options readback")
