"""Shared orchestration for checkpoint series, trial series, timescale, and convergence tools."""

from __future__ import annotations

import math
import re
from collections.abc import Callable
from pathlib import Path
from typing import Any, Literal

from . import (
    adaptive_restart,
    backend_reference,
    bdf_tolerance,
    checkpoint_schedule,
    checkpoint_series,
    cudss_options,
    fixed_bdf,
    mesh_convergence,
    quality_reader,
    reference_run,
    response_chunks,
    restart_accuracy,
    restart_fields,
    restart_history,
    restart_timescale,
    restart_variables,
    run_comparison,
    solver_backend,
    startup_sampling,
    stationary,
    time_convergence,
    trial_resume,
)
from . import solver_cores as core_control
from .compatibility import PROFILE_64, ComsolVersionProfile
from .errors import ComsolError, ModelValidationError
from .file_transactions import compute_file_hash
from .jobs import Job, control, read
from .quality import checks_digest, consistent_summary, validate_checks
from .safety import (
    ERR_INVALID_PARAMETER,
    MAX_MCP_PAYLOAD_BYTES,
    format_error,
    measure_json_bytes,
)

_ADAPTIVE_LIMITS = ("bdf_steps_per_interval", "bdf_initial_step_s", "initial_step_s", "max_step_s")


def page_records_impl(
    records: Any,
    total: int,
    offset: int,
    *,
    verify_page: Callable[[int], None] | None = None,
    chunk_keep_fn: Callable[[dict[str, Any]], dict[str, Any]] | None = None,
    max_bytes: int = MAX_MCP_PAYLOAD_BYTES,
    **fields: Any,
) -> Job:
    """Pack whole records in source order, caching any single record exceeding max_bytes."""
    keep_fn = response_chunks.keep if chunk_keep_fn is None else chunk_keep_fn
    result: Job = dict(
        status="SUCCESS",
        total=total,
        offset=offset,
        returned=0,
        next_offset=None,
        **fields,
    )
    used = measure_json_bytes(dict(result, returned=total, next_offset=total))
    key = ""
    row: Any = None
    for key, row in records:
        used += measure_json_bytes(row) + 2
        if used > max_bytes and result["returned"]:
            break
        result[key].append(row)
        result["returned"] += 1
        if used > max_bytes:
            break
    end = offset + result["returned"]
    result["next_offset"] = end if end < total else None
    if verify_page is not None:
        verify_page(end)
    if measure_json_bytes(result) > max_bytes and key:
        full = keep_fn(result)
        if not full["available"]:
            raise ValueError("Single record exceeds response cache capacity")
        result[key] = [{k: row[k] for k in ("index", "job_id") if isinstance(row, dict) and k in row}]
        result.update(_full_response=full, _truncated=True, _truncated_fields=[key])
    return result


def verify_legacy_source_impl(
    job: Job,
    cache: dict[Path, str],
    *,
    compute_hash_fn: Callable[[Path], str] = compute_file_hash,
) -> None:
    """Legacy acceptance bound the solution but omitted the source digest."""
    if all("quality_binding_version" in cp for cp in job["checkpoints"]):
        return
    source = Path(job["source_model"])
    if source not in cache:
        if (
            not source.is_absolute()
            or source.suffix.lower() != ".mph"
            or source.is_symlink()
            or not source.is_file()
        ):
            raise ModelValidationError("Legacy comparisons require the original source MPH")
        cache[source] = compute_hash_fn(source)
    if cache[source] != job["source_sha256"]:
        raise ModelValidationError("Original source differs from the legacy job")


def verify_carried_logs_impl(
    d: Path,
    job: Job,
    *,
    through: int | None = None,
    profile: ComsolVersionProfile = PROFILE_64,
    quality_reader_mod: Any = quality_reader,
) -> None:
    """Check the reused evidence leading to a checkpoint, outside the job lock."""
    del profile, quality_reader_mod
    for number, cp in enumerate(job["checkpoints"], start=1):
        if through is not None and number > through:
            break
        if "restart_trial_resume" in cp:
            trial_resume.verify_logs(d, cp, job)


