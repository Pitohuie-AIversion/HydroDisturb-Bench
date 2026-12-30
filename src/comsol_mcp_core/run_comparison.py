"""Read-only comparison of repeated solves, keeping both copies of each seam."""

from __future__ import annotations

import math
from collections.abc import Iterator
from dataclasses import dataclass

from . import backend_reference, bdf_tolerance, time_convergence
from .compatibility import PROFILE_64, ComsolVersionProfile
from .errors import ModelValidationError
from .time_convergence import Level


def _summary(level: Level) -> dict:
    job = level.job
    return dict(
        **level.summary(),
        solver_backend=job.get("solver_backend", "cpu"),
        reference_job_id=job.get("reference_job_id"),
        mcp_version=job.get("mcp_version"),
    )


def _settings(first: Level, limit: float, first_limit: float | None) -> dict:
    job = first.job
    check = job["quality_checks"][first.metric]
    plan = job["plan"][0]
    return dict(
        metric_name=check["name"],
        unit=check.get("unit"),
        source_sha256=job["source_sha256"],
        solver_tag=plan["solver"],
        transient_mode=plan["transient_mode"],
        step_control=first.control,
        fixed_order_matched=True if first.control == "fixed" else None,
        **({"bdf_fixed_order": first.fixed_order} if first.control == "fixed" else {}),
        solver_dofs_verified=all(cp.get("solver_dofs") is not None for cp in job["checkpoints"]),
        bdf_relative_tolerance=plan.get("bdf_relative_tolerance"),
        **{
            k: plan[k]
            for k in (bdf_tolerance.FACTOR, bdf_tolerance.JACOBIAN, "solver_cores")
            if k in plan
        },
        checkpoints_per_job=len(job["plan"]),
        unique_times=len(first.grid.points),
        limits=dict(max_abs_error=limit, max_first_new_error=first_limit),
    )


@dataclass(frozen=True, slots=True)
class _Frame:
    checkpoint_index: int
    frame: int
    global_frame: int
    time_s: float
    first_new: bool

    def location(self) -> dict:
        return dict(
            checkpoint_index=self.checkpoint_index,
            frame=self.frame,
            global_frame=self.global_frame,
            time_s=self.time_s,
        )


def _frames(levels: list[Level]) -> Iterator[tuple[_Frame, tuple[float, ...]]]:
    """Verify each run once per checkpoint. Never expand the full set of pairs."""
    first = levels[0]
    for level in levels[1:]:
        time_convergence.match(first, level, mode="repeat")
    cpu = next((level for level in levels if level.job.get("solver_backend", "cpu") == "cpu"), None)
    for number in range(1, len(first.job["checkpoints"]) + 1):
        columns = []
        offsets = None
        for level in levels:
            if cpu is not None and level.job.get("solver_backend", "cpu") == "cudss":
                backend_reference.check_result(
                    cpu.job["checkpoints"][number - 1],
                    level.job["checkpoints"][number - 1],
                )
            values, base, new, startup = level.values(number)
            if offsets is not None and (base, new, startup) != offsets:
                raise ModelValidationError(
                    f"Frame offsets or fixed BDF startup order differ at stage {number}"
                )
            offsets = base, new, startup
            columns.append(values)
        for frame, row in enumerate(zip(*columns, strict=True), 1):
            index = base + frame
            yield _Frame(number, frame, index, first.grid.points[index - 1], frame == new), row


@dataclass
class _Differences:
    limit: float
    first_limit: float | None
    different: int = 0
    violations: int = 0
    worst: dict | None = None
    first_new: dict | None = None
    first_difference: dict | None = None
    first_violation: dict | None = None

    def add(
        self,
        frame: _Frame,
        x: float,
        y: float,
        left_id: str | None = None,
        right_id: str | None = None,
    ) -> None:
        delta = y - x
        if not math.isfinite(delta):
            raise ModelValidationError("Nonfinite solver comparison difference")
        size = abs(delta)
        failed = size > self.limit or (
            frame.first_new and self.first_limit is not None and size > self.first_limit
        )
        self.different += delta != 0
        self.violations += failed
        worst = self.worst is None or size > abs(self.worst["signed_error"])
        new = frame.first_new and (
            self.first_new is None or size > abs(self.first_new["signed_error"])
        )
        if (
            worst
            or new
            or (self.first_difference is None and delta)
            or (self.first_violation is None and failed)
        ):
            row = dict(**frame.location(), left_value=x, right_value=y, signed_error=delta)
            if left_id is not None:
                row.update(left_job_id=left_id, right_job_id=right_id)
            if worst:
                self.worst = row
            if new:
                self.first_new = row
            if self.first_difference is None and delta:
                self.first_difference = row
            if self.first_violation is None and failed:
                self.first_violation = row

    def report(self) -> dict:
        if self.worst is None or self.first_new is None:
            raise ModelValidationError("Missing comparable output frames")
        return dict(
            different_frames=self.different,
            violating_frames=self.violations,
            max_abs_error=abs(self.worst["signed_error"]),
            max_first_new_error=abs(self.first_new["signed_error"]),
            first_difference=self.first_difference,
            first_violation=self.first_violation,
            worst=self.worst,
            first_new=self.first_new,
            within_tolerance=self.violations == 0,
        )


