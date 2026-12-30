"""Compare each real restart to its own continuous trace, including both seam copies."""

from __future__ import annotations

import math
from pathlib import Path
from typing import Any

from . import checkpoint_series, fixed_bdf, reference_run
from .compatibility import PROFILE_64, ComsolVersionProfile
from .errors import ModelValidationError
from .restart_plan import fixed_sampling


def _larger(current: dict | None, candidate: dict) -> dict:
    if current is None or abs(candidate["signed_error"]) > abs(current["signed_error"]):
        return candidate
    return current


def _read_run(
    d: Path,
    job: dict,
    metric: int,
    grid: checkpoint_series.TimeGrid,
    ref: dict,
    limits: dict,
    *,
    profile: ComsolVersionProfile = PROFILE_64,
) -> dict:
    """Stream the log for each accepted segment once. Resolve ties in acquisition order."""
    check = job["quality_checks"][metric]
    baseline = ref["rows"][check["name"]]
    if ref["times"] != grid.points or len(baseline) != len(grid.points):
        raise ModelValidationError("Continuous reference does not cover the entire output grid")
    fixed = "bdf_fixed_step_s" in job["plan"][0]
    order = fixed_bdf.order(ref["receipt"]) if fixed else None
    if fixed and any(fixed_bdf.order(s) != order for s in job["plan"]):
        raise ModelValidationError("Configured fixed BDF order differs from the continuous reference")
    peak_reference = max(map(abs, baseline))
    worst = first_new = worst_seam = previous = None
    initial_peak = restarted_peak = None
    count = violations = 0
    sampling = []
    for number, cp in enumerate(job["checkpoints"], 1):
        kwargs: dict[str, Any] = {"grid": grid, "verify_solver": True}
        if profile is not PROFILE_64:
            kwargs["profile"] = profile
        stage, values, base, first, startup_steps = checkpoint_series.verified_values(
            d, job, number, metric, 0, cp["saved_frames"], **kwargs
        )
        if startup_steps is not None and number > 1:
            sampling.append(fixed_sampling(stage, startup_steps)["fixed_step_sampling"])
        if len(values) != len(stage["times"]) or first != (2 if number > 1 else None):
            raise ModelValidationError("Missing restart frames or unexpected reference offset")
        location = dict(checkpoint_index=number, accepted_trial=checkpoint_series.accepted_trial(cp))
        if "restart_variables_timestep_s" in cp:
            location["restart_variables_timestep_s"] = cp["restart_variables_timestep_s"]
        if "restart_history_feature" in cp:
            location["restart_history_feature"] = cp["restart_history_feature"]
        peak = startup = seam = None
        for frame, value in enumerate(values, 1):
            count += 1
            pos = base + frame - 1
            delta = value - baseline[pos]
            if not math.isfinite(delta):
                raise ModelValidationError("Nonfinite reference error")
            failed = abs(delta) > limits["max_abs_error"]
            advanced = number > 1 and frame > 1
            if (
                peak is None
                or abs(delta) > abs(peak["signed_error"])
                or frame == first
                or (
                    advanced
                    and (restarted_peak is None or abs(delta) > abs(restarted_peak["signed_error"]))
                )
            ):
                point = dict(
                    **location,
                    frame=frame,
                    global_frame=pos + 1,
                    time_s=grid.points[pos],
                    value=value,
                    reference_value=baseline[pos],
                    signed_error=delta,
                )
                peak = _larger(peak, point)
                if advanced:
                    restarted_peak = _larger(restarted_peak, point)
                if frame == first:
                    startup = point
                    first_new = _larger(first_new, point)
                    failed |= abs(delta) > limits["max_first_new_error"]
            if frame == 1 and previous is not None:
                seam = value - previous
                if not math.isfinite(seam):
                    raise ModelValidationError("Nonfinite seam gap")
                worst_seam = _larger(
                    worst_seam,
                    dict(
                        **location,
                        frame=1,
                        global_frame=pos + 1,
                        time_s=grid.points[pos],
                        value=value,
                        previous_value=previous,
                        signed_error=seam,
                    ),
                )
                failed |= limits["max_seam_gap"] is not None and abs(seam) > limits["max_seam_gap"]
            violations += failed
        worst = _larger(worst, peak)
        if number == 1:
            initial_peak = peak
        previous = values[-1]
        summary = next(c for c in cp["quality"]["checks"] if c["name"] == check["name"])
        receipt = summary["reference"]
        expected = dict(
            max_abs_error=abs(peak["signed_error"]),
            max_abs_error_frame=peak["frame"],
            max_abs_error_time_s=peak["time_s"],
            worst_value=peak["value"],
            worst_reference_value=peak["reference_value"],
            peak_reference=peak_reference,
            first_new_signed_error=startup and startup["signed_error"],
            first_new_value=startup and startup["value"],
            first_new_time_s=startup and startup["time_s"],
            first_new_reference_value=startup and startup["reference_value"],
        )
        if (
            summary.get("seam_gap") != (abs(seam) if seam is not None else None)
            or summary["first"] != values[0]
            or summary["last"] != previous
            or any(
                k not in receipt or type(receipt[k]) is bool or receipt[k] != v
                for k, v in expected.items()
            )
        ):
            raise ModelValidationError(
                "Saved restart error summary differs from the verified series"
            )

    stage = job["plan"][0]
    coverage: dict[str, Any] = {}
    if sampling:
        skipped = sum(s["first_new_solver_step"] > 1 for s in sampling)
        coverage = dict(
            restarts_missing_first_step=skipped,
            latest_first_new_solver_step=max(s["first_new_solver_step"] for s in sampling),
            min_consecutive_steps_saved=min(s["consecutive_steps_saved"] for s in sampling),
            unsaved_bdf1_steps=sum(s["unsaved_bdf1_steps"] for s in sampling),
        )
        if order == 1:
            coverage["unsaved_order1_steps"] = sum(s["unsaved_order1_steps"] for s in sampling)
        if skipped:
            coverage["warning"] = (
                "Tolerance applies to saved outputs only. The first internal step is missing at one or more restarts."
            )
    return dict(
        job_id=job["job_id"],
        reference_job_id=ref["receipt"]["job_id"],
        source_sha256=job["source_sha256"],
        output_sha256=job["output_sha256"],
        reference_series_sha256=ref["receipt"]["series_sha256"],
        solver_backend=job.get("solver_backend", "cpu"),
        solver_cores=stage.get("solver_cores"),
        solver_dofs=job["checkpoints"][0].get("solver_dofs"),
        solver_tag=stage["solver"],
        bdf_fixed_step_s=stage.get("bdf_fixed_step_s"),
        max_step_s=stage.get("max_step_s"),
        **({"bdf_fixed_order": order} if fixed else {}),
        **reference_run.history_summary(job),
        bdf_relative_tolerance=stage.get("bdf_relative_tolerance"),
        bdf_segregated_tolerance_factor=stage.get("bdf_segregated_tolerance_factor"),
        bdf_segregated_jacobian_update=stage.get("bdf_segregated_jacobian_update"),
        restarts=len(job["checkpoints"]) - 1,
        compared_frames=count,
        violating_frames=violations,
        max_abs_error=abs(worst["signed_error"]),
        max_first_new_error=abs(first_new["signed_error"]),
        max_seam_gap=abs(worst_seam["signed_error"]),
        worst=worst,
        first_new=first_new,
        initial_peak=initial_peak,
        restarted_peak=restarted_peak,
        worst_seam=worst_seam,
        within_tolerance=violations == 0,
        **({"fixed_step_sampling": coverage} if coverage else {}),
    )