def verify_restart_logs_impl(
    d: Path,
    job: Job,
    *,
    profile: ComsolVersionProfile = PROFILE_64,
    quality_reader_mod: Any = quality_reader,
) -> None:
    """Verify the accepted attempt and trial before reusing a saved restart."""
    verify_carried_logs_impl(d, job, profile=profile, quality_reader_mod=quality_reader_mod)
    grid = None
    for number, cp in enumerate(job["checkpoints"], start=1):
        stage = job["plan"][number - 1]
        if job.get("reference_job_id") and job.get("reference_mode") != "backend" and "times" in stage:
            try:
                if grid is None:
                    grid = checkpoint_series.time_grid(job)
                kwargs: dict[str, Any] = {"grid": grid, "verify_solver": True}
                if profile is not PROFILE_64:
                    kwargs["profile"] = profile
                checkpoint_series.verified_values(d, job, number, 0, 0, 1, **kwargs)
            except (
                OSError,
                ValueError,
                TypeError,
                LookupError,
                AttributeError,
                ArithmeticError,
            ) as exc:
                raise ModelValidationError(
                    f"Cannot verify accepted series for stage {number}"
                ) from exc
            continue
        sampled = startup_sampling.PIN in stage or fixed_bdf.ORDER in stage
        if sampled:
            if grid is None:
                grid = checkpoint_series.time_grid(job)
            stage, _, _ = checkpoint_series.verified_grid(job, number - 1, cp, grid)
        fixed = sampled or (
            "bdf_fixed_step_s" in stage and stage.get("transient_mode") == "restart"
        )
        controls = sampled or any(
            k in cp
            for k in (
                *bdf_tolerance.KEYS,
                restart_variables.KEY,
                core_control.KEY,
                cudss_options.KEY,
                restart_fields.KEY,
            )
        )
        if not fixed and not controls:
            continue
        path = checkpoint_series.accepted_log(d, cp, number, job["attempt"])
        if controls:
            solver_backend.verify_saved_log(cp, path, profile=profile, job=job)
        if fixed:
            reference_run.verify_fixed_log(stage, cp, path, profile=profile)


def _verify_bdf_initial(j: Job) -> None:
    requested = j.get("bdf_initial_step_s")
    if "bdf_initial_step_s" not in j:
        if any("bdf_initial_step_s" in s for rows in (j["plan"], j["checkpoints"]) for s in rows):
            raise ModelValidationError("Missing job-level BDF initial step")
        return
    if type(requested) is not float or not 0 < requested < math.inf:
        raise ModelValidationError("Invalid job-level BDF initial step")
    origin = None
    for i, stage in enumerate(j["plan"]):
        if "times" not in stage:
            continue
        if origin is None:
            origin = stage["times"][0]
        start = origin if stage.get("transient_mode") == "replay" else stage["times"][0]
        cap = stage.get("max_step_s")
        count = stage.get("bdf_steps_per_interval")
        if (
            type(count) is not int
            or count < 1
            or any(
                type(stage.get(k)) is not float or stage[k] != requested
                for k in ("bdf_initial_step_s", "initial_step_s")
            )
            or type(cap) is not float
            or not requested <= cap < math.inf
            or not start < start + requested < math.inf
            or "bdf_fixed_step_s" in stage
        ):
            raise ModelValidationError("Inconsistent BDF initial step in solve plan")
        if i < len(j["checkpoints"]):
            cp = j["checkpoints"][i]
            if any(
                type(cp.get(k)) is not type(stage[k]) or cp[k] != stage[k]
                for k in _ADAPTIVE_LIMITS
            ):
                raise ModelValidationError("Checkpoint BDF step settings differ from the solve plan")
    if origin is None:
        raise ModelValidationError("BDF initial step without a time solver")