def compare(
    left: Level,
    right: Level,
    limit: float,
    first_limit: float | None,
    *,
    profile: ComsolVersionProfile = PROFILE_64,
) -> dict:
    del profile
    stats = _Differences(limit, first_limit)
    count = 0
    for frame, (x, y) in _frames([left, right]):
        stats.add(frame, x, y)
        count += 1
    return dict(
        **_settings(left, limit, first_limit),
        **stats.report(),
        compared_frames=count,
        left=_summary(left),
        right=_summary(right),
        cross_backend=left.job.get("solver_backend", "cpu") != right.job.get("solver_backend", "cpu"),
    )


def repeatability(
    levels: list[Level],
    limit: float,
    first_limit: float | None,
    *,
    profile: ComsolVersionProfile = PROFILE_64,
) -> dict:
    """Bound every pair by per-frame extrema. An observed range is not a confidence interval."""
    del profile
    ids = [level.job["job_id"] for level in levels]
    groups: dict[str, list[int]] = {}
    for i, level in enumerate(levels):
        group = groups.setdefault(level.job.get("solver_backend", "cpu"), [])
        if group and levels[group[0]].job.get("gpu_options") != level.job.get("gpu_options"):
            raise ModelValidationError("Repeatability requires matching GPU options within each backend")
        group.append(i)
    stats = {key: _Differences(limit, first_limit) for key in groups}
    cross = _Differences(limit, first_limit) if len(groups) == 2 else None
    count = disjoint = 0
    max_gap = 0.0
    largest_gap = None
    for frame, values in _frames(levels):
        count += 1
        ranges = {}
        for backend, indices in groups.items():
            lo = min(indices, key=values.__getitem__)
            hi = max(indices, key=values.__getitem__)
            if hi == lo:
                hi = indices[1]
            stats[backend].add(frame, values[lo], values[hi], ids[lo], ids[hi])
            ranges[backend] = lo, hi
        if cross is None:
            continue
        cmin, cmax = ranges["cpu"]
        gmin, gmax = ranges["cudss"]
        lower = values[gmin] - values[cmax]
        upper = values[gmax] - values[cmin]
        i, j = (cmax, gmin) if abs(lower) > abs(upper) else (cmin, gmax)
        cross.add(frame, values[i], values[j], ids[i], ids[j])
        if lower > 0 or upper < 0:
            disjoint += 1
            gap, i, j = (lower, cmax, gmin) if lower > 0 else (upper, cmin, gmax)
            if abs(gap) > max_gap:
                max_gap = abs(gap)
                largest_gap = dict(
                    **frame.location(),
                    signed_gap=gap,
                    cpu_job_id=ids[i],
                    cudss_job_id=ids[j],
                    cpu_range=[values[cmin], values[cmax]],
                    cudss_range=[values[gmin], values[gmax]],
                )
    reports = {
        key: dict(**stats[key].report(), runs=[_summary(levels[i]) for i in indices])
        for key, indices in groups.items()
    }
    across = (
        None
        if cross is None
        else dict(
            **cross.report(),
            disjoint_frames=disjoint,
            max_gap=max_gap,
            largest_gap=largest_gap,
        )
    )
    return dict(
        **_settings(levels[0], limit, first_limit),
        compared_frames=count,
        groups=reports,
        cross_backend=across,
        within_tolerance=all(v["within_tolerance"] for v in reports.values())
        and (across is None or across["within_tolerance"]),
        scope="Observed ranges over the supplied accepted jobs only. A gap does not establish a backend effect.",
    )
