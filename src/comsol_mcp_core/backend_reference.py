"""Opt-in, like-for-like CPU/cuDSS comparisons of independent continuous solves."""

from __future__ import annotations

from pathlib import Path

from . import solver_backend
from .compatibility import PROFILE_64, ComsolVersionProfile
from .errors import ModelValidationError


def check_plan(plan: list[dict], checks: list[dict]) -> None:
    if (
        len(plan) != 1
        or not plan[0].get("times")
        or not plan[0].get("solver")
        or plan[0].get("transient_mode") != "restart"
        or plan[0].get("seed") is not False
        or plan[0].get("solver_backend") not in ("cpu", "cudss")
        or any("max_first_new_error" in c or "max_seam_gap" in c for c in checks)
    ):
        raise ValueError(
            "Backend comparison requires one continuous transient solve with cpu or cudss, "
            "without studies, restart-only limits or replay"
        )


def _opposite(candidate: str, baseline: str) -> None:
    if (candidate, baseline) not in (("cpu", "cudss"), ("cudss", "cpu")):
        raise ModelValidationError("Backend comparison requires opposite CPU and cuDSS runs")


def _evidence(cp: dict) -> dict:
    solver_backend.verify_routes(cp, required=True)
    routes = cp["solver_backend_routes"]
    if not routes["direct"] or routes["unresolved"]:
        raise ModelValidationError(
            "Backend comparison needs a selected Direct node and resolved routes"
        )
    backend = cp.get("solver_backend")
    if backend not in ("cpu", "cudss"):
        raise ModelValidationError("Missing backend comparison solver selection")
    if backend == "cpu" and cp["solver_backend_evidence"] != "settings_only":
        raise ModelValidationError("Unexpected GPU evidence for a CPU comparison")
    if backend == "cudss" and cp["solver_backend_evidence"] != "cudss_log_and_settings":
        raise ModelValidationError("Backend comparison needs native cuDSS execution evidence")
    return routes


def verify_log(
    cp: dict,
    path: Path,
    *,
    profile: ComsolVersionProfile = PROFILE_64,
) -> None:
    """Recheck the private control records, including the independent native GPU banner."""
    _evidence(cp)
    solver_backend.verify_saved_log(cp, path, profile=profile)


def bind(
    ref: dict,
    target: dict,
    cp: dict,
    path: Path,
    *,
    profile: ComsolVersionProfile = PROFILE_64,
) -> dict:
    """Pin the baseline independently of the caller's requested tolerances."""
    if ref.get("reference") or ref.get("reference_job_id") or not cp.get("quality_sha256"):
        raise ModelValidationError("Backend comparison needs an independently accepted reference")
    _opposite(target["solver_backend"], cp.get("solver_backend"))
    verify_log(cp, path, profile=profile)
    return dict(
        mode="backend",
        solver_backend=cp["solver_backend"],
        solver_backend_evidence=cp["solver_backend_evidence"],
        solver_backend_sha256=cp["solver_backend_sha256"],
        solver_backend_routes=cp["solver_backend_routes"],
        solver_dofs=cp.get("solver_dofs"),
    )


def check_routes(receipt: dict, routes: dict | None) -> None:
    if not routes or receipt.get("solver_backend_routes") != routes:
        raise ModelValidationError("Linear solver assignments differ from the backend reference")


def check_result(receipt: dict, cp: dict) -> None:
    _opposite(cp.get("solver_backend"), receipt.get("solver_backend"))
    check_routes(receipt, _evidence(cp))
    if cp.get("solver_dofs") != receipt.get("solver_dofs"):
        raise ModelValidationError("Degrees of freedom differ from the backend reference")


def check_binding(job: dict) -> None:
    """Keep legacy segmentation receipts valid, but never allow a mode downgrade."""
    mode = job.get("reference_mode", "segmentation")
    receipt = job.get("reference") or {}
    if not isinstance(receipt, dict):
        raise ModelValidationError("Invalid reference receipt")
    if mode == "segmentation" and "mode" not in receipt:
        return
    if (
        mode != "backend"
        or receipt.get("mode") != mode
        or not job.get("reference_job_id")
        or job.get("solver_backend_requested") != job.get("solver_backend")
        or not any(isinstance(c, dict) and "max_abs_error" in c for c in job.get("quality_checks") or ())
    ):
        raise ModelValidationError("Missing or inconsistent backend reference binding")
    try:
        check_plan(job["plan"], job["quality_checks"])
    except ValueError as exc:
        raise ModelValidationError("Invalid backend comparison plan") from exc
    _opposite(job["solver_backend"], receipt.get("solver_backend"))
    for cp in job["checkpoints"]:
        check_result(receipt, cp)
