"""Persistent, server-local COMSOL solve jobs. Only the worker owns process handles."""

from __future__ import annotations

import json
import math
import os
import re
import subprocess
import sys
import threading
import time
import uuid
from collections.abc import Callable
from pathlib import Path
from typing import Any, Literal

from pydantic import StrictBool, StrictFloat, StrictInt

from ..comsol_java.bridge import compute_file_hash
from ..comsol_java.errors import ComsolConnectionError, ComsolError, ModelValidationError
from ..comsol_java.file_transactions import file_publish_lock
from . import (
    adaptive_restart,
    backend_reference,
    bdf_tolerance,
    checkpoint_schedule,
    checkpoint_series,
    cudss_options,
    fixed_bdf,
    gpu_memory,
    identity,
    mesh_convergence,
    model_guard,
    preflight,
    reference_run,
    response_chunks,
    restart_accuracy,
    restart_fields,
    restart_history,
    restart_timescale,
    restart_variables,
    run_comparison,
    startup_sampling,
    stationary,
    time_convergence,
    trial_resume,
)
from . import solver_cores as core_control
from .quality import checks_digest, consistent_summary, validate_checks
from .restart_plan import restart_preview
from .safety import (
    ERR_INSUFFICIENT_RESOURCES,
    ERR_INVALID_PARAMETER,
    ERR_LICENSE_CHECK_FAILED,
    ERR_LICENSE_UNAVAILABLE,
    ERR_MCP_VERSION_MISMATCH,
    ERR_RESULT_QUALITY_FAILED,
    MAX_MCP_PAYLOAD_BYTES,
    exception_to_error_response,
    format_error,
    measure_json_bytes,
    run_guarded,
    validate_cow_paths,
)
from .solve_diagnosis import diagnose as _diagnosis
from .solve_diagnosis import recovery_action
from .solver_backend import check_assignment, comparison_route, verify_routes, verify_saved_log

ACTIVE = {"queued", "running", "cancelling", "publishing"}
RESUMABLE = {"failed", "cancelled", "interrupted"}
JOB_ID = re.compile(r"[a-f0-9]{32}")
Job = dict[str, Any]
_RESTART_OPTIONS = ("bdf_restart_refinement", "bdf_restart_window_s")
_ADAPTIVE_LIMITS = ("bdf_steps_per_interval", "bdf_initial_step_s", "initial_step_s", "max_step_s")


def root() -> Path:
    return Path(
        os.environ.get("HYDROBENCH_JOB_DIR", Path.home() / ".hydrodisturb" / "jobs")
    ).resolve()


def directory(job_id: str) -> Path:
    if not JOB_ID.fullmatch(job_id):
        raise ValueError("Invalid job ID")
    d = root() / job_id
    if d.is_symlink() or not d.is_dir() or d.resolve().parent != root():
        raise ValueError("Unknown job ID")
    return d


def control(d: Path):
    return file_publish_lock(d / "control.lock", timeout_sec=10)


def read(d: Path) -> Job:
    """Read while holding control(d), including during worker cancellation checks."""
    path = d / "state.json"
    if path.is_symlink():
        raise ValueError("Unexpected job state symlink")
    j = json.loads(path.read_text("utf-8"))
    if not isinstance(j, dict) or j.get("job_id") != d.name:
        raise ValueError("Job record does not match its directory")
    if j["state"] not in ACTIVE | RESUMABLE | {"succeeded"} or not math.isfinite(j["updated_at"]):
        raise ValueError("Invalid job state")
    if not all(isinstance(j[k], str) for k in ("phase", "output_model")):
        raise ValueError("Invalid job summary")
    return j


def write(d: Path, job: Job, **changes: Any) -> None:
    """Commit under control(d). Expose changes only after the atomic replace succeeds."""
    updated = {**job, **changes, "updated_at": time.time()}
    tmp = d / "state.tmp"
    with tmp.open("w", encoding="utf-8") as f:
        json.dump(updated, f, allow_nan=False)
        f.flush()
        os.fsync(f.fileno())
    # Windows readers outside the service may briefly deny deletion of state.json.
    for retry in range(5):
        try:
            os.replace(tmp, d / "state.json")
            break
        except PermissionError as exc:
            if getattr(exc, "winerror", None) not in (5, 32, 33) or retry == 4:
                raise
            time.sleep(0.01 * 2**retry)
    job.update(updated)


def failure(exc: Exception) -> Job:
    """Store worker diagnostics separately from the status of the polling RPC."""
    response = exception_to_error_response(exc)
    return {
        "error": f"{type(exc).__name__}: {exc}"[:2048],
        "job_error_code": response["error_code"],
        "job_error_details": response.get("details"),
        "job_diagnosis": _diagnosis(response["error_code"], str(exc)),
    }


def tail(path: Path, size: int = 4096) -> str:
    try:
        with path.open("rb") as f:
            f.seek(max(0, os.fstat(f.fileno()).st_size - size))
            return f.read().decode("utf-8", "replace")
    except OSError:
        return ""


def current(d: Path) -> Job:
    j = read(d)
    if j["state"] in ACTIVE and (j.get("worker_pid") or time.time() - j["launched_at"] > 30):
        try:
            with file_publish_lock(d / "worker.lock", timeout_sec=0):
                write(
                    d,
                    j,
                    state="interrupted",
                    phase="stopped",
                    **failure(ComsolConnectionError("Worker lease lost")),
                )
        except TimeoutError:
            pass
    return j


def _next_input(j: Job) -> tuple[Path, str | None]:
    """A replayed time prefix uses the last study or the original input."""
    completed = len(j["checkpoints"])
    if completed < len(j["plan"]) and j["plan"][completed].get("transient_mode") == "replay":
        completed = next(i for i, stage in enumerate(j["plan"]) if "times" in stage)
    if completed:
        cp = j["checkpoints"][completed - 1]
        return Path(cp["path"]), cp["sha256"]
    return Path(j["source_model"]), j.get("source_sha256")


def _recovery(j: Job) -> Job:
    n = len(j["checkpoints"])
    done = n == len(j["plan"])
    guidance = {}
    code = j.get("job_error_code")
    symptoms = (j.get("job_diagnosis") or {}).get("symptoms", [])
    if code in ("MODEL_VALIDATION_FAILED", "MODEL_NOT_FOUND") and (
        done or "solver_core_conflict" not in symptoms
    ):
        action = "verify_input_or_checkpoint"
    elif done:
        action = "publish_only"
    elif code == ERR_MCP_VERSION_MISMATCH:
        action = "reconnect_mcp"
    elif code == ERR_RESULT_QUALITY_FAILED:
        failures = [
            f.get("reason") for row in (j.get("failed_quality") or {}).get("checks", [])
            for f in row.get("failures", [])
        ]
        action = (
            "review_stationary_batches" if failures and set(failures) == {"max_batch_change"}
            else "review_result_quality"
        )
        if (j.get("failed_quality") or {}).get(restart_fields.FAILURES):
            action = "review_restart_fields"
        elif (
            not done and j.get("reference_job_id")
            and {"max_abs_error", "max_first_new_error"}.intersection(failures)
        ):
            guidance = reference_run.failure_guidance(j, n)
    elif specific := recovery_action(symptoms):
        action = specific
    elif code == ERR_INSUFFICIENT_RESOURCES:
        action = "free_resources"
    elif code in (ERR_LICENSE_UNAVAILABLE, ERR_LICENSE_CHECK_FAILED):
        action = "check_license"
    elif code == "TIMEOUT_EXCEEDED":
        action = "increase_timeout"
    elif "jvm_startup_failure" in symptoms:
        action = "check_java_environment"
    elif {"nonlinear_nonconvergence", "iteration_limit", "bdf_settings_conflict"}.intersection(symptoms):
        action = "review_solver"
    else:
        action = "retry_stage"
    src, digest = _next_input(j)
    return {
        "action": action,
        "next_stage": None if done else n + 1,
        "publish_only": done,
        "input_model": str(src),
        "input_sha256": digest,
        **trial_resume.recovery_hint(j),
        **guidance,
    }


def _checkpoint_memory(j: Job) -> Job | None:
    """Report the largest measured process peak across committed stages only."""
    measured = [
        cp
        for cp in j.get("checkpoints", [])
        if isinstance(cp, dict)
        and cp.get("peak_working_set_scope") == "windows_java_process"
        and type(cp.get("peak_working_set_bytes")) is int
        and cp["peak_working_set_bytes"] > 0
    ]
    if not measured:
        return None
    largest = max(measured, key=lambda cp: cp["peak_working_set_bytes"])
    return {
        "peak_working_set_bytes": largest["peak_working_set_bytes"],
        "peak_working_set_scope": largest["peak_working_set_scope"],
        "peak_stage_index": largest["index"],
        "measured_stages": len(measured),
        "all_stages_measured": len(measured) == len(j.get("plan", [])),
    }


def summary(d: Path, j: Job, detail: bool = True) -> Job:
    result = {k: v for k, v in j.items() if k not in ("plan", "checkpoints", "quality_checks")}
    if j.get("quality_checks"):
        result["quality_check_names"] = [c["name"] for c in j["quality_checks"]]
    result.update(
        completed=len(j["checkpoints"]),
        total=len(j["plan"]),
        checkpoint_memory=_checkpoint_memory(j),
        latest_checkpoint=j["checkpoints"][-1] if j["checkpoints"] else None,
        job_dir=str(d),
        can_resume=j["state"] in RESUMABLE,
    )
    if measured_gpu := gpu_memory.checkpoint_summary(j):
        result["checkpoint_gpu_memory"] = measured_gpu
    if result["can_resume"]:
        result["recovery"] = _recovery(j)
    # The last step determines the segmentation mode, even after initial studies.
    final = j["plan"][-1]
    if "times" in final:
        result["transient_mode"] = final.get("transient_mode", "restart")
        for key in (*_ADAPTIVE_LIMITS, "bdf_fixed_step_s", *bdf_tolerance.KEYS, "solver_backend", *_RESTART_OPTIONS):
            if key in final:
                result[key] = final[key]
    if final.get("transient_mode") == "replay":
        result["solver_warning"] = (
            "Replay recomputes each cumulative prefix from the same initial model. "
            "It costs extra time and storage. Use the final checkpoint alone for all frames."
        )
    elif "times" in final and final["seed"]:
        if "skip_repeated_bdf_init" in final:
            result["skip_repeated_bdf_init"] = final["skip_repeated_bdf_init"]
        result["solver_warning"] = (
            "Time segments restart the integrator. Unbounded automatic steps can depend on segment length. "
            "Compare both copies of each shared time "
            "before merging frames, especially pressure and other algebraic variables. "
            "Use one continuous solve when solver history must be preserved."
        )
        if "bdf_restart_refinement" in final:
            result["solver_warning"] += (
                " Local step refinement rebuilds BDF history after each restart. "
                "Check the first new frame against a continuous control."
            )
    elif "iterations" in final:
        result["solver_warning"] = (
            "Fixed iteration counts do not certify convergence. Verify residuals and physical outputs."
        )
    if detail:
        continuation = j.get("restart_trial_resume") if j["state"] == "queued" else None
        result.update(restart_preview(j["plan"], len(j["checkpoints"]), continuation))
        result.update(stationary.preview(j["plan"], len(j["checkpoints"])))
        progress = d / j["progress_file"]
        result["progress_tail"] = tail(progress)
        try:
            result["progress_updated_at"] = progress.stat().st_mtime
        except OSError:
            result["progress_updated_at"] = None
    return result


