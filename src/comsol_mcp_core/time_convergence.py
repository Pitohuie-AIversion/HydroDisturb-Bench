"""Shared trace verification for repeat, time-refinement and mesh-refinement comparisons."""

from __future__ import annotations

import math
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from . import (
    adaptive_restart,
    bdf_steps,
    bdf_tolerance,
    checkpoint_series,
    fixed_bdf,
    reference_run,
    solver_backend,
)
from .compatibility import PROFILE_64, ComsolVersionProfile
from .errors import ModelValidationError

Comparison = Literal["time", "mesh", "repeat"]


@dataclass
class Level:
    directory: Path
    job: dict
    metric: int
    grid: checkpoint_series.TimeGrid
    control: str
    step: float
    profile: ComsolVersionProfile = PROFILE_64

    @property
    def fixed_order(self) -> int | None:
        """The configured order, including BDF2 jobs predating explicit order selection."""
        return fixed_bdf.order(self.job["plan"][0]) if self.control == "fixed" else None

    def step_summary(self) -> dict:
        """Only report an adaptive step total backed by contiguous, accepted logs."""
        if self.control == "fixed":
            return dict(
                bdf_fixed_order=self.fixed_order,
                logged_steps=sum(cp["logged_steps"] for cp in self.job["checkpoints"]),
            )
        total = 0
        for number, cp in enumerate(self.job["checkpoints"], start=1):
            path = checkpoint_series.accepted_log(self.directory, cp, number, self.job["attempt"])
            issue = {"checkpoint_index": number}
            with path.open(encoding="utf-8", errors="replace") as stream:
                count = bdf_steps.logged_steps(stream, issue=issue, profile=self.profile)
            if count is None:
                return dict(logged_steps=None, step_log_issue=issue)
            if "logged_steps" in cp and cp["logged_steps"] != count:
                raise ModelValidationError("Adaptive step count differs from the accepted log")
            total += count
        return dict(logged_steps=total)

    def summary(self) -> dict:
        return dict(
            job_id=self.job["job_id"],
            output_sha256=self.job["output_sha256"],
            **({"gpu_options": self.job["gpu_options"]} if "gpu_options" in self.job else {}),
            step_s=self.step,
            initial_step_s=self.job["plan"][0]["initial_step_s"],
            **self.step_summary(),
            **reference_run.history_summary(self.job),
            bdf_steps_per_interval=self.job["plan"][0].get("bdf_steps_per_interval"),
        )

    def values(self, number: int) -> tuple[list[float], int, int, int | None]:
        size = self.job["checkpoints"][number - 1]["saved_frames"]
        kwargs: dict = {"grid": self.grid, "verify_solver": True}
        if self.profile is not PROFILE_64:
            kwargs["profile"] = self.profile
        _, values, base, first_new, startup = checkpoint_series.verified_values(
            self.directory,
            self.job,
            number,
            self.metric,
            0,
            size,
            **kwargs,
        )
        return values, base, first_new or 2, startup