def verify_accepted_results_v2_impl(
    j: Job,
    *,
    profile: ComsolVersionProfile = PROFILE_64,
    reference_run_mod: Any = reference_run,
) -> None:
    """Do not retry or publish if registered acceptance evidence has been lost."""
    checkpoint_schedule.verify(j)
    startup_sampling.verify(j)
    if startup_sampling.KEY in j or fixed_bdf.ORDER in j:
        try:
            grid = checkpoint_series.time_grid(j)
            for i, cp in enumerate(j["checkpoints"]):
                if "times" in j["plan"][i]:
                    checkpoint_series.verified_grid(j, i, cp, grid)
        except (LookupError, TypeError, ValueError, ArithmeticError) as exc:
            raise ModelValidationError("Invalid sampled checkpoint grid") from exc
    if any(
        {"timeline", "left_gap", "right_gap", restart_variables.KEY}.intersection(s)
        for s in j["plan"]
    ):
        raise ModelValidationError("The saved plan contains worker-only time grid settings")
    backend = j.get("solver_backend", "cpu")
    if "solver_routes_version" in j and (
        type(j["solver_routes_version"]) is not int or j["solver_routes_version"] not in (1, 2)
    ):
        raise ModelValidationError("Unknown solver backend route version")
    if (
        backend not in ("cpu", "cudss")
        or j.get("solver_backend_requested", backend) not in ("auto", backend)
        or any(s.get("solver_backend", "cpu") != backend for s in j["plan"])
        or len(j["checkpoints"]) > len(j["plan"])
    ):
        raise ModelValidationError("Inconsistent solver backend or stage count in solve plan")
    checks = j.get("quality_checks")
    if any(not isinstance(cp, dict) for cp in j["checkpoints"]):
        raise ModelValidationError("Malformed checkpoint record")
    core_control.verify_plan(j)
    cudss_options.verify_plan(j)
    fixed_bdf.verify_plan(j)
    restart_fields.verify_plan(j)
    restart_history.verify_plan(j)
    backend_reference.check_binding(j)
    bdf_tolerance.verify_plan(j)
    _verify_bdf_initial(j)
    for stage in j["plan"]:
        try:
            adaptive_restart.validate_search(stage, checks or [])
        except (ValueError, AttributeError) as exc:
            raise ModelValidationError("Invalid saved BDF restart search plan") from exc
        if "bdf_fixed_step_s" in stage and "restart_choices" in stage:
            adaptive_restart.verify_fixed_choices(stage, checks or [], j.get("reference_job_id"))
        choices = stage.get("restart_choices", [])
        if "restart_choices" in stage and (not isinstance(choices, list) or not 1 <= len(choices) <= 6):
            raise ModelValidationError("Invalid saved restart trial count")
        for choice in choices:
            if (
                not isinstance(choice, dict)
                or not choice
                or not set(choice).issubset(adaptive_restart.RESTART_FIELDS)
            ):
                raise ModelValidationError("Invalid fields in saved restart candidate")
            if restart_variables.KEY in choice and (
                type(choice[restart_variables.KEY]) is not float
                or not 0 < choice[restart_variables.KEY] < math.inf
                or not stage.get("seed")
                or stage.get("transient_mode") != "restart"
                or not ("max_step_s" in stage or "bdf_fixed_step_s" in stage)
                or not j.get("reference_job_id")
            ):
                raise ModelValidationError("Invalid Variables timestep in saved restart candidate")
        if choices and "bdf_fixed_step_s" not in stage:
            adaptive_restart.verify_adaptive_choices(stage, checks or [], j.get("reference_job_id"))
    pin = j.get("quality_checks_sha256")
    if pin is not None and (not checks or pin != checks_digest(checks)):
        raise ModelValidationError("Quality checks changed after submission")
    if not checks and any("quality" in cp or "quality_sha256" in cp for cp in j["checkpoints"]):
        raise ModelValidationError("Missing quality checks for accepted checkpoint")
    if checks:
        try:
            checks = validate_checks(checks)
            stationary.validate(j["plan"], checks)
        except ValueError as exc:
            raise ModelValidationError("Invalid saved quality checks") from exc
    origin = next((s["times"][0] for s in j["plan"] if "times" in s), None)
    previous_solver = None
    seed_pattern = rf"{re.escape(profile.seed_prefix)}[0-9a-f]{{32}}"
    require_routes = (
        profile.version == "6.4" or "solver_routes_version" in j or backend == "cudss"
    )
    for number, (stage, cp) in enumerate(zip(j["plan"], j["checkpoints"], strict=False), start=1):
        if ("solver_routes_version" in j or "index" in cp) and (
            type(cp.get("index")) is not int or cp["index"] != number
        ):
            raise ModelValidationError(f"Invalid checkpoint index at stage {number}")
        if "seed_tag" in cp and (
            stage.get("seed") is not True
            or not isinstance(cp["seed_tag"], str)
            or not re.fullmatch(seed_pattern, cp["seed_tag"])
        ):
            raise ModelValidationError(f"Invalid checkpoint seed tag at stage {number}")
        if j.get("solver_routes_version") == 2:
            if stage.get("seed") and (not cp.get("seed_tag") or cp.get("seed_verified") is not True):
                raise ModelValidationError(f"Missing verified checkpoint seed at stage {number}")
            if not stage.get("seed") and "seed_verified" in cp:
                raise ModelValidationError(f"Unexpected checkpoint seed evidence at stage {number}")
        source = j["checkpoints"][number - 2].get("sha256") if number > 1 else None
        if not adaptive_restart.matches_trials(stage, cp, source, checks):
            raise ModelValidationError(f"BDF restart trials differ from the plan at stage {number}")
        solver_backend.verify_routes(cp, required="solver_routes_version" in j)
        solver_backend.check_assignment(j, stage, cp.get("solver_backend_routes"), previous_solver)
        previous_solver = cp if "solver" in stage else None
        if "solver_routes_version" in j and "iterations" in stage and (
            type(cp.get("iterations")) is not int or cp["iterations"] != stage["iterations"]
        ):
            raise ModelValidationError("Stationary batch iteration settings differ from the solve plan")
        count = cp.get("solver_backend_direct_nodes")
        if require_routes:
            if (
                cp.get("solver_backend", "cpu") != backend
                or ("solver_backend" in stage and "solver_backend" not in cp)
                or (cp.get("solver_backend_evidence") == "cudss_log_and_settings" and backend != "cudss")
                or (
                    ("solver_backend" in stage or count is not None)
                    and (type(count) is not int or count < int(backend == "cudss"))
                )
            ):
                raise ModelValidationError("Missing or inconsistent solver backend evidence")
        else:
            if (
                cp.get("solver_backend", "cpu") != backend
                or (cp.get("solver_backend_evidence") == "cudss_log_and_settings" and backend != "cudss")
                or (count is not None and (type(count) is not int or count < 0))
            ):
                raise ModelValidationError("Missing or inconsistent solver backend evidence")
        if "bdf_fixed_step_s" in stage or "bdf_fixed_step_s" in cp:
            if (
                cp.get("fixed_step_verified") is not True
                or cp.get("bdf_fixed_step_s") != stage.get("bdf_fixed_step_s")
                or cp.get("logged_steps") != fixed_bdf.stage_steps(stage, origin)
            ):
                raise ModelValidationError("Missing or inconsistent fixed BDF verification")
    bound = (
        j.get("reference_job_id")
        or j.get("reference")
        or any("acceptance_sha256" in cp for cp in j["checkpoints"])
        or any("max_abs_error" in c for c in checks or ())
    )
    if bound and (
        not checks
        or not j.get("reference_job_id")
        or not isinstance(j.get("reference"), dict)
        or j["reference"].get("job_id") != j["reference_job_id"]
    ):
        raise ModelValidationError("Missing continuous reference binding or acceptance checks")
    if not checks:
        return
    previous: dict[str, Any] = {}
    for index, cp in enumerate(j["checkpoints"]):
        if "solver" not in j["plan"][index] and index != len(j["plan"]) - 1:
            continue
        if j.get("reference_job_id") and (
            not j.get("reference")
            or cp.get("acceptance_sha256") != reference_run_mod.acceptance_digest(j, cp)
        ):
            raise ModelValidationError(f"Reference evidence changed for stage {index + 1}")
        stage = j["plan"][index]
        seeded_time = stage.get("seed") and "times" in stage
        if not j.get("reference_job_id") and (pin is not None or "quality_sha256" in cp):
            if cp.get("quality_sha256") != reference_run_mod.acceptance_digest(j, cp):
                raise ModelValidationError(f"Quality evidence changed for stage {index + 1}")
        report = cp.get("quality")
        items = report.get("checks") if isinstance(report, dict) else None
        if (
            not isinstance(items, list)
            or report.get("passed") is not True
            or len(items) != len(checks)
        ):
            raise ModelValidationError(f"Missing accepted quality report for stage {index + 1}")
        by_name = {c["name"]: c for c in checks}
        for item in items:
            name = item.get("name") if isinstance(item, dict) else None
            check = by_name.pop(name, None) if isinstance(name, str) else None
            if check and "max_abs_error" in check:
                ref = item.get("reference")
                if not isinstance(ref, dict) or ref.get("passed") is not True or ref.get("failures") != []:
                    raise ModelValidationError(f"Invalid reference evidence for stage {index + 1}")
            if (
                not check
                or item.get("passed") is not True
                or item.get("failures") != []
                or item.get("unit") != check.get("unit")
                or type(item.get("frames")) is not int
                or item["frames"] < 1
                or type(item.get("finite_frames")) is not int
                or item["finite_frames"] != item["frames"]
                or cp.get("saved_frames", item["frames"]) != item["frames"]
                or (seeded_time and name not in previous)
                or not consistent_summary(check, item, previous.get(name) if seeded_time else None)
                or not stationary.consistent(
                    check,
                    item,
                    previous.get(name) if "iterations" in stage and stage.get("seed") else None,
                    final=index == len(j["plan"]) - 1,
                )
            ):
                raise ModelValidationError(f"Invalid quality evidence for stage {index + 1}")
        previous = {item["name"]: item for item in items}