def assess(
    snapshots,
    metric_name: str,
    limits: dict,
    load_reference,
    *,
    profile: ComsolVersionProfile = PROFILE_64,
) -> dict:
    """Different grids in space or backends are allowed across, but never within, pairs."""
    runs = []
    definition = points = None
    for d, job, metric in snapshots:
        plan = job["plan"]
        cps = job["checkpoints"]
        check = job["quality_checks"][metric]
        if (
            job["state"] != "succeeded"
            or len(plan) < 2
            or len(cps) != len(plan)
            or not job.get("output_sha256")
            or job["output_sha256"] != cps[-1]["sha256"]
            or job.get("reference_mode", "segmentation") != "segmentation"
            or not job.get("reference_job_id")
            or "max_abs_error" not in check
            or any(s.get("transient_mode") != "restart" or "times" not in s for s in plan)
        ):
            raise ModelValidationError(
                "Use successful transient restarts with a pinned reference for the metric"
            )
        grid = checkpoint_series.time_grid(job)
        if definition is None:
            definition = reference_run.metric_key(check)
            points = grid.points
        if definition != reference_run.metric_key(check) or points != grid.points:
            raise ModelValidationError(
                "Metric definitions or requested output times differ across restart jobs"
            )
        ref = load_reference(job, window=(metric_name, 0, len(points)), verify_solver=True)
        runs.append(_read_run(d, job, metric, grid, ref, limits, profile=profile))
    return dict(
        metric_name=metric_name,
        unit=check.get("unit"),
        unique_times=len(points),
        limits=limits,
        runs=runs,
        within_tolerance=all(r["within_tolerance"] for r in runs),
        failed_job_ids=[r["job_id"] for r in runs if not r["within_tolerance"]],
    )