def level(
    directory: Path,
    job: dict,
    metric: int,
    *,
    profile: ComsolVersionProfile = PROFILE_64,
) -> Level:
    plan, cps = job["plan"], job["checkpoints"]
    if (
        job["state"] != "succeeded"
        or not cps
        or len(cps) != len(plan)
        or not job.get("source_sha256")
        or not job.get("output_sha256")
        or job["output_sha256"] != cps[-1].get("sha256")
        or any("times" not in stage or not stage.get("solver") for stage in plan)
    ):
        raise ModelValidationError("Use completed transient solver jobs without preliminary studies")
    grid = checkpoint_series.time_grid(job)
    first = plan[0]
    fixed = "bdf_fixed_step_s" in first
    order = fixed_bdf.order(first) if fixed else None
    key = "bdf_fixed_step_s" if fixed else "max_step_s"
    step = first.get(key)
    if type(step) not in (int, float) or not 0 < step < math.inf:
        raise ModelValidationError("Expected manual BDF steps or a bounded adaptive BDF plan")
    if not fixed:
        n = first.get("bdf_steps_per_interval")
        gap = min(b - a for a, b in zip(grid.points, grid.points[1:]))
        if type(n) is not int or n <= 0 or step != gap / n:
            raise ModelValidationError("Adaptive step limit differs from the requested control")
    for stage, cp in zip(plan, cps, strict=True):
        if stage.get("seed") and "quality_binding_version" not in cp and "restart_trials" not in cp:
            raise ModelValidationError("Legacy checkpoint lacks a bound restart policy")
        if (
            stage.get(key) != step
            or stage["solver"] != first["solver"]
            or stage.get("initial_step_s") != first.get("initial_step_s")
            or stage.get("bdf_steps_per_interval") != first.get("bdf_steps_per_interval")
            or any(stage.get(k) != first.get(k) or cp.get(k) != first.get(k) for k in bdf_tolerance.KEYS)
            or (fixed and fixed_bdf.order(stage) != order)
            or (fixed and ("max_step_s" in stage or "bdf_steps_per_interval" in stage))
            or (not fixed and "bdf_fixed_step_s" in stage)
            or (not fixed and (cp.get("max_step_s") != step or cp.get("initial_step_s") != stage["initial_step_s"]))
            or not 0 < stage["initial_step_s"] <= step
        ):
            raise ModelValidationError("Missing or inconsistent step controls within a job")
        solver_backend.comparison_route(cp, profile=profile, job=job)
        if "bdf_restart_consistent" in cp and (
            cp["bdf_restart_consistent"] != "off"
            or not stage["seed"]
            or not stage.get("skip_repeated_bdf_init", True)
        ):
            raise ModelValidationError("Inconsistent BDF restart initialization")
        if not stage.get("restart_choices") and any(
            stage.get(k) != cp.get(k) for k in adaptive_restart.RESTART_FIELDS
        ):
            raise ModelValidationError("Restart refinement differs from the accepted stage")
    return Level(directory, job, metric, grid, "fixed" if fixed else "adaptive_max", step, profile=profile)


def _stage_key(stage: dict, cp: dict, mode: Comparison) -> tuple:
    policy = tuple(
        cp.get(k)
        for k in adaptive_restart.RESTART_FIELDS
        if mode != "time" or k not in ("restart_max_step_s", "restart_until_s")
    )
    return (
        stage["solver"],
        stage["transient_mode"],
        stage.get("skip_repeated_bdf_init"),
        cp["saved_frames"],
        cp.get("solver_backend_routes"),
        None if mode == "mesh" else cp.get("solver_dofs"),
        cp.get("bdf_restart_consistent"),
        policy,
        stage.get("restart_history_field"),
        cp.get("restart_history_feature"),
        None if mode == "time" else stage.get("bdf_steps_per_interval"),
    )


def match(left: Level, right: Level, *, mode: Comparison) -> None:
    a, b = left.job, right.job
    if a.get("solver_cores") != b.get("solver_cores"):
        raise ModelValidationError("solver_cores differs between runs")
    if mode != "repeat" and a.get("gpu_options") != b.get("gpu_options"):
        raise ModelValidationError("GPU options differ between convergence runs")
    if a["plan"][0].get("bdf_relative_tolerance") != b["plan"][0].get("bdf_relative_tolerance"):
        raise ModelValidationError("BDF relative tolerance differs between runs")
    if a["plan"][0].get(bdf_tolerance.FACTOR) != b["plan"][0].get(bdf_tolerance.FACTOR):
        raise ModelValidationError("BDF segregated tolerance factor differs between runs")
    if a["plan"][0].get(bdf_tolerance.JACOBIAN) != b["plan"][0].get(bdf_tolerance.JACOBIAN):
        raise ModelValidationError("BDF segregated Jacobian update differs between runs")
    if mode == "time" and (left.control != right.control or right.step >= left.step):
        raise ModelValidationError("Provide one BDF control type in strictly decreasing step order")
    if mode != "time" and (left.control != right.control or left.step != right.step):
        raise ModelValidationError("Solver runs must use identical BDF step controls")
    if left.fixed_order != right.fixed_order:
        raise ModelValidationError("Configured fixed BDF order differs between runs")
    if a.get("restart_history_field") != b.get("restart_history_field"):
        raise ModelValidationError("Configured restart_history_field differs between runs")
    if (
        (mode != "mesh" and a["source_sha256"] != b["source_sha256"])
        or (mode != "repeat" and a.get("solver_backend", "cpu") != b.get("solver_backend", "cpu"))
        or left.grid != right.grid
        or reference_run.metric_key(a["quality_checks"][left.metric])
        != reference_run.metric_key(b["quality_checks"][right.metric])
        or (
            (mode != "time" or right.control == "adaptive_max")
            and a["plan"][0]["initial_step_s"] != b["plan"][0]["initial_step_s"]
        )
    ):
        raise ModelValidationError("Model, backend, time grid, metric or adaptive initial step differs")
    for i in range(len(a["plan"])):
        if _stage_key(a["plan"][i], a["checkpoints"][i], mode) != _stage_key(
            b["plan"][i], b["checkpoints"][i], mode
        ):
            raise ModelValidationError(
                f"Solver, saved frames or restart settings differ at stage {i + 1}"
            )