def load_reference_impl(
    j: Job,
    *,
    directory_fn: Callable[[str], Path],
    read_fn: Callable[[Path], Job] = read,
    verify_accepted_results_fn: Callable[[Job], None] | None = None,
    verify_legacy_source_fn: Callable[[Job, dict[Path, str]], None] | None = None,
    profile: ComsolVersionProfile = PROFILE_64,
    reference_run_mod: Any = reference_run,
    window: tuple[str, int, int] | None = None,
    verify_solver: bool = False,
) -> Job | None:
    """Recheck the approved continuous trace. A read-only page may request a row slice."""
    job_id = j.get("reference_job_id")
    checks = j.get("quality_checks", [])
    mode = j.get("reference_mode", "segmentation")
    reference_run_mod.check_request(j["plan"], checks, job_id, mode)
    if job_id is None:
        return None
    if job_id == j.get("job_id"):
        raise ModelValidationError("A job cannot be its own continuous reference")
    d = directory_fn(job_id)
    with control(d):
        reference = read_fn(d)
    verify_fn = (
        (lambda ref: verify_accepted_results_v2_impl(ref, profile=profile, reference_run_mod=reference_run_mod))
        if verify_accepted_results_fn is None
        else verify_accepted_results_fn
    )
    verify_fn(reference)
    result = reference_run_mod.bind_reference(
        d,
        reference,
        j["source_sha256"],
        j["plan"],
        checks,
        window=window,
        mode=mode,
        profile=profile,
    )
    if "job_id" in j and result["receipt"] != j.get("reference"):
        raise ModelValidationError("The pinned continuous reference changed")
    if verify_solver or startup_sampling.KEY in reference or fixed_bdf.ORDER in reference:
        cp = reference["checkpoints"][0]
        if verify_solver:
            legacy_fn = verify_legacy_source_impl if verify_legacy_source_fn is None else verify_legacy_source_fn
            legacy_fn(reference, {})
            route = solver_backend.comparison_route(cp, profile=profile, job=reference)
            if any(
                solver_backend.comparison_route(part, profile=profile, job=j) != route
                for part in j["checkpoints"]
            ):
                raise ModelValidationError(
                    "Restart and reference solver routes or degrees of freedom differ"
                )
        path = checkpoint_series.accepted_log(d, cp, 1, reference["attempt"])
        solver_backend.verify_saved_log(cp, path, profile=profile, job=reference)
    return result


