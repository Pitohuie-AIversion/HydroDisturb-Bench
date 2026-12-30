"""Shared transient grid and read-only lookup of accepted checkpoint measurements."""

from __future__ import annotations

import math
import re
import sys
from dataclasses import dataclass
from pathlib import Path

from . import backend_reference, bdf_tolerance, reference_run, solver_backend
from .compatibility import PROFILE_64, ComsolVersionProfile
from .errors import ModelValidationError
from .restart_plan import fixed_sampling


def stage_grid(plan: list[dict], index: int) -> dict:
    """Include adjacent time gaps for validating the first and last output frames."""
    stage = dict(plan[index])
    if "times" in stage and stage.get("transient_mode") != "replay":
        if index and "times" in plan[index - 1]:
            prior = plan[index - 1]["times"]
            stage["left_gap"] = prior[-1] - prior[-2]
        if index + 1 < len(plan):
            following = plan[index + 1]["times"]
            stage["right_gap"] = following[1] - following[0]
    return stage


def time_tolerance(stage: dict, index: int) -> float:
    """Cap roundoff by both adjacent intervals, including across a restart seam."""
    points = stage.get("timeline", stage["times"])
    t = points[index]
    before = t - points[index - 1] if index else stage.get("left_gap", math.inf)
    after = points[index + 1] - t if index + 1 < len(points) else stage.get("right_gap", math.inf)
    if stage.get("transient_mode") == "replay":
        rounding = 32 * math.ulp(t)
    else:
        rounding = 1e-13 + 32 * sys.float_info.epsilon * abs(t)
    return min(rounding, 0.25 * min(before, after))


def checkpoint_times(
    stage: dict,
    log: str,
    *,
    profile: ComsolVersionProfile = PROFILE_64,
) -> dict:
    """Persist measured endpoints only. A missing or ambiguous readback fails closed."""
    marker = re.escape(profile.checkpoint_times_marker)
    matches = re.findall(rf"^{marker}([^\r\n]*)\r?$", log, re.M)
    try:
        (line,) = matches
        count_s, start_s, end_s = line.split()
        count, start, end = int(count_s), float(start_s), float(end_s)
    except ValueError as exc:
        raise ModelValidationError("Missing or invalid checkpoint time readback") from exc
    points = stage.get("timeline", stage["times"])
    target = stage["times"][-1]
    if (
        not 2 <= count <= len(points)
        or points[count - 1] < target
        or not math.isfinite(start)
        or not math.isfinite(end)
        or start >= end
        or abs(start - points[0]) > time_tolerance(stage, 0)
        or abs(end - points[count - 1]) > time_tolerance(stage, count - 1)
    ):
        raise ModelValidationError("Checkpoint time readback does not match the requested grid")
    return dict(
        transient_mode=stage.get("transient_mode", "restart"),
        start_time_s=start,
        time_s=end,
        target_time_s=target,
        saved_frames=count,
    )


@dataclass(frozen=True)
class TimeGrid:
    points: list[float]
    starts: dict[int, int]


def time_grid(job: dict) -> TimeGrid:
    """Validate the shared timeline once, including when comparing many checkpoints."""
    plan = job["plan"]
    first = next((i for i, part in enumerate(plan) if "times" in part), None)
    if first is None:
        raise ModelValidationError("No transient stages")
    mode = plan[first]["transient_mode"]
    points = [plan[first]["times"][0]]
    starts = {}
    for i in range(first, len(plan)):
        segment = plan[i]
        times = segment["times"]
        if (
            segment["transient_mode"] != mode
            or segment["seed"] is not (i > first and mode == "restart")
            or len(times) < 2
            or not all(type(t) in (float, int) and math.isfinite(t) for t in times)
            or any(a >= b for a, b in zip(times, times[1:]))
            or (i > first and times[0] != plan[i - 1]["times"][-1])
        ):
            raise ModelValidationError("Inconsistent segmented output grid")
        if (
            mode == "restart"
            and i < len(job["checkpoints"])
            and job["checkpoints"][i]["saved_frames"] != len(times)
        ):
            raise ModelValidationError("Saved frame count differs from the segment")
        starts[i] = len(points) - 1
        points.extend(times[1:])
    return TimeGrid(points, starts)