def launch(d: Path, j: Job) -> Job:
    attempt = j.get("attempt", 0) + 1
    continuation = j.get("restart_trial_resume")
    history = j.get("pending_restart_trials") or j.get("failed_restart_trials")
    write(
        d,
        j,
        state="queued",
        phase="starting",
        attempt=attempt,
        launched_at=time.time(),
        mcp_version=identity.SERVER_VERSION,
        mcp_source_sha256=identity.SOURCE_SHA256,
        worker_version=None,
        worker_version_match=None,
        error=None,
        job_error_code=None,
        job_error_details=None,
        job_diagnosis=None,
        failed_quality=None,
        failed_restart_trials=history if continuation else None,
        pending_restart_trials=None,
        progress_file=f"attempt-{attempt}.log",
        worker_pid=None,
        stage_index=continuation["stage_index"] if continuation else None,
        solver_log=None,
        **(trial_resume.bind(continuation["evidence_sha256"]) if continuation else {}),
    )
    opts: Job = {"start_new_session": True}
    if os.name == "nt":
        opts = {"creationflags": subprocess.CREATE_NEW_PROCESS_GROUP | subprocess.DETACHED_PROCESS}
    env = os.environ.copy()
    env["PYTHONPATH"] = os.pathsep.join(
        filter(
            None,
            (
                str(Path(__file__).resolve().parents[2]),
                env.get("PYTHONPATH"),
            ),
        )
    )
    try:
        with (d / "worker.log").open("ab") as log:
            proc = subprocess.Popen(
                [sys.executable, "-m", "hydro_disturb_bench.mcp.job_worker", d.name, str(attempt)],
                stdin=subprocess.DEVNULL,
                stdout=log,
                stderr=subprocess.STDOUT,
                env=env,
                **opts,
            )
        threading.Thread(target=proc.wait, daemon=True).start()
    except OSError as exc:
        error = ComsolConnectionError("Could not start solve worker", details=str(exc))
        write(d, j, state="failed", phase="stopped", **failure(error))
        return {**exception_to_error_response(error), "job_id": d.name}
    return summary(d, j)


def _bdf_limits(times: list[float], steps: int, requested: float | None = None) -> Job:
    if type(steps) is not int or steps <= 0:
        raise ValueError("bdf_steps_per_interval must be a positive integer")
    interval = min(b - a for a, b in zip(times, times[1:]))
    limit = interval / steps
    if requested is not None and (
        type(requested) not in (int, float) or not 0 < requested <= limit
    ):
        raise ValueError("bdf_initial_step_s must be positive and not exceed the base BDF step cap")
    initial = float(requested) if requested is not None else min((times[-1] - times[0]) / 1000, limit)
    if not (0 < initial <= limit < math.inf):
        raise ValueError("BDF time steps must be positive and finite")
    limits = dict(bdf_steps_per_interval=steps, initial_step_s=initial, max_step_s=limit)
    if requested is not None:
        limits["bdf_initial_step_s"] = initial
    return limits


def _resource_error(report: Job, **extra: Any) -> Job:
    return format_error(
        "MODEL_VALIDATION_FAILED" if report.get("model", {}).get("errors") else preflight.failure_code(report),
        "Solve blocked by preflight",
        extra={"preflight": report, **extra},
    )


def _verify_legacy_source(job: Job, cache: dict[Path, str]) -> None:
    """Legacy acceptance bound the solution but omitted the source digest."""
    if all("quality_binding_version" in cp for cp in job["checkpoints"]):
        return
    source = Path(job["source_model"])
    if source not in cache:
        if (
            not source.is_absolute() or source.suffix.lower() != ".mph"
            or source.is_symlink() or not source.is_file()
        ):
            raise ModelValidationError("Legacy comparisons require the original source MPH")
        cache[source] = compute_file_hash(source)
    if cache[source] != job["source_sha256"]:
        raise ModelValidationError("Original source differs from the legacy job")


def load_reference(
    j: Job, *, window: tuple[str, int, int] | None = None, verify_solver: bool = False,
) -> Job | None:
    """Recheck the approved continuous trace. A read-only page may request a row slice."""
    job_id = j.get("reference_job_id")
    checks = j.get("quality_checks", [])
    mode = j.get("reference_mode", "segmentation")
    reference_run.check_request(j["plan"], checks, job_id, mode)
    if job_id is None:
        return None
    if job_id == j.get("job_id"):
        raise ModelValidationError("A job cannot be its own continuous reference")
    d = directory(job_id)
    with control(d):
        reference = read(d)
    verify_accepted_results(reference)
    result = reference_run.bind_reference(
        d, reference, j["source_sha256"], j["plan"], checks, window=window, mode=mode,
    )
    if "job_id" in j and result["receipt"] != j.get("reference"):
        raise ModelValidationError("The pinned continuous reference changed")
    if verify_solver or startup_sampling.KEY in reference or fixed_bdf.ORDER in reference:
        cp = reference["checkpoints"][0]
        if verify_solver:
            _verify_legacy_source(reference, {})
            route = comparison_route(cp)
            if any(comparison_route(part) != route for part in j["checkpoints"]):
                raise ModelValidationError("Restart and reference solver routes or degrees of freedom differ")
        path = checkpoint_series.accepted_log(d, cp, 1, reference["attempt"])
        verify_saved_log(cp, path)
    return result


def _verify_carried_logs(d: Path, job: Job, through: int | None = None) -> None:
    """Check the reused evidence leading to a checkpoint, outside the job lock."""
    for number, cp in enumerate(job["checkpoints"], start=1):
        if through is not None and number > through:
            break
        if "restart_trial_resume" in cp:
            trial_resume.verify_logs(d, cp, job)


def verify_restart_logs(d: Path, job: Job) -> None:
    """Verify the accepted attempt and trial before reusing a saved restart."""
    _verify_carried_logs(d, job)
    grid = None
    for number, cp in enumerate(job["checkpoints"], start=1):
        stage = job["plan"][number - 1]
        if job.get("reference_job_id") and job.get("reference_mode") != "backend" and "times" in stage:
            # The control markers and step counts do not cover the metric payload.
            # Validate every chunk of every metric, retaining only one value.
            try:
                if grid is None:
                    grid = checkpoint_series.time_grid(job)
                checkpoint_series.verified_values(d, job, number, 0, 0, 1, grid=grid, verify_solver=True)
            except (OSError, ValueError, TypeError, LookupError, AttributeError, ArithmeticError) as exc:
                raise ModelValidationError(f"Cannot verify accepted series for stage {number}") from exc
            continue
        sampled = startup_sampling.PIN in stage or fixed_bdf.ORDER in stage
        if sampled:
            if grid is None:
                grid = checkpoint_series.time_grid(job)
            stage, _, _ = checkpoint_series.verified_grid(job, number - 1, cp, grid)
        fixed = sampled or ("bdf_fixed_step_s" in stage and stage.get("transient_mode") == "restart")
        controls = sampled or any(
            k in cp for k in (
                *bdf_tolerance.KEYS, restart_variables.KEY, core_control.KEY, cudss_options.KEY, restart_fields.KEY,
            )
        )
        if not fixed and not controls:
            continue
        path = checkpoint_series.accepted_log(d, cp, number, job["attempt"])
        if controls:
            verify_saved_log(cp, path)
        if fixed:
            reference_run.verify_fixed_log(stage, cp, path)


def verify_reference_publication(d: Path, job: Job) -> None:
    """Revalidate the pinned trace before publication, including publish-only recovery."""
    backend = job.get("reference_mode") == "backend"
    if not job["checkpoints"] or (not backend and not job.get("reference_job_id")):
        return
    try:
        name = job["reference"]["metrics"][0]
        load_reference(job, window=(name, 0, 1))
        if backend:
            checkpoint_series.read_window(d, job, 1, 0, 0, 1)
    except (OSError, ValueError, TypeError, LookupError, AttributeError, ArithmeticError) as exc:
        records = "both backend comparison records" if backend else "continuous reference"
        raise ModelValidationError(f"Cannot verify {records} before publication") from exc