def read_checkpoint_series_impl(
    job_id: str,
    checkpoint_index: int,
    metric_name: str,
    offset: int = 0,
    limit: int = 100,
    *,
    directory_fn: Callable[[str], Path],
    read_fn: Callable[[Path], Job] = read,
    verify_accepted_results_fn: Callable[[Job], None] | None = None,
    verify_carried_logs_fn: Callable[..., None] | None = None,
    load_reference_fn: Callable[..., Job | None] | None = None,
    chunk_keep_fn: Callable[[dict[str, Any]], dict[str, Any]] | None = None,
    max_bytes: int = MAX_MCP_PAYLOAD_BYTES,
    profile: ComsolVersionProfile = PROFILE_64,
) -> Job:
    if type(checkpoint_index) is not int or checkpoint_index < 1:
        raise ValueError("checkpoint_index must be a positive integer")
    if type(limit) is not int or type(offset) is not int or not 1 <= limit <= 256 or offset < 0:
        raise ValueError("limit must be 1..256 and offset nonnegative")
    if not isinstance(metric_name, str) or not metric_name.strip():
        raise ValueError("Specify the exact name of a quality check")
    d = directory_fn(job_id)
    verify_fn = (
        (lambda job: verify_accepted_results_v2_impl(job, profile=profile))
        if verify_accepted_results_fn is None
        else verify_accepted_results_fn
    )
    carried_fn = (
        (lambda job_dir, job, *, through=None: verify_carried_logs_impl(job_dir, job, through=through, profile=profile))
        if verify_carried_logs_fn is None
        else verify_carried_logs_fn
    )
    ref_fn = (
        (lambda job, *, window=None, verify_solver=False: load_reference_impl(job, directory_fn=directory_fn, read_fn=read_fn, verify_accepted_results_fn=verify_fn, profile=profile, window=window, verify_solver=verify_solver))
        if load_reference_fn is None
        else load_reference_fn
    )
    try:
        with control(d):
            job = read_fn(d)
        verify_fn(job)
        if checkpoint_index > len(job["checkpoints"]):
            return format_error(
                ERR_INVALID_PARAMETER,
                "Unknown or uncommitted checkpoint",
                chunk_keep_fn=chunk_keep_fn,
            )
        if "times" not in job["plan"][checkpoint_index - 1]:
            return format_error(
                ERR_INVALID_PARAMETER,
                "Select a transient solver checkpoint",
                chunk_keep_fn=chunk_keep_fn,
            )
        checks = job.get("quality_checks") or []
        metric = next((i for i, c in enumerate(checks) if c["name"] == metric_name), None)
        if metric is None:
            return format_error(
                ERR_INVALID_PARAMETER,
                "Unknown quality metric for this job",
                chunk_keep_fn=chunk_keep_fn,
            )
        carried_fn(d, job, through=checkpoint_index)
        rw_kwargs: dict[str, Any] = {}
        if profile is not PROFILE_64:
            rw_kwargs["profile"] = profile
        info, rows, base = checkpoint_series.read_window(
            d, job, checkpoint_index, metric, offset, limit, **rw_kwargs
        )
        if job.get("reference_job_id"):
            ref = ref_fn(job, window=(metric_name, base + offset, limit))
            if "max_abs_error" in checks[metric]:
                assert ref is not None
                values = ref["rows"][metric_name]
                for row, value in zip(rows, values[: len(rows)], strict=True):
                    delta = row["value"] - value
                    if not math.isfinite(delta):
                        raise ModelValidationError("Invalid signed error")
                    row.update(reference_value=value, signed_error=delta)
                info["reference_job_id"] = ref["receipt"]["job_id"]
                info["reference_series_sha256"] = ref["receipt"]["series_sha256"]
                info["reference_mode"] = job.get("reference_mode", "segmentation")
                info["reference_solver_backend"] = ref["receipt"].get(
                    "solver_backend", info["solver_backend"]
                )
        total = job["checkpoints"][checkpoint_index - 1]["saved_frames"]
    except (OSError, ValueError, TypeError, LookupError, AttributeError, ArithmeticError) as exc:
        raise ModelValidationError("Cannot verify checkpoint data, time grid or accepted log") from exc
    return page_records_impl(
        (("rows", row) for row in rows),
        total,
        offset,
        chunk_keep_fn=chunk_keep_fn,
        max_bytes=max_bytes,
        rows=[],
        **info,
    )