def verified_grid(job: dict, index: int, cp: dict, grid: TimeGrid) -> tuple[dict, int, int | None]:
    """Return worker settings, global frame offset and first new local frame."""
    stage = stage_grid(job["plan"], index)
    mode = stage["transient_mode"]
    frames = cp["saved_frames"]
    if (
        mode not in ("restart", "replay")
        or mode != cp["transient_mode"]
        or type(frames) is not int
        or frames < 2
        or type(cp["target_time_s"]) not in (int, float)
        or cp["target_time_s"] != stage["times"][-1]
    ):
        raise ModelValidationError("Inconsistent checkpoint time metadata")
    start = grid.starts[index]
    points = stage["times"]
    base = start
    if mode == "replay":
        required = start + len(points)
        points = grid.points
        if "bdf_fixed_step_s" in stage:
            points = points[:required]
        stage["timeline"] = points
        base = 0
        if not required <= frames <= len(points):
            raise ModelValidationError("Replay does not cover the requested prefix")
    elif frames != len(points):
        raise ModelValidationError("Saved frame count differs from the segment")
    for key, pos in (("start_time_s", 0), ("time_s", frames - 1)):
        t = cp[key]
        if (
            type(t) not in (float, int)
            or not math.isfinite(t)
            or abs(t - points[pos]) > time_tolerance(stage, pos)
        ):
            raise ModelValidationError("Saved endpoint differs from the requested grid")
    return stage, base, start - base + 2 if start else None


def accepted_trial(cp: dict) -> int | None:
    trials = cp.get("restart_trials")
    if "restart_trials" not in cp and "accepted_trial" not in cp:
        return None
    if not isinstance(trials, list) or not trials:
        raise ModelValidationError("Missing restart trial receipts")
    index = cp.get("accepted_trial", len(trials))
    if type(index) is not int or not 1 <= index <= len(trials):
        raise ModelValidationError("Invalid accepted trial index")
    return index


def accepted_log(directory: Path, cp: dict, number: int, attempts: int) -> Path:
    """Only a worker-generated name in this job can identify the accepted trial."""
    attempt = cp["attempt"]
    if (
        type(attempts) is not int
        or type(attempt) is not int
        or not 1 <= attempt <= attempts
        or type(cp["index"]) is not int
        or cp["index"] != number
    ):
        raise ModelValidationError("Invalid checkpoint attempt or index")
    stem = f"attempt-{attempt}-stage-{number}"
    trial = accepted_trial(cp)
    if trial is not None:
        stem += f"-trial-{trial}"
    path = directory / (stem + ".log")
    if (
        Path(cp["path"]) != path.with_suffix(".mph")
        or path.is_symlink()
        or not path.is_file()
        or path.resolve().parent != directory.resolve()
    ):
        raise ModelValidationError("Accepted checkpoint log missing or redirected")
    return path