def _submit(
    source: str,
    output: str,
    studies: list[str],
    solver: str | None,
    times: list[float] | None,
    every: int | None,
    batches: list[int] | None,
    timeout: float | None,
    skip_repeated_bdf_init: bool,
    transient_mode: str,
    bdf_steps_per_interval: int | None,
    expected_source_sha256: str | None,
    resource_limits: Job,
    preflight_only: bool,
    bdf_restart_refinement: int | None = None,
    bdf_restart_window_s: float | None = None,
    model_check: str = "off",
    quality_checks: list[dict] | None = None,
    reference_job_id: str | None = None,
    bdf_restart_candidates: list[dict] | None = None,
    bdf_fixed_step_s: float | None = None,
    solver_backend: str = "cpu",
    bdf_initial_step_s: float | None = None,
    reference_mode: str = "segmentation",
    bdf_relative_tolerance: float | None = None,
    checkpoint_times_s: list[float] | None = None,
    bdf_segregated_tolerance_factor: float | None = None,
    bdf_segregated_jacobian_update: bdf_tolerance.JacobianUpdate | None = None,
    restart_probe_fields: list[str] | None = None,
    bdf_startup_sampling: dict[str, Any] | None = None,
    bdf_fixed_order: int | None = None,
    restart_field_limits: dict[str, Any] | None = None,
    restart_history_field: str | None = None,
) -> Job:
    err = validate_cow_paths(source, output, allow_overwrite=False)
    if err:
        return err
    src, dst = Path(source).resolve(), Path(output).resolve()
    if any(p.suffix.lower() != ".mph" for p in (src, dst)) or dst.exists():
        raise ValueError("Expected source MPH and a new output MPH")
    if model_check not in ("off", "structure", "physics"):
        raise ValueError("model_check must be off, structure or physics")
    solver_backend = preflight.gpu.validate_backend(solver_backend)
    cores = resource_limits.get(core_control.KEY)
    if cores is not None and not core_control.valid(cores):
        raise ValueError("solver_cores must be a positive integer below 1000000000")
    solver_controls = {} if cores is None else {core_control.KEY: cores}
    if cudss_options.KEY in resource_limits:
        controls = cudss_options.normalize(resource_limits[cudss_options.KEY], solver_backend)
        resource_limits[cudss_options.KEY] = solver_controls[cudss_options.KEY] = controls
    if solver_backend == "cpu" and (
        resource_limits.get("min_free_gpu_memory_bytes") or resource_limits.get("gpu_memory_profile") is not None
    ):
        raise ValueError("GPU memory limits require solver_backend='cudss' or 'auto'")
    requested_solver_backend = solver_backend
    checks = validate_checks(quality_checks)
    if timeout is not None and (type(timeout) not in (int, float) or not 0 < timeout < math.inf):
        raise ValueError("timeout_sec must be positive")
    if not isinstance(studies, list) or (solver is not None and not solver):
        raise ValueError("Require a list of study tags or a nonempty solver tag")
    if not all(
        isinstance(t, str) and re.fullmatch(r"[A-Za-z][A-Za-z0-9_]*", t)
        for t in studies + ([solver] if solver else [])
    ):
        raise ValueError("Invalid COMSOL tag")
    plan: list[Job] = [{"study": t, "solver_backend": solver_backend} for t in studies]
    if transient_mode not in ("restart", "replay"):
        raise ValueError("transient_mode must be restart or replay")
    if times is None and (transient_mode != "restart" or bdf_steps_per_interval is not None):
        raise ValueError("Transient options require time_points_s")
    if bdf_steps_per_interval is not None and (
        type(bdf_steps_per_interval) is not int or bdf_steps_per_interval <= 0
    ):
        raise ValueError("bdf_steps_per_interval requires a positive integer")
    if bdf_initial_step_s is not None and bdf_steps_per_interval is None:
        raise ValueError("bdf_initial_step_s requires bdf_steps_per_interval")
    if bdf_relative_tolerance is not None and (
        not times or not solver or not bdf_tolerance.valid(bdf_relative_tolerance)
    ):
        raise ValueError("bdf_relative_tolerance requires solver_tag, time_points_s and a number between 0 and 1")
    bdf_controls = {} if bdf_relative_tolerance is None else {bdf_tolerance.KEY: bdf_relative_tolerance}
    if bdf_segregated_tolerance_factor is not None:
        value = bdf_segregated_tolerance_factor
        if not times or not solver or type(value) not in (int, float) or not 0 < value <= sys.float_info.max:
            raise ValueError("bdf_segregated_tolerance_factor requires a transient solver and a finite positive number")
        bdf_controls[bdf_tolerance.FACTOR] = float(value)
    if bdf_segregated_jacobian_update is not None:
        if not times or not solver or not bdf_tolerance.valid_update(bdf_segregated_jacobian_update):
            raise ValueError("bdf_segregated_jacobian_update requires a transient solver and valid subjtech")
        bdf_controls[bdf_tolerance.JACOBIAN] = bdf_segregated_jacobian_update
    if times is not None and batches is not None:
        raise ValueError("Choose transient or stationary checkpoints")
    if checkpoint_times_s is not None and (not solver or times is None or every is not None):
        raise ValueError("checkpoint_times_s requires a transient solver without checkpoint_every")
    schedule = {} if checkpoint_times_s is None else {checkpoint_schedule.KEY: checkpoint_times_s}
    if bdf_fixed_order is not None:
        if bdf_fixed_step_s is None or type(bdf_fixed_order) is not int or bdf_fixed_order not in (1, 2):
            raise ValueError("bdf_fixed_order requires bdf_fixed_step_s and an integer order of 1 or 2")
        bdf_controls[fixed_bdf.ORDER] = bdf_fixed_order
    if bdf_fixed_step_s is not None and (
        times is None or bdf_steps_per_interval is not None
        or bdf_restart_refinement is not None or bdf_restart_window_s is not None
    ):
        raise ValueError("Fixed BDF requires time points without adaptive limits or refinement")
    if solver:
        if times is not None:
            if (
                not isinstance(times, list) or len(times) < 2
                or (every is not None and (type(every) is not int or every < 1))
                or not all(type(t) in (int, float) and -math.inf < t < math.inf for t in times)
                or any(a >= b for a, b in zip(times, times[1:]))
                or not math.isfinite(times[-1] - times[0])
            ):
                raise ValueError(
                    "Provide increasing times in seconds and a positive checkpoint interval"
                )
            options: Job = {"transient_mode": transient_mode, "solver_backend": solver_backend}
            options.update(bdf_controls)
            if bdf_fixed_step_s is not None:
                fixed_bdf.steps(times, bdf_fixed_step_s)
                options.update(bdf_fixed_step_s=float(bdf_fixed_step_s), initial_step_s=float(bdf_fixed_step_s))
            if bdf_steps_per_interval is not None:
                # The same cap and starting step must apply even to a short final segment.
                options.update(_bdf_limits(times, bdf_steps_per_interval, bdf_initial_step_s))
            parts = list(checkpoint_schedule.segments(times, every, checkpoint_times_s))
            for i, part in enumerate(parts):
                if bdf_initial_step_s is not None:
                    start = times[0] if transient_mode == "replay" else part[0]
                    if not start < start + options["initial_step_s"] < math.inf:
                        raise ValueError("bdf_initial_step_s cannot advance time at this segment start")
                if bdf_fixed_step_s is not None:
                    fixed_bdf.steps(part, bdf_fixed_step_s)
                plan.append(
                    {
                        **options,
                        "solver": solver,
                        "times": part,
                        "seed": i > 0 and transient_mode == "restart",
                        "skip_repeated_bdf_init": skip_repeated_bdf_init,
                    }
                )
        elif batches is not None:
            plan.extend(stationary.batches(batches, solver, solver_backend))
        else:
            plan.append({"solver": solver, "solver_backend": solver_backend})
    elif times is not None or batches is not None:
        raise ValueError("Segmented runs require solver_tag")
    if not plan:
        raise ValueError("Select at least one existing study or solver")
    sampling = startup_sampling.configure(plan, bdf_startup_sampling)
    startup_sampling.check_memory_target(sampling, resource_limits)
    if checkpoint_times_s is not None:
        transient = [s for s in plan if "times" in s]
        points = [transient[0]["times"][0]] + [t for s in transient for t in s["times"][1:]]
        pin = checkpoint_schedule.digest(points, checkpoint_times_s, transient_mode)
        for s in transient:
            s[checkpoint_schedule.PIN] = pin
    probes = restart_history.configure(plan, restart_history_field, restart_probe_fields, restart_field_limits)
    for stage in plan:
        stage.update(solver_controls)
    stationary.validate(plan, checks)
    reference_run.check_request(plan, checks, reference_job_id, reference_mode)
    adaptive_restart.configure_candidates(
        plan, checks, bdf_restart_candidates, factor=bdf_restart_refinement, window=bdf_restart_window_s,
    )
    adaptive_restart.refine_restarts(plan, bdf_restart_refinement, bdf_restart_window_s)
    if any("max_seam_gap" in c for c in checks) and not any(
        s.get("seed") and "times" in s for s in plan
    ):
        raise ValueError("max_seam_gap requires at least one real transient restart")
    if expected_source_sha256 is not None and (
        not isinstance(expected_source_sha256, str)
        or not re.fullmatch(r"[0-9A-Fa-f]{64}", expected_source_sha256)
    ):
        raise ValueError("expected_source_sha256 must contain 64 hexadecimal digits")
    # Do not start a licensing JVM for a replacement file the caller rejected.
    digest = compute_file_hash(src) if expected_source_sha256 is not None or model_check != "off" else None
    if expected_source_sha256 is not None and digest != expected_source_sha256.upper():
        raise ModelValidationError("Source model differs from expected_source_sha256")
    if blocked := preflight.version_block(preflight_only):
        return blocked
    reference_info = {}
    if reference_job_id is not None:
        digest = digest or compute_file_hash(src)

        def bind() -> Job:
            baseline = load_reference(dict(
                reference_job_id=reference_job_id, plan=plan, reference_mode=reference_mode,
                source_sha256=digest, quality_checks=checks,
            ))
            return dict(
                reference_job_id=reference_job_id, reference=baseline["receipt"], reference_mode=reference_mode,
            )

        # With a fixed backend the reference can be rejected before any license or model JVM.
        if requested_solver_backend != "auto":
            reference_info = bind()
    # Resolve auto once. Use the same concrete choice for binding, dispatch and recovery.
    report = preflight.check_resources(
        src, dst, root(), solver_backend=requested_solver_backend, **resource_limits
    )
    solver_backend = report["solver_backend_selected"]
    for stage in plan:
        stage["solver_backend"] = solver_backend
    if model_check != "off":
        model_guard.inspect(
            report, src, digest, plan, model_check, checks, timeout, require_direct=reference_mode == "backend",
        )
        if report["ready"] and reference_mode == "backend":
            backend_reference.check_routes(reference_info["reference"], report.get("solver_backend_routes"))
        solver_backend = report["solver_backend_selected"]
        for stage in plan:
            stage["solver_backend"] = solver_backend
    if not report["ready"] and not preflight_only:
        return _resource_error(report)
    # Pin before creating a ticket. The worker rechecks after waiting for both locks.
    digest = digest or compute_file_hash(src)
    if reference_job_id is not None and report["ready"] and requested_solver_backend == "auto":
        reference_info = bind()
    if preflight_only:
        preview = dict(preflight=report, source_sha256=digest, total=len(plan), preflight_only=True)
        preview.update(schedule)
        preview.update(sampling)
        preview.update(probes)
        preview.update(solver_controls)
        preview.update({k: plan[-1][k] for k in _RESTART_OPTIONS if k in plan[-1]})
        preview.update(bdf_controls)
        if bdf_steps_per_interval is not None:
            preview.update({k: plan[-1][k] for k in _ADAPTIVE_LIMITS if k in plan[-1]})
        preview.update(restart_preview(plan, 0))
        preview.update(stationary.preview(plan, 0))
        if bdf_fixed_step_s is not None:
            preview.update(bdf_fixed_step_s=bdf_fixed_step_s, **fixed_bdf.step_budget(plan))
        preview.update(reference_info)
        preview["mcp_version"] = identity.SERVER_VERSION
        if checks:
            preview["quality_check_names"] = [c["name"] for c in checks]
        return preview
    d = root() / uuid.uuid4().hex
    d.mkdir(mode=0o700, parents=True)
    with control(d):
        return launch(
            d,
            dict(
                job_id=d.name,
                source_model=str(src),
                source_sha256=digest,
                output_model=str(dst),
                created_at=time.time(),
                plan=plan,
                **schedule,
                **sampling,
                **probes,
                **({checkpoint_schedule.PIN: plan[-1][checkpoint_schedule.PIN]} if schedule else {}),
                **solver_controls,
                **({"bdf_initial_step_s": float(bdf_initial_step_s)} if bdf_initial_step_s is not None else {}),
                **bdf_controls,
                model_check=model_check,
                quality_checks=checks,
                quality_checks_sha256=checks_digest(checks) if checks else None,
                **reference_info,
                model_inspection=report.get("model"),
                checkpoints=[],
                resource_limits=resource_limits,
                solver_backend=solver_backend,
                solver_backend_requested=requested_solver_backend,
                solver_routes_version=2,
                solver_routes_sha256=(
                    report.get("solver_backend_routes", {}).get("sha256")
                    if solver_backend == "cudss" and not studies else None
                ),
                solver_backend_reason=report.get("solver_backend_reason"),
                preflight=report,
                timeout_sec=timeout,
            ),
        )


