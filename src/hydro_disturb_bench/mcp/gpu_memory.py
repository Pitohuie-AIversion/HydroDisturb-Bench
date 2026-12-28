"""Estimate per-device cuDSS demand independently of the JVM's resident RAM."""

from __future__ import annotations

from typing import Any

from .memory_estimate import estimate_peak_memory


def estimate(profile: dict[str, Any]) -> dict[str, Any]:
    """Use the existing envelope and power-law estimator with GPU-only samples."""
    allowed = {"samples", "target_dofs", "safety_factor", "exponent", "calibration"}
    if not isinstance(profile, dict) or profile.keys() - allowed:
        raise ValueError("gpu_memory_profile accepts samples, target_dofs, safety_factor, exponent and calibration")
    if "calibration" in profile and profile["calibration"] != "direct_3d":
        raise ValueError("gpu_memory_profile.calibration must be direct_3d")
    samples = profile.get("samples")
    if not isinstance(samples, list) or not samples:
        raise ValueError("gpu_memory_profile.samples must be a nonempty list")
    translated = []
    for i, sample in enumerate(samples):
        if (
            not isinstance(sample, dict)
            or sample.keys() - {"dofs", "gpu_peak_bytes"}
            or "gpu_peak_bytes" not in sample
        ):
            raise ValueError(f"gpu_memory_profile.samples[{i}] requires gpu_peak_bytes and optional dofs")
        row = {"peak_bytes": sample["gpu_peak_bytes"]}
        if "dofs" in sample:
            row["dofs"] = sample["dofs"]
        translated.append(row)
    try:
        result = estimate_peak_memory({**profile, "samples": translated})
    except ValueError as exc:
        message = str(exc).replace("memory_profile", "gpu_memory_profile").replace(
            "].peak_bytes", "].gpu_peak_bytes"
        )
        raise ValueError(message) from exc
    result["scope"] = "cudss_device_memory"
    result["warnings"] = [w.replace("RAM", "GPU memory") for w in result["warnings"]]
    result["warnings"].append(
        "Use comparable cuDSS workloads on the same device. Sampled peaks can miss brief "
        "allocations. This estimate does not reserve memory or bound factorization fill-in."
    )
    return result


def checkpoint_summary(job: dict) -> dict | None:
    """Include only accepted cuDSS samples with runtime confirmation."""
    samples = [
        cp for cp in job.get("checkpoints", [])
        if isinstance(cp, dict)
        and cp.get("solver_backend") == "cudss"
        and cp.get("solver_backend_evidence") == "cudss_log_and_settings"
        and type(cp.get("gpu_memory_sampled_peak_bytes")) is int
        and cp["gpu_memory_sampled_peak_bytes"] > 0
        and not cp.get("gpu_memory_sampling_error")
    ]
    if not samples:
        return None
    largest = max(samples, key=lambda cp: cp["gpu_memory_sampled_peak_bytes"])
    return {
        "gpu_memory_sampled_peak_bytes": largest["gpu_memory_sampled_peak_bytes"],
        "gpu_memory_sample_scope": largest.get("gpu_memory_sample_scope"),
        "peak_stage_index": largest["index"],
        "measured_stages": len(samples),
        "all_stages_measured": len(samples) == len(job["plan"]),
    }


def apply_limit(backend: dict[str, Any], required: int) -> None:
    """Resolve a shortfall before dispatch. Workers always receive a pinned backend."""
    if backend["selected"] != "cudss" or not required:
        return
    capability = backend["capability"]
    info = capability.get("device_memory") or {}
    free, total = info.get("free_bytes"), info.get("total_bytes")
    if (
        info.get("error") or type(free) is not int or type(total) is not int
        or total <= 0 or not 0 <= free <= total
    ):
        reason = f"Free GPU memory unknown, {required} bytes required"
    elif free < required:
        reason = f"Free GPU memory {free} bytes below required {required} bytes"
    else:
        return
    auto = backend["requested"] == "auto"
    backend.update(selected="cpu" if auto else None, ready=auto, reason=reason)