def verified_values(
    directory: Path,
    job: dict,
    number: int,
    metric: int,
    offset: int,
    limit: int,
    *,
    grid: TimeGrid | None = None,
    verify_solver: bool = False,
    profile: ComsolVersionProfile = PROFILE_64,
) -> tuple[dict, list[float], int, int | None, int | None]:
    """Verify the snapshot's accepted data, without opening a model or inspecting trial failures."""
    cp = job["checkpoints"][number - 1]
    digest = cp["quality"].get("series_sha256")
    pin = "acceptance_sha256" if job.get("reference_job_id") else "quality_sha256"
    if not digest or not cp.get(pin):
        raise ModelValidationError(
            "Checkpoint has no verified series digest. Run a new job with quality_checks"
        )
    stage, base, first_new = verified_grid(job, number - 1, cp, grid or time_grid(job))
    path = accepted_log(directory, cp, number, job["attempt"])
    if job.get("reference_mode") == "backend":
        backend_reference.verify_log(cp, path, profile=profile)
    elif (
        verify_solver
        or "startup_sampling_sha256" in stage
        or "restart_probe_fields" in stage
        or "solver_cores" in stage
        or "gpu_options" in stage
        or "restart_variables_timestep_s" in cp
        or any(k in stage for k in bdf_tolerance.KEYS)
    ):
        solver_backend.verify_saved_log(cp, path, profile=profile, job=job)
    checks = job["quality_checks"]
    startup = reference_run.verify_fixed_log(stage, cp, path, profile=profile)
    with path.open("rb") as stream:
        values = reference_run.verified_window(
            stream,
            stage,
            checks,
            cp["saved_frames"],
            digest,
            metric,
            offset,
            limit,
            profile=profile,
        )
    return stage, values, base, first_new, startup


def read_window(
    directory: Path,
    job: dict,
    number: int,
    metric: int,
    offset: int,
    limit: int,
    *,
    profile: ComsolVersionProfile = PROFILE_64,
) -> tuple[dict, list[dict], int]:
    if profile is PROFILE_64:
        stage, values, base, first_new, startup = verified_values(
            directory, job, number, metric, offset, limit
        )
    else:
        stage, values, base, first_new, startup = verified_values(
            directory, job, number, metric, offset, limit, profile=profile
        )
    cp = job["checkpoints"][number - 1]
    checks = job["quality_checks"]
    points = stage.get("timeline", stage["times"])
    rows = [
        dict(frame=i + 1, global_frame=base + i + 1, time_s=points[i], value=value)
        for i, value in enumerate(values, start=offset)
    ]
    metadata = dict(
        job_id=job["job_id"],
        checkpoint_index=number,
        attempt=cp["attempt"],
        accepted_trial=accepted_trial(cp),
        metric_name=checks[metric]["name"],
        unit=checks[metric].get("unit"),
        solver_backend=cp.get("solver_backend", "cpu"),
        transient_mode=stage["transient_mode"],
        first_new_frame=first_new,
        shared_first_frame=stage["seed"],
        target_time_s=cp["target_time_s"],
        time_basis="requested_grid",
        checkpoint_sha256=cp["sha256"],
        series_sha256=cp["quality"]["series_sha256"],
    )
    for key in bdf_tolerance.KEYS:
        if key in stage:
            metadata[key] = cp[key]
    if "solver_cores" in stage:
        metadata.update(
            solver_cores=cp["solver_cores"],
            solver_cores_evidence=cp["solver_cores_evidence"],
        )
    if "gpu_options" in stage:
        metadata["gpu_options"] = cp["gpu_options"]
    if "restart_variables_timestep_s" in cp:
        metadata["restart_variables_timestep_s"] = cp["restart_variables_timestep_s"]
    if "restart_field_diagnostics" in cp:
        metadata["restart_field_diagnostics"] = cp["restart_field_diagnostics"]
    if "restart_field_limits" in cp:
        metadata["restart_field_limits"] = cp["restart_field_limits"]
    for key in ("restart_history_field", "restart_history_feature", "restart_history_sha256"):
        if key in cp:
            metadata[key] = cp[key]
    if startup is not None:
        for key in ("bdf_fixed_step_s", "fixed_step_verified", "logged_steps"):
            metadata[key] = cp[key]
        metadata.update(bdf1_startup_steps=startup, bdf2_steps=cp["logged_steps"] - startup)
        if "bdf_fixed_order" in stage:
            metadata.update(bdf_fixed_order=stage["bdf_fixed_order"], bdf2_steps=cp["bdf2_steps"])
            if stage["bdf_fixed_order"] == 1:
                metadata["bdf1_steps"] = cp["bdf1_steps"]
        metadata.update(fixed_sampling(stage, startup))
    return metadata, rows, base