def submit_solve(
    source_model: str,
    output_model: str,
    study_tags: list[str] | None = None,
    solver_tag: str | None = None,
    time_points_s: list[StrictFloat] | None = None,
    checkpoint_every: StrictInt | None = None,
    stationary_batches: list[StrictInt] | None = None,
    timeout_sec: float | None = None,
    skip_repeated_bdf_init: bool = True,
    transient_mode: Literal["restart", "replay"] = "restart",
    bdf_steps_per_interval: int | None = None,
    expected_source_sha256: str | None = None,
    min_free_disk_bytes: int | None = None,
    min_available_memory_bytes: int | None = None,
    preflight_only: bool = False,
    memory_profile: dict[str, Any] | None = None,
    license_check: Literal["off", "entitlement", "checkout"] = "off",
    license_products: list[str] | None = None,
    bdf_restart_refinement: int | None = None,
    bdf_restart_window_s: float | None = None,
    model_check: Literal["off", "structure", "physics"] = "off",
    quality_checks: list[dict[str, Any]] | None = None,
    reference_job_id: str | None = None,
    bdf_restart_candidates: list[dict[str, Any]] | None = None,
    bdf_fixed_step_s: StrictFloat | None = None,
    solver_backend: Literal["cpu", "cudss", "auto"] = "cpu",
    min_free_gpu_memory_bytes: StrictInt | None = None,
    gpu_memory_profile: dict[str, Any] | None = None,
    bdf_initial_step_s: StrictFloat | None = None,
    reference_mode: Literal["segmentation", "backend"] = "segmentation",
    bdf_relative_tolerance: StrictFloat | None = None,
    solver_cores: StrictInt | None = None,
    checkpoint_times_s: list[StrictFloat] | None = None,
    bdf_segregated_tolerance_factor: StrictFloat | None = None,
    bdf_segregated_jacobian_update: bdf_tolerance.JacobianUpdate | None = None,
    restart_probe_fields: list[str] | None = None,
    bdf_startup_sampling: dict[str, Any] | None = None,
    bdf_fixed_order: StrictInt | None = None,
    restart_field_limits: dict[str, Any] | None = None,
    restart_history_field: str | None = None,
    gpu_ids: list[StrictInt] | None = None,
    use_multiple_gpus: StrictBool | None = None,
    hybrid_compute: StrictBool | None = None,
    hybrid_memory_mode: Literal["auto", "always", "never"] | None = None,
    gpu_memory_fraction: StrictFloat | None = None,
    precision: Literal["double"] | None = None,
) -> Job:
    """Queue existing studies in order, then optional existing solver. Use a new output MPH.
    The source is hashed before queuing and checked again by the worker. Optionally pass
    expected_source_sha256 from inspect_model to pin the previously inspected version.
    Set preflight_only=True to validate the plan, digest and available disk/RAM without
    creating a job. Check preflight.ready. Byte thresholds are rechecked before each stage.
    For fixed BDF, bdf_startup_sampling={"steps": N, "after_s": [t1,t2]} saves every
    step in each startup window. Use identical settings on the continuous reference.
    after_s is required on single solves and defaults to the original boundaries on
    segmented solves. Existing outputs, checkpoints and interval factors are preserved.
    This changes which saved frame is checked as the first new frame after restart.
    For fixed BDF1 restarts with skip_repeated_bdf_init, restart_history_field such as
    duct.spf.dt2Inv_u transfers the dynamic subgrid time scale on the shared frame.
    This requires an unlocked fluid expression and adds a mandatory zero value-jump limit.
    Include this field in any explicit probe list. This does not restore higher-order BDF history.
    For real transient restarts, restart_probe_fields requests 1 to 8 qualified DOF names.
    Compare the copied seed with the new first frame in restart_field_diagnostics on
    each checkpoint or rejected trial. Requires matching real fields and time derivatives.
    Probes alone are diagnostic. Optional restart_field_limits gates the shared frame,
    e.g. {"duct.u":{"value":{"max_abs_jump":1e-8},"derivative":{"rms_jump":1e-6}}}.
    max_abs_jump_from_zero checks only DOFs exactly zero in that seed quantity.
    Check seed_zero_dofs for coverage. A field without seed zeros has zero such jump.
    Omit restart_probe_fields to infer names from these limits. All bounds are
    absolute in the solver vector's units. A failure stops all candidate trials
    and prevents checkpoint acceptance even without scalar quality_checks.
    Optional solver_cores pins the CPU count for each solver JVM on either backend.
    COMSOL must confirm the same count in its log. Match this setting across comparisons.
    solver_backend defaults to cpu. cudss requires CUDA and a selected Direct solver.
    Explicit GPU controls require cudss. gpu_ids indexes visible devices. A list of
    two or more selects multi-GPU, or use_multiple_gpus=True enables all visible GPUs.
    hybrid_compute enables CPU+GPU compute. gpu_memory_fraction in (0,1] controls
    auto hybrid_memory_mode, not allocation or utilization. Precision remains double.
    auto may fall back to CPU before dispatch. Use model_check='structure' to check the
    model's Direct solver during preflight. Inspect solver_backend_routes for direct,
    iterative and unresolved references. Only Direct nodes use cuDSS in mixed models.
    The selected backend and GPU solver assignments are checked on restarts.
    Set min_free_gpu_memory_bytes to require measured free CUDA memory. gpu_memory_profile
    takes samples of {gpu_peak_bytes, dofs}, optional target_dofs, safety_factor and exponent.
    Optional gpu_memory_profile.calibration='direct_3d' reports an advisory growth scenario.
    A shortfall blocks cudss. auto can choose CPU only before the job is created.
    model_check='structure' opens the MPH read-only and checks studies, solver and mesh status.
    'physics' also checks active inlet, outlet and wall selections. Both start a local JVM.
    Optional quality_checks evaluate real scalar expressions before accepting each solver checkpoint
    (last study for study-only jobs). Provide name, expression, optional unit, min, max, max_abs_step,
    max_seam_gap (real transient restart only). Default method EvalGlobal. Av/Int/Max/Min on Line,
    Surface or Volume require component and named selection, with optional reference_selection to subtract.
    Compare segmented restarts with a successful continuous job via reference_job_id. Use identical
    input, solver, full time grid, base step controls and metric definitions. Add max_abs_error and
    optionally max_first_new_error to the desired metrics. Both limits are in the metric's units.
    reference_mode='segmentation' requires the same backend. Use 'backend' for a single
    continuous CPU vs cuDSS comparison with max_abs_error. Choose cpu or cudss, no auto.
    Requires matching active Direct routes and a native cuDSS log on the GPU side.
    Optional memory_profile uses samples of {dofs, peak_bytes}, target_dofs and safety_factor.
    Set memory_profile.calibration='direct_3d' for an advisory fixed-cost plus DOFs^(4/3)
    scenario and repeat scatter on comparable 3D direct solves. Admission is unchanged.
    For calibration='transient', add accepted_steps and stored_solutions to each sample.
    Supply target_dofs matching every sample, target_steps and target_stored_solutions.
    Measure all four surrounding combinations. Interpolation is advisory only. These
    counts describe the workload and do not change time stepping or saved outputs.
    license_check='entitlement' tests file/products coverage, 'checkout' briefly acquires a
    license in a separate JVM. Both start COMSOL even for a preview. Default 'off' skips it.
    license_products lists additional required feature codes. No licenses are reserved.
    For a Time solver pass absolute time_points_s. Use checkpoint_every (default 20 output
    intervals) or a nonempty checkpoint_times_s list of strictly increasing internal
    members of time_points_s. Omit both endpoints. The final time is always saved.
    Restart and replay support either schedule. A resume keeps the original boundaries.
    For a segregated Stationary solver pass stationary_batches as positive iteration counts.
    With at least two batches, quality_checks[].max_batch_change compares the last two
    single-frame values in the metric's units. Intermediate changes are reported, only
    the final change is gated. This checks selected outputs, not residual convergence.
    Default restart warm-starts each segment and returns the last segment. Timeout is per invocation.
    Optional bdf_segregated_tolerance_factor sets the positive ntolfact multiplier on
    a single active Segregated group using tolerance termination. Requires implicit
    BDF and time_points_s. Check support with model_check="structure". Omit to retain
    the model setting. Pin the same value on any matching continuous reference.
    Optional bdf_segregated_jacobian_update pins subjtech on every active SegregatedStep
    of one active Segregated group with constant damping or backtracking. Select
    minimal, once, onfirst or onevery. Omit this setting to
    preserve individual model settings. Resume inherits this value. Match the reference.
    For transient BDF, bdf_relative_tolerance sets the Time solver relative tolerance
    (strictly between 0 and 1) for every stage. Omit to retain the model setting.
    It is pinned on resume and must match across references and step comparisons.
    For free BDF with automatic steps, set bdf_steps_per_interval to bound the adaptive step
    by the smallest output interval divided by this value. Apply it to the continuous control too.
    With that cap, bdf_initial_step_s pins the base first-step request in seconds to a
    positive value up to the cap. Otherwise use the smaller of total duration/1000 and
    the cap. Match the effective base first step when binding a continuous reference.
    Alternatively bdf_fixed_step_s requests a full fixed first step in seconds.
    bdf_fixed_order defaults to 2. Set it to 1 for first-order backward Euler throughout.
    Match the order on the continuous reference. Resume keeps the submitted order.
    Requires aligned time_points_s and an initially automatic free BDF solver.
    Fixed replay recomputes each exact prefix. expected_steps includes all prefixes once.
    max_steps_with_retries includes all configured fixed-step initialization trials.
    A matching continuous reference can gate each prefix including its first new frame.
    No adaptive caps/refinement. Verify every logged step before accepting each stage.
    For segmented restart with that cap H, bdf_restart_refinement=F (integer >=2) limits the
    maximum step to H/F for H seconds after each checkpoint, then restores H. Optionally set
    bdf_restart_window_s to a fixed duration in seconds from H/F through the first output interval.
    This rebuilds history locally from the last saved frame and leaves the first segment unchanged.
    Instead, bdf_restart_candidates accepts 1-6 ordered trial settings.
    Use {refinement, window_s} for step control. A positive restart_variables_timestep_s
    alone or alongside those settings temporarily overrides the Variables initialization
    timestep in seconds. This does not change the BDF initial step or cap.
    Alternatively use restart_variables_interval_factor times the original gap
    before inserting startup samples. To apply different factors at different
    boundaries use restart_variables_interval_factors, one positive number per
    pending restart in order. Preview candidates are resolved to seconds.
    To vary trial counts and search policies, supply only [{by_restart: [list1, list2, ...]}]
    with one candidate list per pending restart. Inside each list, use a single interval
    factor or seconds, never an array of factors or another by_restart.
    Optional first_interval_factor and second_interval_factor cap the remainder of
    interval one and interval two at H/factor, respectively. Use 1 < factor <= refinement.
    Optional restart_initial_step_s requests a positive first step up to H/refinement
    for that trial only. The continuous reference and initial_step_s remain unchanged.
    By default each restart stops at the first pass. Requires a continuous
    reference_job_id, max_first_new_error, max_abs_error and either bdf_steps_per_interval
    or bdf_fixed_step_s. Fixed-step trials accept a Variables time in seconds or
    an interval factor alone. Each trial must pass the original fixed-step log checks.
    After two or more Variables-only candidates, optionally append
    {bisect_first_new_error: metric_name, max_trials: N} to try up to N extra midpoint
    solves between opposite signs of that metric's first new error (six total).
    Or use {interpolate_first_new_error: metric_name, max_trials: N} to rank sign
    changes by both positive limits and try guarded secant steps. N is 1 to 4.
    Each prediction is solved and checked. Stop at the first pass.
    Alternatively append {minimize_restart_error: metric_name, max_trials: N} to compare all
    specified Variables trials and up to N extra midpoints, six solves total. N can be zero.
    Among passes choose the smallest worst fraction of the two positive limits, then
    smaller peak, smaller first error and earlier trial. Check accepted_trial for the winner.
    Only new-frame reference mismatches are retryable. Each solve uses the same checkpoint.
    Replay reruns cumulative prefixes from the original input, costs extra computation
    and returns the full final series. With bdf_steps_per_interval it can compare every
    saved frame to a continuous reference, including any extra frames past a target.
    Omit that option to retain the model's own BDF limits without a reference.
    Seeded BDF segments skip repeated backward Euler initialization by default. Set
    skip_repeated_bdf_init=False if the model requires consistency enforcement on restart or events.
    """
    options = dict(
        gpu_ids=gpu_ids, use_multiple_gpus=use_multiple_gpus, hybrid_compute=hybrid_compute,
        hybrid_memory_mode=hybrid_memory_mode, gpu_memory_fraction=gpu_memory_fraction, precision=precision,
    )
    return run_guarded(
        "submit_solve",
        _submit,
        source_model,
        output_model,
        [] if study_tags is None else study_tags,
        solver_tag,
        time_points_s,
        checkpoint_every,
        stationary_batches,
        timeout_sec,
        skip_repeated_bdf_init,
        transient_mode,
        bdf_steps_per_interval,
        expected_source_sha256,
        dict(
            min_free_disk_bytes=min_free_disk_bytes,
            **({core_control.KEY: solver_cores} if solver_cores is not None else {}),
            **({cudss_options.KEY: options} if any(v is not None for v in options.values()) else {}),
            min_available_memory_bytes=min_available_memory_bytes,
            min_free_gpu_memory_bytes=min_free_gpu_memory_bytes,
            gpu_memory_profile=gpu_memory_profile,
            memory_profile=memory_profile, license_check=license_check, license_products=license_products,
        ),
        preflight_only,
        bdf_restart_refinement,
        bdf_restart_window_s,
        model_check,
        quality_checks,
        reference_job_id,
        bdf_restart_candidates,
        bdf_fixed_step_s,
        solver_backend,
        bdf_initial_step_s,
        reference_mode,
        bdf_relative_tolerance,
        checkpoint_times_s,
        bdf_segregated_tolerance_factor,
        bdf_segregated_jacobian_update,
        restart_probe_fields,
        bdf_startup_sampling,
        bdf_fixed_order,
        restart_field_limits,
        restart_history_field,
    )