def read_restart_trial_series_impl(
    job_id: str,
    stage_index: int,
    trial_index: int,
    metric_name: str,
    offset: int = 0,
    limit: int = 100,
    *,
    directory_fn: Callable[[str], Path],
    read_fn: Callable[[Path], Job] = read,
    verify_accepted_results_fn: Callable[[Job], None] | None = None,
    verify_restart_logs_fn: Callable[[Path, Job], None] | None = None,
    load_reference_fn: Callable[..., Job | None] | None = None,
    quality_reader_mod: Any = quality_reader,
    chunk_keep_fn: Callable[[dict[str, Any]], dict[str, Any]] | None = None,
    max_bytes: int = MAX_MCP_PAYLOAD_BYTES,
    profile: ComsolVersionProfile = PROFILE_64,
) -> Job:
    if any(type(i) is not int or i < 1 for i in (stage_index, trial_index)):
        raise ValueError("stage_index and trial_index must be positive integers")
    if type(limit) is not int or type(offset) is not int or not 1 <= limit <= 256 or offset < 0:
        raise ValueError("limit must be 1..256 and offset nonnegative")
    if not isinstance(metric_name, str) or not metric_name.strip():
        raise ValueError("Specify the exact name of a reference-checked metric")
    d = directory_fn(job_id)
    verify_fn = (
        (lambda job: verify_accepted_results_v2_impl(job, profile=profile))
        if verify_accepted_results_fn is None
        else verify_accepted_results_fn
    )
    restart_logs_fn = (
        (lambda job_dir, job: verify_restart_logs_impl(job_dir, job, profile=profile, quality_reader_mod=quality_reader_mod))
        if verify_restart_logs_fn is None
        else verify_restart_logs_fn
    )
    ref_fn = (
        (lambda job, *, window=None, verify_solver=False: load_reference_impl(job, directory_fn=directory_fn, read_fn=read_fn, verify_accepted_results_fn=verify_fn, profile=profile, window=window, verify_solver=verify_solver))
        if load_reference_fn is None
        else load_reference_fn
    )
    try:
        with control(d):
            job = read_fn(d)
        trials = job.get("failed_restart_trials")
        if (
            job["state"] not in {"failed", "cancelled", "interrupted"}
            or job.get("pending_restart_trials")
            or stage_index != len(job["checkpoints"]) + 1
            or stage_index > len(job["plan"])
            or stage_index < 2
            or not job.get("reference_job_id")
            or not trials
            or trial_index > len(trials)
        ):
            return format_error(
                ERR_INVALID_PARAMETER,
                "Select a recorded rejection in the stopped restart stage",
                chunk_keep_fn=chunk_keep_fn,
            )
        checks = job["quality_checks"]
        metric = next((i for i, c in enumerate(checks) if c["name"] == metric_name), None)
        if metric is None or "max_abs_error" not in checks[metric]:
            return format_error(
                ERR_INVALID_PARAMETER,
                "Select a reference-checked metric",
                chunk_keep_fn=chunk_keep_fn,
            )
        verify_fn(job)
        restart_logs_fn(d, job)
        reference = ref_fn(job, verify_solver=True)
        assert reference is not None
        rw_kwargs: dict[str, Any] = {}
        if profile is not PROFILE_64:
            rw_kwargs["profile"] = profile
        if quality_reader_mod is not quality_reader:
            rw_kwargs["quality_reader_mod"] = quality_reader_mod
        info, rows, total = trial_resume.rejected_window(
            d, job, reference, trial_index, metric, offset, limit, **rw_kwargs
        )
    except (
        OSError,
        ValueError,
        TypeError,
        LookupError,
        AttributeError,
        ArithmeticError,
        ComsolError,
    ) as exc:
        raise ModelValidationError(f"Cannot verify the rejected restart series: {exc}") from exc
    return page_records_impl(
        (("rows", row) for row in rows),
        total,
        offset,
        chunk_keep_fn=chunk_keep_fn,
        max_bytes=max_bytes,
        rows=[],
        **info,
    )