def _accumulate(
    pair: dict,
    coarse: list[float],
    fine: list[float],
    points: list[float],
    number: int,
    base: int,
    first_new: int,
) -> None:
    for frame, (left, right) in enumerate(zip(coarse, fine, strict=True), start=1):
        delta = right - left
        if not math.isfinite(delta):
            raise ModelValidationError("Nonfinite refinement difference")
        pair["finer_abs_peak"] = max(pair["finer_abs_peak"], abs(right))
        pair["final_signed_change"] = delta
        worst = abs(delta) > pair["max_abs_change"]
        new = frame == first_new and abs(delta) > pair["max_first_new_change"]
        if worst or new or (number == 1 and frame == 2):
            row = dict(
                checkpoint_index=number,
                frame=frame,
                global_frame=base + frame,
                time_s=points[base + frame - 1],
                coarse_value=left,
                fine_value=right,
                signed_change=delta,
            )
            if worst:
                pair.update(max_abs_change=abs(delta), worst=row)
            if new:
                pair.update(max_first_new_change=abs(delta), first_new=row)
            if number == 1 and frame == 2:
                pair["first_after_start"] = row


def assess(
    levels: list[Level],
    limit: float,
    first_limit: float | None,
    *,
    axis: Literal["time", "mesh"] = "time",
) -> dict:
    """Read each log once per kind of evidence, retaining at most two metric vectors."""
    first = levels[0]
    job = first.job
    check = job["quality_checks"][first.metric]
    pairs = []
    for coarse, fine in zip(levels, levels[1:]):
        match(coarse, fine, mode=axis)
        pairs.append(
            dict(
                coarse_job_id=coarse.job["job_id"],
                fine_job_id=fine.job["job_id"],
                max_abs_change=-1.0,
                max_first_new_change=-1.0,
                finer_abs_peak=0.0,
            )
        )
    for number in range(1, len(job["checkpoints"]) + 1):
        prior = None
        prior_startup = None
        for i, current in enumerate(levels):
            values, base, first_new, startup = current.values(number)
            if prior is not None:
                if axis == "mesh" and startup != prior_startup:
                    raise ModelValidationError(f"Fixed BDF startup order differs at stage {number}")
                _accumulate(pairs[i - 1], prior, values, first.grid.points, number, base, first_new)
                if axis == "mesh" and number == len(job["checkpoints"]):
                    pairs[i - 1].update(coarse_final_value=prior[-1], fine_final_value=values[-1])
            prior = values
            prior_startup = startup
    for pair in pairs:
        peak = pair["finer_abs_peak"]
        ratio = pair["max_abs_change"] / peak if peak else None
        pair["change_fraction_of_peak"] = ratio if ratio is not None and math.isfinite(ratio) else None
        pair["within_tolerance"] = (
            pair["max_abs_change"] <= limit
            and (first_limit is None or pair["max_first_new_change"] <= first_limit)
        )
    return dict(
        metric_name=check["name"],
        unit=check.get("unit"),
        source_sha256=job["source_sha256"],
        solver_backend=job.get("solver_backend", "cpu"),
        solver_tag=job["plan"][0]["solver"],
        transient_mode=job["plan"][0]["transient_mode"],
        step_control=first.control,
        **({"bdf_fixed_order": first.fixed_order} if first.control == "fixed" else {}),
        **({"restart_history_field": job["restart_history_field"]} if "restart_history_field" in job else {}),
        **{k: job["plan"][0][k] for k in (*bdf_tolerance.KEYS, "solver_cores") if k in job["plan"][0]},
        checkpoints_per_job=len(job["checkpoints"]),
        unique_times=len(first.grid.points),
        compared_frames_per_pair=sum(cp["saved_frames"] for cp in job["checkpoints"]),
        max_abs_change=limit,
        max_first_new_change=first_limit,
        levels=[item.summary() for item in levels],
        comparisons=pairs,
        required_final_pairs=2,
        within_tolerance=all(p["within_tolerance"] for p in pairs[-2:]),
        last_change_decreased=pairs[-1]["max_abs_change"] < pairs[-2]["max_abs_change"],
    )