def _verify_bdf_initial(j: Job) -> None:
    """Do not silently drop an explicit base first step on resume or publication."""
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
            type(count) is not int or count < 1
            or any(type(stage.get(k)) is not float or stage[k] != requested
                   for k in ("bdf_initial_step_s", "initial_step_s"))
            or type(cap) is not float or not requested <= cap < math.inf
            or not start < start + requested < math.inf
            or "bdf_fixed_step_s" in stage
        ):
            raise ModelValidationError("Inconsistent BDF initial step in solve plan")
        if i < len(j["checkpoints"]):
            cp = j["checkpoints"][i]
            if any(type(cp.get(k)) is not type(stage[k]) or cp[k] != stage[k] for k in _ADAPTIVE_LIMITS):
                raise ModelValidationError("Checkpoint BDF step settings differ from the solve plan")
    if origin is None:
        raise ModelValidationError("BDF initial step without a time solver")


def verify_accepted_results(j: Job) -> None:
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
    if any({"timeline", "left_gap", "right_gap", restart_variables.KEY}.intersection(s) for s in j["plan"]):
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
            if not isinstance(choice, dict) or not choice or not set(choice).issubset(adaptive_restart.RESTART_FIELDS):
                raise ModelValidationError("Invalid fields in saved restart candidate")
            if restart_variables.KEY in choice and (
                type(choice[restart_variables.KEY]) is not float
                or not 0 < choice[restart_variables.KEY] < math.inf
                or not stage.get("seed") or stage.get("transient_mode") != "restart"
                or not ("max_step_s" in stage or "bdf_fixed_step_s" in stage) or not j.get("reference_job_id")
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
    for number, (stage, cp) in enumerate(zip(j["plan"], j["checkpoints"], strict=False), start=1):
        if ("solver_routes_version" in j or "index" in cp) and (
            type(cp.get("index")) is not int or cp["index"] != number
        ):
            raise ModelValidationError(f"Invalid checkpoint index at stage {number}")
        if "seed_tag" in cp and (
            stage.get("seed") is not True or not isinstance(cp["seed_tag"], str)
            or not re.fullmatch(r"hdseed[0-9a-f]{32}", cp["seed_tag"])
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
        verify_routes(cp, required="solver_routes_version" in j)
        check_assignment(j, stage, cp.get("solver_backend_routes"), previous_solver)
        previous_solver = cp if "solver" in stage else None
        if "solver_routes_version" in j and "iterations" in stage and (
            type(cp.get("iterations")) is not int or cp["iterations"] != stage["iterations"]
        ):
            raise ModelValidationError("Stationary batch iteration settings differ from the solve plan")
        count = cp.get("solver_backend_direct_nodes")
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
        if "bdf_fixed_step_s" in stage or "bdf_fixed_step_s" in cp:
            if (
                cp.get("fixed_step_verified") is not True
                or cp.get("bdf_fixed_step_s") != stage.get("bdf_fixed_step_s")
                or cp.get("logged_steps") != fixed_bdf.stage_steps(stage, origin)
            ):
                raise ModelValidationError("Missing or inconsistent fixed BDF verification")
    bound = (
        j.get("reference_job_id") or j.get("reference")
        or any("acceptance_sha256" in cp for cp in j["checkpoints"])
        or any("max_abs_error" in c for c in checks or ())
    )
    if bound and (
        not checks or not j.get("reference_job_id") or not isinstance(j.get("reference"), dict)
        or j["reference"].get("job_id") != j["reference_job_id"]
    ):
        raise ModelValidationError("Missing continuous reference binding or acceptance checks")
    if not checks:
        return
    previous = {}
    for index, cp in enumerate(j["checkpoints"]):
        if "solver" not in j["plan"][index] and index != len(j["plan"]) - 1:
            continue
        if j.get("reference_job_id") and (
            not j.get("reference") or cp.get("acceptance_sha256") != reference_run.acceptance_digest(j, cp)
        ):
            raise ModelValidationError(f"Reference evidence changed for stage {index + 1}")
        stage = j["plan"][index]
        seeded_time = stage.get("seed") and "times" in stage
        if not j.get("reference_job_id") and (pin is not None or "quality_sha256" in cp):
            if cp.get("quality_sha256") != reference_run.acceptance_digest(j, cp):
                raise ModelValidationError(f"Quality evidence changed for stage {index + 1}")
        report = cp.get("quality")
        items = report.get("checks") if isinstance(report, dict) else None
        if (
            not isinstance(items, list) or report.get("passed") is not True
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
                not check or item.get("passed") is not True or item.get("failures") != []
                or item.get("unit") != check.get("unit")
                or type(item.get("frames")) is not int or item["frames"] < 1
                or type(item.get("finite_frames")) is not int
                or item.get("finite_frames") != item["frames"]
                or cp.get("saved_frames", item["frames"]) != item["frames"]
                or (seeded_time and name not in previous)
                or not consistent_summary(check, item, previous.get(name) if seeded_time else None)
                or not stationary.consistent(
                    check, item, previous.get(name) if "iterations" in stage and stage.get("seed") else None,
                    final=index == len(j["plan"]) - 1,
                )
            ):
                raise ModelValidationError(f"Invalid quality evidence for stage {index + 1}")
        previous = {item["name"]: item for item in items}


def _resume(
    d: Path, j: Job, timeout_sec: float | None, bdf_steps_per_interval: int | None,
    preflight_only: bool, bdf_restart_refinement: int | None = None,
    bdf_restart_window_s: float | None = None,
    bdf_restart_candidates: list[dict] | None = None,
    remaining_stationary_batches: list[int] | None = None,
    continue_restart_trials: bool = False,
    extend_restart_search: dict | None = None,
) -> Job:
    if j["state"] not in RESUMABLE:
        raise ValueError("Only stopped, incomplete jobs can resume")
    if type(continue_restart_trials) is not bool:
        raise ValueError("continue_restart_trials must be a boolean")
    if continue_restart_trials and extend_restart_search is not None:
        raise ValueError("Choose continue_restart_trials or extend_restart_search")
    reuse = continue_restart_trials or extend_restart_search is not None
    if reuse and any(x is not None for x in (
        bdf_steps_per_interval, bdf_restart_refinement, bdf_restart_window_s,
        bdf_restart_candidates, remaining_stationary_batches,
    )):
        raise ValueError("Trial reuse cannot be combined with changes to solver settings or candidates")
    verify_accepted_results(j)
    verify_restart_logs(d, j)
    dest = Path(j["output_model"])
    n = len(j["checkpoints"])
    recovery = _recovery(j)
    publish_only = recovery["publish_only"]
    if reuse and publish_only:
        raise ValueError("Trial reuse requires an unfinished restart stage")
    if publish_only:
        verify_reference_publication(d, j)
    if j.get("reference_mode") == "backend" and any(x is not None for x in (
        bdf_steps_per_interval, bdf_restart_refinement, bdf_restart_window_s, bdf_restart_candidates,
    )):
        raise ValueError("Backend comparison must keep the continuous reference step controls")
    if dest.is_symlink() or (dest.exists() and not publish_only):
        raise FileExistsError("Destination already exists; refusing overwrite")
    if timeout_sec is not None and (
        isinstance(timeout_sec, bool) or not math.isfinite(timeout_sec) or timeout_sec <= 0
    ):
        raise ValueError("timeout_sec must be positive and finite")
    if publish_only and any(
        x is not None for x in (
            timeout_sec, bdf_steps_per_interval, bdf_restart_refinement, bdf_restart_window_s,
            bdf_restart_candidates, remaining_stationary_batches,
        )
    ):
        raise ValueError("All stages are complete. Resume publication without solver options")
    # Reject stale inputs before replacing the previous attempt, then recheck in
    # the worker after queueing. Replay reads a different input from the last checkpoint.
    src = Path(recovery["input_model"])
    already_published = publish_only and dest.exists()
    if already_published:
        verify = {dest: j["checkpoints"][-1]["sha256"]}
    else:
        verify = {src: recovery["input_sha256"]}
        if n:
            cp = j["checkpoints"][-1]
            verify[Path(cp["path"])] = cp["sha256"]
    for path, expected in verify.items():
        if not path.is_file():
            raise FileNotFoundError(f"Recovery file missing or inaccessible: {path}")
        if expected and compute_file_hash(path) != expected:
            raise ModelValidationError("Input, checkpoint or output changed")

    final = j["plan"][-1]
    j["previous_attempt"] = {
        k: j.get(k) for k in (
            "attempt", "state", "stage_index", "timeout_sec", "job_error_code",
            "job_diagnosis", "solver_log",
            "mcp_version", "mcp_source_sha256", "worker_version", "worker_version_match",
            "failed_quality", "failed_restart_trials", "pending_restart_trials", "restart_trial_resume",
            "restart_trial_evidence_version", "restart_trial_evidence_sha256",
        )
    }
    j["previous_attempt"]["bdf_steps_per_interval"] = final.get("bdf_steps_per_interval")
    j["previous_attempt"].update({k: final[k] for k in _RESTART_OPTIONS if k in final})
    j["previous_attempt"].update(stationary.preview(j["plan"], n))
    if remaining_stationary_batches is not None:
        if "iterations" not in final or any(x is not None for x in (
            bdf_steps_per_interval, bdf_restart_refinement, bdf_restart_window_s, bdf_restart_candidates,
        )):
            raise ValueError("remaining_stationary_batches requires an unfinished stationary batch plan")
        first = next(i for i, s in enumerate(j["plan"]) if "iterations" in s)
        j["plan"][max(n, first):] = stationary.batches(
            remaining_stationary_batches, final["solver"], j.get("solver_backend", "cpu"), seeded=n > first,
        )
        for stage in j["plan"][max(n, first):]:
            stage.update({k: j[k] for k in (core_control.KEY, cudss_options.KEY) if k in j})
        stationary.validate(j["plan"], j.get("quality_checks") or [])
        final = j["plan"][-1]
    if timeout_sec is not None:
        j["timeout_sec"] = timeout_sec
    if bdf_steps_per_interval is not None:
        if "bdf_fixed_step_s" in final:
            raise ValueError("Resume must retain the original fixed BDF step")
        next_stage = j["plan"][n]
        if "times" not in next_stage or next_stage.get("transient_mode", "restart") != "restart":
            raise ValueError("Tighter BDF steps require an unfinished restart time segment")
        timeline = [s["times"] for s in j["plan"] if "times" in s]
        times = [timeline[0][0]] + [t for part in timeline for t in part[1:]]
        limits = _bdf_limits(times, bdf_steps_per_interval, j.get("bdf_initial_step_s"))
        if limits["max_step_s"] >= next_stage.get("max_step_s", math.inf):
            raise ValueError("Recovery must decrease the previous maximum step")
        if "max_step_s" not in next_stage:
            # An unbounded job may still have limits set by the model author.
            next_stage["require_auto_steps"] = True
        for stage in j["plan"][n:]:
            stage.update(limits)
    if not publish_only:
        pending = j["plan"][n:]
        if bdf_restart_candidates is not None:
            adaptive_restart.configure_candidates(
                pending, j.get("quality_checks", []), bdf_restart_candidates,
                factor=bdf_restart_refinement, window=bdf_restart_window_s,
            )
        elif bdf_restart_refinement is not None or bdf_restart_window_s is not None:
            for stage in pending:
                adaptive_restart.clear_candidates(stage)
            adaptive_restart.refine_restarts(
                pending,
                final.get("bdf_restart_refinement") if bdf_restart_refinement is None else bdf_restart_refinement,
                final.get("bdf_restart_window_s") if bdf_restart_window_s is None else bdf_restart_window_s,
            )
        elif bdf_steps_per_interval is not None:
            for stage in pending:
                adaptive_restart.refine_restarts(
                    [stage], stage.get("bdf_restart_refinement"), stage.get("bdf_restart_window_s")
                )
        if blocked := preflight.version_block(preflight_only, job_id=d.name, recovery=recovery):
            return blocked

    if not reuse:
        trial_resume.clear(j)
    if already_published:
        report = {"ready": True, "already_published": True, "blockers": [], "warnings": []}
    else:
        if not publish_only:
            reference = load_reference(j)
            if reuse:
                j["restart_trial_resume"] = trial_resume.prepare(d, j, reference, extension=extend_restart_search)
        report = preflight.check_resources(
            src, dest, d, publish_only=publish_only,
            solver_backend=j.get("solver_backend", "cpu"), **j.get("resource_limits", {})
        )
        if not publish_only and j.get("model_check", "off") != "off":
            model_guard.inspect(
                report, src, recovery["input_sha256"], j["plan"][n:], j["model_check"],
                j.get("quality_checks", []), j.get("timeout_sec"),
                require_direct=j.get("reference_mode") == "backend",
            )
            j["model_inspection"] = report.get("model")
            if report["ready"] and j.get("reference_mode") == "backend":
                backend_reference.check_routes(j["reference"], report.get("solver_backend_routes"))
            if report["ready"] and "solver" in j["plan"][n]:
                prior = j["checkpoints"][-1] if n and "solver" in j["plan"][n - 1] else None
                check_assignment(j, j["plan"][n], report.get("solver_backend_routes"), prior)
    if not report["ready"] and not preflight_only:
        return _resource_error(report, job_id=d.name)
    j["preflight"] = report
    if preflight_only:
        return {
            "preflight_only": True, "job_id": d.name, "recovery": recovery,
            "mcp_version": identity.SERVER_VERSION,
            **({checkpoint_schedule.KEY: j[checkpoint_schedule.KEY]} if checkpoint_schedule.KEY in j else {}),
            **({restart_fields.KEY: j[restart_fields.KEY]} if restart_fields.KEY in j else {}),
            **({restart_fields.LIMITS: j[restart_fields.LIMITS]} if restart_fields.LIMITS in j else {}),
            **({restart_history.KEY: j[restart_history.KEY]} if restart_history.KEY in j else {}),
            **{k: j[k] for k in (startup_sampling.KEY, startup_sampling.SUMMARY) if k in j},
            **restart_preview(j["plan"], n, j.get("restart_trial_resume")),
            **fixed_bdf.step_budget(j["plan"], n, j.get("restart_trial_resume", {}).get("completed_trials", 0)),
            **stationary.preview(j["plan"], n),
            **({"reference": j["reference"]} if "reference" in j else {}),
            **({"reference_mode": j["reference_mode"]} if "reference_mode" in j else {}),
            "preflight": j["preflight"], "timeout_sec": j["timeout_sec"],
            "bdf_steps_per_interval": final.get("bdf_steps_per_interval"),
            "bdf_fixed_step_s": final.get("bdf_fixed_step_s"),
            **{k: final[k] for k in (
                "initial_step_s", "bdf_initial_step_s", fixed_bdf.ORDER, *bdf_tolerance.KEYS, core_control.KEY,
                cudss_options.KEY,
            ) if k in final},
            "solver_backend": j.get("solver_backend", "cpu"),
            "bdf_restart_refinement": final.get("bdf_restart_refinement"),
            "bdf_restart_window_s": final.get("bdf_restart_window_s"),
            "max_step_s": final.get("max_step_s"),
        }
    return launch(d, j)


def _action(job_id: str, action: str, *options: Any) -> Job:
    d = directory(job_id)
    with control(d):
        j = current(d)
        if action == "resume":
            return _resume(d, j, *options)
        if action == "cancel" and j["state"] in ("queued", "running"):
            write(d, j, state="cancelling")
        return summary(d, j)


def get_job_status(job_id: str) -> Job:
    """Return job state, checkpoint and progress. SUCCESS describes the RPC only.
    Check state and job_error_code for the worker outcome.
    recovery.restart_trials summarizes the current stage. If its budget ran out,
    preview one of recovery.restart_search_extensions with resume_job. Hints alone
    do not verify the logs, reference or resources. latest_checkpoint is a snapshot.
    Use list_checkpoints(verify_restart_fields=True) to verify recorded seam measurements.
    checkpoint_memory is the maximum measured Java process peak across committed
    checkpoints. Check all_stages_measured before comparing complete jobs.
    """
    return run_guarded("get_job_status", _action, job_id, "status")


def _page(
    records, total: int, offset: int, *, verify_page: Callable[[int], None] | None = None, **fields: Any,
) -> Job:
    """Pack whole records in source order, including unreadable job slots."""
    result = dict(status="SUCCESS", total=total, offset=offset, returned=0, next_offset=None, **fields)
    # Use upper bounds for cursor widths and reserve a comma and space per record.
    used = measure_json_bytes(dict(result, returned=total, next_offset=total))
    for key, row in records:
        used += measure_json_bytes(row) + 2
        if used > MAX_MCP_PAYLOAD_BYTES and result["returned"]:
            break
        result[key].append(row)
        result["returned"] += 1
        if used > MAX_MCP_PAYLOAD_BYTES:
            break
    end = offset + result["returned"]
    result["next_offset"] = end if end < total else None
    if verify_page is not None:
        # Verify exactly the packed records before caching any oversize response.
        verify_page(end)
    if measure_json_bytes(result) > MAX_MCP_PAYLOAD_BYTES:
        # A single record cannot fit. Never present a shortened path/hash as authoritative.
        full = response_chunks.keep(result)
        if not full["available"]:
            raise ValueError("Single record exceeds response cache capacity")
        result[key] = [{k: row[k] for k in ("index", "job_id") if k in row}]
        result.update(_full_response=full, _truncated=True, _truncated_fields=[key])
    return result


def list_checkpoints(
    job_id: str, offset: StrictInt = 0, limit: StrictInt = 20, verify_restart_fields: StrictBool = False,
) -> Job:
    """List committed checkpoints, hashes and endpoints. Optional logged_steps counts
    numbered time steps in a recognized solver log, separately from saved_frames.
    By default these are snapshots. For jobs with restart probes, set verify_restart_fields
    to recheck the plan and accepted seam measurements on this page against the solver logs.
    This works without scalar quality checks. Unseeded stages have no seam to verify.
    Follow next_offset until null. Fetch _full_response for an oversized single record.
    """

    def page() -> Job:
        if type(limit) is not int or type(offset) is not int or not 1 <= limit <= 50 or offset < 0:
            raise ValueError("limit must be 1..50 and offset nonnegative")
        if type(verify_restart_fields) is not bool:
            raise ValueError("verify_restart_fields must be a boolean")
        d = directory(job_id)
        with control(d):
            job = read(d)
        records = job["checkpoints"]
        if verify_restart_fields and restart_fields.KEY not in job:
            raise ValueError("No restart field probes were requested for this job")

        def verify(end: int) -> None:
            try:
                verify_accepted_results(job)
                for i in range(offset, end):
                    cp = records[i]
                    if restart_fields.KEY in cp:
                        path = checkpoint_series.accepted_log(d, cp, i + 1, job["attempt"])
                        verify_saved_log(cp, path)
            except (OSError, ValueError, TypeError, LookupError, AttributeError, ArithmeticError) as exc:
                raise ModelValidationError("Cannot verify accepted restart field diagnostics") from exc

        return _page(
            (("checkpoints", cp) for cp in records[offset : offset + limit]),
            len(records), offset, job_id=job_id, checkpoints=[],
            verify_page=verify if verify_restart_fields else None,
            **({"restart_fields_verified": True} if verify_restart_fields else {}),
        )

    return run_guarded("list_checkpoints", page)


def read_checkpoint_series(
    job_id: str, checkpoint_index: StrictInt, metric_name: str,
    offset: StrictInt = 0, limit: StrictInt = 100,
) -> Job:
    """Page an accepted transient quality metric by 1-based checkpoint index and exact name.

    offset is zero-based, limit is 1..256. Follow next_offset until null. Rows contain
    1-based local frame and global_frame, requested time_s and value. Reference-checked
    metrics include reference_value and signed_error (value minus reference). Verifies
    the entire saved series on each call without loading an MPH. Requires a series digest.
    """

    def page() -> Job:
        if type(checkpoint_index) is not int or checkpoint_index < 1:
            raise ValueError("checkpoint_index must be a positive integer")
        if type(limit) is not int or type(offset) is not int or not 1 <= limit <= 256 or offset < 0:
            raise ValueError("limit must be 1..256 and offset nonnegative")
        if not isinstance(metric_name, str) or not metric_name.strip():
            raise ValueError("Specify the exact name of a quality check")
        d = directory(job_id)
        try:
            # Release the job lock before streaming logs or taking a reference job lock.
            with control(d):
                job = read(d)
            verify_accepted_results(job)
            if checkpoint_index > len(job["checkpoints"]):
                return format_error(ERR_INVALID_PARAMETER, "Unknown or uncommitted checkpoint")
            if "times" not in job["plan"][checkpoint_index - 1]:
                return format_error(ERR_INVALID_PARAMETER, "Select a transient solver checkpoint")
            checks = job.get("quality_checks") or []
            metric = next((i for i, c in enumerate(checks) if c["name"] == metric_name), None)
            if metric is None:
                return format_error(ERR_INVALID_PARAMETER, "Unknown quality metric for this job")
            _verify_carried_logs(d, job, through=checkpoint_index)
            info, rows, base = checkpoint_series.read_window(d, job, checkpoint_index, metric, offset, limit)
            if job.get("reference_job_id"):
                ref = load_reference(job, window=(metric_name, base + offset, limit))
                if "max_abs_error" in checks[metric]:
                    values = ref["rows"][metric_name]
                    for row, value in zip(rows, values[:len(rows)], strict=True):
                        delta = row["value"] - value
                        if not math.isfinite(delta):
                            raise ModelValidationError("Invalid signed error")
                        row.update(reference_value=value, signed_error=delta)
                    info["reference_job_id"] = ref["receipt"]["job_id"]
                    info["reference_series_sha256"] = ref["receipt"]["series_sha256"]
                    info["reference_mode"] = job.get("reference_mode", "segmentation")
                    info["reference_solver_backend"] = ref["receipt"].get("solver_backend", info["solver_backend"])
            total = job["checkpoints"][checkpoint_index - 1]["saved_frames"]
        except (OSError, ValueError, TypeError, LookupError, AttributeError, ArithmeticError) as exc:
            raise ModelValidationError("Cannot verify checkpoint data, time grid or accepted log") from exc
        return _page((("rows", row) for row in rows), total, offset, rows=[], **info)

    return run_guarded("read_checkpoint_series", page)


def read_restart_trial_series(
    job_id: str, stage_index: StrictInt, trial_index: StrictInt, metric_name: str,
    offset: StrictInt = 0, limit: StrictInt = 100,
) -> Job:
    """Inspect one rejected restart trial from the current stopped attempt, without an MPH.

    Use get_job_status.failed_restart_trials, counting stages and trials from 1.
    Requires pinned logs in the uncommitted stage and a reference-checked metric.
    A finite terminal hard-limit failure can be inspected if its quality report
    is verified, but cannot be carried into a continued search. Never use these
    measurements as accepted checkpoints or seed data.
    Follow next_offset until null. offset starts at 0, limit is 1..256. Returns
    signed errors on the saved grid. For verified fixed BDF, solver_step is local
    to the stage and bdf_order is null at shared step zero. No interpolation.
    """

    def page() -> Job:
        if any(type(i) is not int or i < 1 for i in (stage_index, trial_index)):
            raise ValueError("stage_index and trial_index must be positive integers")
        if type(limit) is not int or type(offset) is not int or not 1 <= limit <= 256 or offset < 0:
            raise ValueError("limit must be 1..256 and offset nonnegative")
        if not isinstance(metric_name, str) or not metric_name.strip():
            raise ValueError("Specify the exact name of a reference-checked metric")
        d = directory(job_id)
        try:
            with control(d):
                job = read(d)
            trials = job.get("failed_restart_trials")
            if (
                job["state"] not in RESUMABLE or job.get("pending_restart_trials")
                or stage_index != len(job["checkpoints"]) + 1 or stage_index > len(job["plan"])
                or stage_index < 2 or not job.get("reference_job_id")
                or not trials or trial_index > len(trials)
            ):
                return format_error(ERR_INVALID_PARAMETER, "Select a recorded rejection in the stopped restart stage")
            checks = job["quality_checks"]
            metric = next((i for i, c in enumerate(checks) if c["name"] == metric_name), None)
            if metric is None or "max_abs_error" not in checks[metric]:
                return format_error(ERR_INVALID_PARAMETER, "Select a reference-checked metric")
            verify_accepted_results(job)
            verify_restart_logs(d, job)
            reference = load_reference(job, verify_solver=True)
            info, rows, total = trial_resume.rejected_window(
                d, job, reference, trial_index, metric, offset, limit,
            )
        except (OSError, ValueError, TypeError, LookupError, AttributeError, ArithmeticError, ComsolError) as exc:
            raise ModelValidationError(f"Cannot verify the rejected restart series: {exc}") from exc
        return _page((("rows", row) for row in rows), total, offset, rows=[], **info)

    return run_guarded("read_restart_trial_series", page)


def estimate_restart_timescale(
    job_id: str, checkpoint_index: StrictInt, field_names: list[str],
    timeout_sec: StrictInt | StrictFloat = 120,
) -> Job:
    """Inspect the final frame of a committed real transient MPH via read-only COMSOL.

    Supply 1 to 3 qualified DOF names for components of the same physical quantity
    with the same units, e.g. ["duct.u","duct.v","duct.w"]. Computes the unweighted
    Euclidean norm ratio ||U||/||UDot|| in seconds and their directional cosine.
    A zero norm yields no candidate. The optional restart_variables_timestep_s proposal
    is for a new reference-checked trial only. This never solves or changes a job.
    """

    def inspect() -> Job:
        if type(checkpoint_index) is not int or checkpoint_index < 1:
            raise ValueError("checkpoint_index must be a positive integer")
        if type(timeout_sec) not in (int, float) or not 0 < timeout_sec < math.inf:
            raise ValueError("timeout_sec must be positive and finite")
        restart_timescale.validate_fields(field_names)
        d = directory(job_id)
        with control(d):
            job = read(d)
        if checkpoint_index > len(job["checkpoints"]):
            raise ValueError("Unknown or uncommitted checkpoint")
        stage = job["plan"][checkpoint_index - 1]
        if "times" not in stage or stage.get("transient_mode") != "restart":
            raise ValueError("Select a transient restart checkpoint")
        if blocked := preflight.version_block(False, job_id=job_id):
            return blocked
        try:
            verify_accepted_results(job)
            _verify_carried_logs(d, job, through=checkpoint_index)
            cp = job["checkpoints"][checkpoint_index - 1]
            if job.get("quality_checks"):
                checkpoint_series.verified_values(d, job, checkpoint_index, 0, 0, 1, verify_solver=True)
            else:
                path = checkpoint_series.accepted_log(d, cp, checkpoint_index, job["attempt"])
                verify_saved_log(cp, path)
                reference_run.verify_fixed_log(stage, cp, path)
            return restart_timescale.estimate(d, job, checkpoint_index, field_names, timeout_sec)
        except (OSError, ValueError, TypeError, LookupError, AttributeError, ArithmeticError) as exc:
            raise ModelValidationError("Cannot verify the transient checkpoint for timescale inspection") from exc

    return run_guarded("estimate_restart_timescale", inspect)


def assess_time_step_convergence(
    job_ids: list[str], metric_name: str, max_abs_change: StrictFloat,
    max_first_new_change: StrictFloat | None = None,
) -> Job:
    """Compare 3..8 successful transient jobs from coarse to fine without starting COMSOL.

    Use the same input, output grid, checkpoints, solver, backend and metric. Reduce
    either fixed BDF steps or adaptive step caps with a common initial step. All saved
    frames count, including shared boundaries and replay prefixes. Signed changes are
    fine minus coarse. within_tolerance requires the final two adjacent pairs to meet
    max_abs_change and the optional limit on the first new output of each segment,
    in the metric's units. This checks sampled sensitivity, not absolute accuracy.
    """

    return run_guarded(
        "assess_time_step_convergence", _compare_jobs, job_ids, metric_name,
        max_abs_change, max_first_new_change, mode="time",
    )


def assess_mesh_convergence(
    job_ids: list[str], metric_name: str, component_tag: str, mesh_tag: str, max_abs_change: StrictFloat,
    max_first_new_change: StrictFloat | None = None, max_change_fraction_of_peak: StrictFloat | None = None,
) -> Job:
    """Check one metric across 3..8 transient jobs with increasingly fine meshes.

    Supply distinct unchanged source MPH files, the same backend, BDF settings, output grid,
    restart policy and metric. Original source files are hashed. Missing inspections open
    COMSOL read-only, without solving. Call inspect_model on each source on this connection
    first to spread that work across requests. Confirm physical settings and mesh usage.
    This checks only the reported structure and saved solver evidence.

    Test both final refinements against the absolute limit across all saved frames, optional
    first new frame limit (including the initial segment), and optional fraction of the finer
    run's absolute peak (0.01 means 1%). Fine minus coarse. For a zero peak, an enabled
    relative check requires exact agreement. Check within_tolerance separately from status.
    """
    return run_guarded(
        "assess_mesh_convergence", _compare_jobs, job_ids, metric_name, max_abs_change,
        max_first_new_change, mode="mesh", component=component_tag, mesh=mesh_tag,
        peak_limit=max_change_fraction_of_peak,
    )


def compare_solver_runs(
    left_job_id: str, right_job_id: str, metric_name: str, max_abs_error: StrictFloat,
    max_first_new_error: StrictFloat | None = None,
) -> Job:
    """Compare two successful transient jobs at identical BDF settings without starting COMSOL.

    Use one fixed BDF step or adaptive cap throughout both jobs. Match the source, time
    grid, segmentation, metric, solver routes and accepted restart controls. Supports
    repeat runs and CPU vs cuDSS with verified Direct solves.
    Signed error is right minus left. Check every saved frame, including replay prefixes
    and both copies of a seam. The optional first-new limit covers the first output after
    each segment start, including the initial segment. Limits are inclusive in metric units.
    A valid comparison can return SUCCESS with within_tolerance=false.
    """
    return run_guarded(
        "compare_solver_runs", _compare_jobs, [left_job_id, right_job_id], metric_name,
        max_abs_error, max_first_new_error, mode="repeat",
    )


def assess_solver_repeatability(
    job_ids: list[str], metric_name: str, max_abs_error: StrictFloat,
    max_first_new_error: StrictFloat | None = None,
) -> Job:
    """Measure repeatability across 2..8 completed transient jobs without solving.

    Provide at least two distinct jobs per included backend, at identical settings
    as for compare_solver_runs. At each saved frame compare the extremes on each
    backend and, if both are present, the most different CPU and cuDSS results.
    Within a group signed error is max minus min. Across groups it is cuDSS minus CPU.
    Limits apply to all pairs, including both copies of each seam and replay prefixes.
    The optional first-new limit includes the initial segment. Limits are inclusive.
    The gap between observed ranges is descriptive only. Overlap cannot waive a limit.
    Check within_tolerance separately from status.
    """
    return run_guarded(
        "assess_solver_repeatability", _compare_jobs, job_ids, metric_name,
        max_abs_error, max_first_new_error, mode="repeatability",
    )


def assess_restart_accuracy(
    job_ids: list[str], metric_name: str, max_abs_error: StrictFloat,
    max_first_new_error: StrictFloat, max_seam_gap: StrictFloat | None = None,
) -> Job:
    """Verify 1..8 successful real restart jobs against their own continuous references.

    Use identical metric definitions and output times. Breakpoints, meshes and backends
    may vary across jobs. Each pair must retain matching source and solver settings.
    All saved frames count, including both copies of each seam. first_new only considers
    frame 2 after a restart. Seam errors are the new copy minus the preceding endpoint.
    initial_peak covers the entire first segment. restarted_peak covers only new times
    after each restart, excluding the repeated seam frames.
    Limits are inclusive. Check within_tolerance, failed_job_ids and each runs entry.
    Reads accepted logs without starting COMSOL. This does not certify mesh convergence.
    """
    return run_guarded(
        "assess_restart_accuracy", _compare_jobs, job_ids, metric_name, max_abs_error,
        max_first_new_error, mode="restart", seam_limit=max_seam_gap,
    )


def _compare_jobs(
    job_ids: list[str], metric_name: str, limit: float, first_limit: float | None, *,
    mode: time_convergence.Comparison | Literal["repeatability", "restart"],
    component: str = "", mesh: str = "", peak_limit: float | None = None,
    seam_limit: float | None = None,
) -> Job:
    low, high = {"repeat": (2, 2), "repeatability": (2, 8), "restart": (1, 8)}.get(mode, (3, 8))
    if (
        not isinstance(job_ids, list) or not low <= len(job_ids) <= high
        or not all(isinstance(jid, str) for jid in job_ids)
        or len(set(job_ids)) != len(job_ids)
    ):
        raise ValueError({
            "repeat": "Provide two distinct job IDs",
            "repeatability": "Provide 2..8 distinct job IDs with at least two per backend",
            "restart": "Provide 1..8 distinct restart job IDs",
        }.get(mode, "Provide 3..8 distinct job IDs from coarse to fine"))
    if not isinstance(metric_name, str) or not metric_name.strip():
        raise ValueError("Specify the exact name of a quality check")
    limits = [limit]
    if first_limit is not None or mode == "restart":
        limits.append(first_limit)
    if seam_limit is not None:
        limits.append(seam_limit)
    if mode == "mesh":
        if any(not isinstance(tag, str) or not re.fullmatch(r"[A-Za-z][A-Za-z0-9_]{0,63}", tag)
               for tag in (component, mesh)):
            raise ValueError("Specify valid component and mesh tags")
        if peak_limit is not None:
            limits.append(peak_limit)
    if any(type(x) not in (int, float) or not 0 <= x < math.inf for x in limits):
        raise ValueError("Comparison limits must be finite nonnegative numbers")
    directories = [directory(jid) for jid in job_ids]
    levels = []
    snapshots = []
    legacy_sources = {}
    try:
        for d in directories:
            with control(d):
                job = read(d)
            verify_accepted_results(job)
            checks = job.get("quality_checks") or []
            metric = next((i for i, check in enumerate(checks) if check["name"] == metric_name), None)
            if metric is None:
                return format_error(ERR_INVALID_PARAMETER, "Unknown metric for one or more jobs")
            _verify_carried_logs(d, job)
            if mode == "restart":
                snapshots.append((d, job, metric))
            else:
                levels.append(time_convergence.level(d, job, metric))
            if mode != "mesh":
                _verify_legacy_source(job, legacy_sources)
            if mode != "restart" and job.get("reference_job_id"):
                load_reference(job, window=(metric_name, 0, 1))
        if mode == "restart":
            tolerances = dict(max_abs_error=limit, max_first_new_error=first_limit, max_seam_gap=seam_limit)
            return restart_accuracy.assess(snapshots, metric_name, tolerances, load_reference)
        if mode == "repeat":
            return run_comparison.compare(levels[0], levels[1], limit, first_limit)
        if mode == "repeatability":
            backends = [level.job["solver_backend"] for level in levels]
            if any(backends.count(name) < 2 for name in set(backends)):
                return format_error(ERR_INVALID_PARAMETER, "Provide at least two jobs per included backend")
            return run_comparison.repeatability(levels, limit, first_limit)
        if mode == "mesh":
            if blocked := preflight.version_block(False):
                return blocked
            return mesh_convergence.assess(levels, component, mesh, limit, first_limit, peak_limit)
        return time_convergence.assess(levels, limit, first_limit)
    except (OSError, ValueError, TypeError, LookupError, AttributeError, ArithmeticError) as exc:
        raise ModelValidationError("Cannot verify BDF settings or accepted data") from exc


def cancel_job(job_id: str) -> Job:
    """Request cancellation of this job only. Poll until cancelled. Final publication is not cancellable."""
    return run_guarded("cancel_job", _action, job_id, "cancel")


def resume_job(
    job_id: str,
    timeout_sec: float | None = None,
    bdf_steps_per_interval: int | None = None,
    preflight_only: bool = False,
    bdf_restart_refinement: int | None = None,
    bdf_restart_window_s: float | None = None,
    bdf_restart_candidates: list[dict[str, Any]] | None = None,
    remaining_stationary_batches: list[StrictInt] | None = None,
    continue_restart_trials: StrictBool = False,
    extend_restart_search: dict[str, Any] | None = None,
) -> Job:
    """Resume from the first unfinished stage. Omitted options retain the previous settings.
    Set preflight_only=True to verify hashes and preview recovery without submitting.
    Optionally change the per-invocation timeout or tighten the BDF step cap for remaining
    restart segments only. No automatic solver changes. Completed stages are never rerun.
    Set bdf_restart_refinement to an integer >=2 to refine just the start of pending
    seeded segments. Requires an existing or newly requested bdf_steps_per_interval.
    Optional bdf_restart_window_s holds the refinement duration fixed in seconds even when
    the step cap is tightened. It must span at least H/F and end by the first new output.
    Supply bdf_restart_candidates to replace the remaining trials of a reference-checked job.
    Each trial may request restart_initial_step_s up to its refined step cap.
    restart_variables_timestep_s sets only the initialization constant on Variables,
    independently of BDF step controls. Alternatively, restart_variables_interval_factor
    scales the original first output gap, before bdf_startup_sampling. First-frame
    checks use the expanded grid. A new restart_variables_interval_factors
    list covers only pending restarts, in order. Use just one of these keys for fixed BDF.
    To specify different trial lists supply [{by_restart: [list1, list2, ...]}] with
    one list per pending restart. Each can end with its own search policy, including
    {interpolate_first_new_error: metric_name, max_trials: N} for guarded secant steps
    with both limits positive. Use seconds or a single factor within each list.
    Append {bisect_first_new_error: metric_name, max_trials: N} for bounded midpoint
    trials after two or more Variables-only candidates, or {minimize_restart_error: metric_name,
    max_trials: N} to compare all candidates with up to N extra midpoints (0 to 4, six total)
    using both positive error limits. Replacing the list resets the search policy.
    Fixed previews report remaining expected_steps and max_steps_with_retries.
    Set continue_restart_trials=True to recheck previously rejected trial logs and try
    the next candidate of the interrupted stage. Inspect next_restart in a preview first.
    Only timeout_sec may change. No passing, unverifiable or exhausted search can continue.
    For an exhausted Variables-only list, use extend_restart_search instead. Supply
    {interpolate_first_new_error: metric_name, max_trials: N} or the bisection equivalent.
    N adds 1 to 4 new trials to this stage only, up to six total. An existing search
    must keep its policy and metric, including minimize_restart_error. Requires verified
    retryable rejections. Combine with preflight_only or timeout_sec only.
    By default the unfinished stage restarts its candidate list from the beginning.
    Omitting refinement options preserves the pending policy. Fixed refinement replaces trials.
    For stationary recovery, remaining_stationary_batches replaces only the unfinished
    batches. Accepted checkpoints and all quality limits are retained. A rejected
    final batch is recomputed from the last accepted solution. Preview the new list first.
    """
    return run_guarded(
        "resume_job", _action, job_id, "resume", timeout_sec, bdf_steps_per_interval,
        preflight_only, bdf_restart_refinement, bdf_restart_window_s, bdf_restart_candidates,
        remaining_stationary_batches, continue_restart_trials, extend_restart_search,
    )


def list_jobs(limit: StrictInt = 20, offset: StrictInt = 0) -> Job:
    """List recent jobs and checkpoint_memory, newest first. Unreadable records count toward total and page size.
    Follow next_offset until null, even if a page contains only unavailable_jobs.
    """

    def page() -> Job:
        if type(limit) is not int or type(offset) is not int or not 1 <= limit <= 50 or offset < 0:
            raise ValueError("limit must be 1..50 and offset nonnegative")
        entries = []
        for path in root().glob("*/state.json"):
            if not JOB_ID.fullmatch(path.parent.name) or path.parent.is_symlink():
                continue
            try:
                timestamp = path.lstat().st_mtime_ns
            except OSError:
                # Keep a slot for a record that vanished during enumeration.
                timestamp = 0
            entries.append((timestamp, path.parent.name))
        entries.sort(reverse=True)
        rows = []
        for _, job_id in entries[offset : offset + limit]:
            try:
                d = directory(job_id)
                with control(d):
                    j = current(d)
                    row = {
                        k: j[k] for k in ("job_id", "state", "phase", "updated_at", "output_model")
                    }
                    row["checkpoint_memory"] = _checkpoint_memory(j)
                    if measured_gpu := gpu_memory.checkpoint_summary(j):
                        row["checkpoint_gpu_memory"] = measured_gpu
                    rows.append(("jobs", row))
            except (OSError, ValueError, TypeError, KeyError, OverflowError, RecursionError) as exc:
                rows.append(("unavailable_jobs", {"job_id": job_id, "error": type(exc).__name__}))
        return _page(rows, len(entries), offset, jobs=[], unavailable_jobs=[])

    return run_guarded("list_jobs", page)