def estimate_restart_timescale_impl(
    job_id: str,
    checkpoint_index: int,
    field_names: list[str],
    timeout_sec: int | float = 120,
    *,
    directory_fn: Callable[[str], Path],
    read_fn: Callable[[Path], Job] = read,
    verify_accepted_results_fn: Callable[[Job], None] | None = None,
    verify_carried_logs_fn: Callable[..., None] | None = None,
    preflight_mod: Any,
    execute_java_fn: Callable[..., dict[str, Any]],
    compute_hash_fn: Callable[[Path], str] = compute_file_hash,
    profile: ComsolVersionProfile = PROFILE_64,
) -> Job:
    if type(checkpoint_index) is not int or checkpoint_index < 1:
        raise ValueError("checkpoint_index must be a positive integer")
    if type(timeout_sec) not in (int, float) or not 0 < timeout_sec < math.inf:
        raise ValueError("timeout_sec must be positive and finite")
    restart_timescale.validate_fields(field_names)
    d = directory_fn(job_id)
    with control(d):
        job = read_fn(d)
    if checkpoint_index > len(job["checkpoints"]):
        raise ValueError("Unknown or uncommitted checkpoint")
    stage = job["plan"][checkpoint_index - 1]
    if "times" not in stage or stage.get("transient_mode") != "restart":
        raise ValueError("Select a transient restart checkpoint")
    if blocked := preflight_mod.version_block(False, job_id=job_id):
        return blocked
    verify_fn = (
        (lambda jb: verify_accepted_results_v2_impl(jb, profile=profile))
        if verify_accepted_results_fn is None
        else verify_accepted_results_fn
    )
    carried_fn = (
        (lambda job_dir, jb, *, through=None: verify_carried_logs_impl(job_dir, jb, through=through, profile=profile))
        if verify_carried_logs_fn is None
        else verify_carried_logs_fn
    )
    try:
        verify_fn(job)
        carried_fn(d, job, through=checkpoint_index)
        cp = job["checkpoints"][checkpoint_index - 1]
        if job.get("quality_checks"):
            vv_kwargs: dict[str, Any] = {"verify_solver": True}
            if profile is not PROFILE_64:
                vv_kwargs["profile"] = profile
            checkpoint_series.verified_values(d, job, checkpoint_index, 0, 0, 1, **vv_kwargs)
        else:
            path = checkpoint_series.accepted_log(d, cp, checkpoint_index, job["attempt"])
            solver_backend.verify_saved_log(cp, path, profile=profile, job=job)
            reference_run.verify_fixed_log(stage, cp, path, profile=profile)
        return restart_timescale.estimate(
            d,
            job,
            checkpoint_index,
            field_names,
            timeout_sec,
            execute_java_fn=execute_java_fn,
            compute_hash_fn=compute_hash_fn,
            profile=profile,
        )
    except (OSError, ValueError, TypeError, LookupError, AttributeError, ArithmeticError) as exc:
        raise ModelValidationError(
            "Cannot verify the transient checkpoint for timescale inspection"
        ) from exc


def compare_jobs_impl(
    job_ids: list[str],
    metric_name: str,
    limit: float,
    first_limit: float | None,
    *,
    mode: time_convergence.Comparison | Literal["repeatability", "restart"],
    component: str = "",
    mesh: str = "",
    peak_limit: float | None = None,
    seam_limit: float | None = None,
    directory_fn: Callable[[str], Path],
    read_fn: Callable[[Path], Job] = read,
    verify_accepted_results_fn: Callable[[Job], None] | None = None,
    verify_carried_logs_fn: Callable[..., None] | None = None,
    verify_legacy_source_fn: Callable[[Job, dict[Path, str]], None] | None = None,
    load_reference_fn: Callable[..., Job | None] | None = None,
    preflight_mod: Any = None,
    inspect_model_fn: Callable[[Path], dict[str, Any]] | None = None,
    compute_hash_fn: Callable[[Path], str] = compute_file_hash,
    profile: ComsolVersionProfile = PROFILE_64,
) -> Job:
    low, high = {"repeat": (2, 2), "repeatability": (2, 8), "restart": (1, 8)}.get(mode, (3, 8))
    if (
        not isinstance(job_ids, list)
        or not low <= len(job_ids) <= high
        or not all(isinstance(jid, str) for jid in job_ids)
        or len(set(job_ids)) != len(job_ids)
    ):
        raise ValueError(
            {
                "repeat": "Provide two distinct job IDs",
                "repeatability": "Provide 2..8 distinct job IDs with at least two per backend",
                "restart": "Provide 1..8 distinct restart job IDs",
            }.get(mode, "Provide 3..8 distinct job IDs from coarse to fine")
        )
    if not isinstance(metric_name, str) or not metric_name.strip():
        raise ValueError("Specify the exact name of a quality check")
    limits: list[Any] = [limit]
    if first_limit is not None or mode == "restart":
        limits.append(first_limit)
    if seam_limit is not None:
        limits.append(seam_limit)
    if mode == "mesh":
        if any(
            not isinstance(tag, str) or not re.fullmatch(r"[A-Za-z][A-Za-z0-9_]{0,63}", tag)
            for tag in (component, mesh)
        ):
            raise ValueError("Specify valid component and mesh tags")
        if peak_limit is not None:
            limits.append(peak_limit)
    if any(type(x) not in (int, float) or not 0 <= x < math.inf for x in limits):
        raise ValueError("Comparison limits must be finite nonnegative numbers")
    directories = [directory_fn(jid) for jid in job_ids]
    verify_fn = (
        (lambda jb: verify_accepted_results_v2_impl(jb, profile=profile))
        if verify_accepted_results_fn is None
        else verify_accepted_results_fn
    )
    carried_fn = (
        (lambda job_dir, jb, *, through=None: verify_carried_logs_impl(job_dir, jb, through=through, profile=profile))
        if verify_carried_logs_fn is None
        else verify_carried_logs_fn
    )
    legacy_fn = (
        (lambda jb, cache: verify_legacy_source_impl(jb, cache, compute_hash_fn=compute_hash_fn))
        if verify_legacy_source_fn is None
        else verify_legacy_source_fn
    )
    ref_fn = (
        (lambda jb, *, window=None, verify_solver=False: load_reference_impl(jb, directory_fn=directory_fn, read_fn=read_fn, verify_accepted_results_fn=verify_fn, verify_legacy_source_fn=legacy_fn, profile=profile, window=window, verify_solver=verify_solver))
        if load_reference_fn is None
        else load_reference_fn
    )
    levels = []
    snapshots = []
    legacy_sources: dict[Path, str] = {}
    try:
        for d in directories:
            with control(d):
                job = read_fn(d)
            verify_fn(job)
            checks = job.get("quality_checks") or []
            metric = next((i for i, check in enumerate(checks) if check["name"] == metric_name), None)
            if metric is None:
                return format_error(ERR_INVALID_PARAMETER, "Unknown metric for one or more jobs")
            carried_fn(d, job)
            if mode == "restart":
                snapshots.append((d, job, metric))
            else:
                levels.append(time_convergence.level(d, job, metric, profile=profile))
            if mode != "mesh":
                legacy_fn(job, legacy_sources)
            if mode != "restart" and job.get("reference_job_id"):
                ref_fn(job, window=(metric_name, 0, 1))
        if mode == "restart":
            tolerances = dict(
                max_abs_error=limit,
                max_first_new_error=first_limit,
                max_seam_gap=seam_limit,
            )
            return restart_accuracy.assess(
                snapshots, metric_name, tolerances, ref_fn, profile=profile
            )
        if mode == "repeat":
            return run_comparison.compare(
                levels[0], levels[1], limit, first_limit, profile=profile
            )
        if mode == "repeatability":
            backends = [level.job.get("solver_backend", "cpu") for level in levels]
            if any(backends.count(name) < 2 for name in set(backends)):
                return format_error(
                    ERR_INVALID_PARAMETER, "Provide at least two jobs per included backend"
                )
            return run_comparison.repeatability(levels, limit, first_limit, profile=profile)
        if mode == "mesh":
            if preflight_mod is not None and (blocked := preflight_mod.version_block(False)):
                return blocked
            if inspect_model_fn is None:
                raise ModelValidationError("Mesh convergence requires inspect_model_fn")
            return mesh_convergence.assess(
                levels,
                component,
                mesh,
                limit,
                first_limit,
                peak_limit,
                inspect_model_fn=inspect_model_fn,
                compute_hash_fn=compute_hash_fn,
            )
        return time_convergence.assess(levels, limit, first_limit)
    except (OSError, ValueError, TypeError, LookupError, AttributeError, ArithmeticError) as exc:
        raise ModelValidationError("Cannot verify BDF settings or accepted data") from exc


def assess_time_step_convergence_impl(
    job_ids: list[str],
    metric_name: str,
    max_abs_change: float,
    max_first_new_change: float | None = None,
    **kwargs: Any,
) -> Job:
    return compare_jobs_impl(
        job_ids,
        metric_name,
        max_abs_change,
        max_first_new_change,
        mode="time",
        **kwargs,
    )


def assess_mesh_convergence_impl(
    job_ids: list[str],
    metric_name: str,
    component_tag: str,
    mesh_tag: str,
    max_abs_change: float,
    max_first_new_change: float | None = None,
    max_change_fraction_of_peak: float | None = None,
    **kwargs: Any,
) -> Job:
    return compare_jobs_impl(
        job_ids,
        metric_name,
        max_abs_change,
        max_first_new_change,
        mode="mesh",
        component=component_tag,
        mesh=mesh_tag,
        peak_limit=max_change_fraction_of_peak,
        **kwargs,
    )


def compare_solver_runs_impl(
    left_job_id: str,
    right_job_id: str,
    metric_name: str,
    max_abs_error: float,
    max_first_new_error: float | None = None,
    **kwargs: Any,
) -> Job:
    return compare_jobs_impl(
        [left_job_id, right_job_id],
        metric_name,
        max_abs_error,
        max_first_new_error,
        mode="repeat",
        **kwargs,
    )


def assess_solver_repeatability_impl(
    job_ids: list[str],
    metric_name: str,
    max_abs_error: float,
    max_first_new_error: float | None = None,
    **kwargs: Any,
) -> Job:
    return compare_jobs_impl(
        job_ids,
        metric_name,
        max_abs_error,
        max_first_new_error,
        mode="repeatability",
        **kwargs,
    )


def assess_restart_accuracy_impl(
    job_ids: list[str],
    metric_name: str,
    max_abs_error: float,
    max_first_new_error: float,
    max_seam_gap: float | None = None,
    **kwargs: Any,
) -> Job:
    return compare_jobs_impl(
        job_ids,
        metric_name,
        max_abs_error,
        max_first_new_error,
        mode="restart",
        seam_limit=max_seam_gap,
        **kwargs,
    )
