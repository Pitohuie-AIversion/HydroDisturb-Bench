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
from pathlib import Path
from typing import Any, Literal

from ..comsol_java.bridge import compute_file_hash
from ..comsol_java.errors import ComsolConnectionError, ModelValidationError
from ..comsol_java.file_transactions import file_publish_lock
from . import adaptive_restart, identity, model_guard, preflight, reference_run
from .quality import validate_checks
from .restart_plan import restart_preview
from .safety import (
    ERR_INSUFFICIENT_RESOURCES,
    ERR_LICENSE_CHECK_FAILED,
    ERR_LICENSE_UNAVAILABLE,
    ERR_MCP_VERSION_MISMATCH,
    ERR_RESULT_QUALITY_FAILED,
    exception_to_error_response,
    format_error,
    run_guarded,
    validate_cow_paths,
)
from .solve_diagnosis import diagnose as _diagnosis
from .solve_diagnosis import recovery_action

ACTIVE = {"queued", "running", "cancelling", "publishing"}
RESUMABLE = {"failed", "cancelled", "interrupted"}
JOB_ID = re.compile(r"[a-f0-9]{32}")
Job = dict[str, Any]
_RESTART_OPTIONS = ("bdf_restart_refinement", "bdf_restart_window_s")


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
    code = j.get("job_error_code")
    symptoms = (j.get("job_diagnosis") or {}).get("symptoms", [])
    if code in ("MODEL_VALIDATION_FAILED", "MODEL_NOT_FOUND"):
        action = "verify_input_or_checkpoint"
    elif done:
        action = "publish_only"
    elif code == ERR_MCP_VERSION_MISMATCH:
        action = "reconnect_mcp"
    elif code == ERR_RESULT_QUALITY_FAILED:
        action = "review_result_quality"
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
    if result["can_resume"]:
        result["recovery"] = _recovery(j)
    # The last step determines the segmentation mode, even after initial studies.
    final = j["plan"][-1]
    if "times" in final:
        result["transient_mode"] = final.get("transient_mode", "restart")
        for key in ("bdf_steps_per_interval", "initial_step_s", "max_step_s", *_RESTART_OPTIONS):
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
        result.update(restart_preview(j["plan"], len(j["checkpoints"])))
        progress = d / j["progress_file"]
        result["progress_tail"] = tail(progress)
        try:
            result["progress_updated_at"] = progress.stat().st_mtime
        except OSError:
            result["progress_updated_at"] = None
    return result


def launch(d: Path, j: Job) -> Job:
    attempt = j.get("attempt", 0) + 1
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
        failed_restart_trials=None,
        progress_file=f"attempt-{attempt}.log",
        worker_pid=None,
        stage_index=None,
        solver_log=None,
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


def _bdf_limits(times: list[float], steps: int) -> Job:
    if type(steps) is not int or steps <= 0:
        raise ValueError("bdf_steps_per_interval must be a positive integer")
    interval = min(b - a for a, b in zip(times, times[1:]))
    limit = interval / steps
    initial = min((times[-1] - times[0]) / 1000, limit)
    if not (0 < initial <= limit < math.inf):
        raise ValueError("BDF time steps must be positive and finite")
    return dict(bdf_steps_per_interval=steps, initial_step_s=initial, max_step_s=limit)


def _resource_error(report: Job, **extra: Any) -> Job:
    return format_error(
        "MODEL_VALIDATION_FAILED" if report.get("model", {}).get("errors") else preflight.failure_code(report),
        "Solve blocked by preflight",
        extra={"preflight": report, **extra},
    )


def load_reference(j: Job) -> Job | None:
    """Recheck the approved continuous trace before launching or resuming a worker."""
    job_id = j.get("reference_job_id")
    checks = j.get("quality_checks", [])
    reference_run.check_request(j["plan"], checks, job_id)
    if job_id is None:
        return None
    if job_id == j.get("job_id"):
        raise ModelValidationError("A job cannot be its own continuous reference")
    d = directory(job_id)
    with control(d):
        reference = read(d)
    verify_accepted_results(reference)
    result = reference_run.bind_reference(d, reference, j["source_sha256"], j["plan"], checks)
    if "job_id" in j and result["receipt"] != j.get("reference"):
        raise ModelValidationError("The pinned continuous reference changed")
    return result


def _submit(
    source: str,
    output: str,
    studies: list[str],
    solver: str | None,
    times: list[float] | None,
    every: int,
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
) -> Job:
    err = validate_cow_paths(source, output, allow_overwrite=False)
    if err:
        return err
    src, dst = Path(source).resolve(), Path(output).resolve()
    if any(p.suffix.lower() != ".mph" for p in (src, dst)) or dst.exists():
        raise ValueError("Expected source MPH and a new output MPH")
    if model_check not in ("off", "structure", "physics"):
        raise ValueError("model_check must be off, structure or physics")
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
    plan: list[Job] = [{"study": t} for t in studies]
    if transient_mode not in ("restart", "replay"):
        raise ValueError("transient_mode must be restart or replay")
    if times is None and (transient_mode != "restart" or bdf_steps_per_interval is not None):
        raise ValueError("Transient options require time_points_s")
    if bdf_steps_per_interval is not None and (
        type(bdf_steps_per_interval) is not int or bdf_steps_per_interval <= 0
    ):
        raise ValueError("bdf_steps_per_interval requires a positive integer")
    if times is not None and batches is not None:
        raise ValueError("Choose transient or stationary checkpoints")
    if solver:
        if times is not None:
            if (
                not isinstance(times, list) or len(times) < 2
                or type(every) is not int or every < 1
                or not all(type(t) in (int, float) and -math.inf < t < math.inf for t in times)
                or any(a >= b for a, b in zip(times, times[1:]))
                or not math.isfinite(times[-1] - times[0])
            ):
                raise ValueError(
                    "Provide increasing times in seconds and a positive checkpoint interval"
                )
            options: Job = {"transient_mode": transient_mode}
            if bdf_steps_per_interval is not None:
                # The same cap and starting step must apply even to a short final segment.
                options.update(_bdf_limits(times, bdf_steps_per_interval))
            for i in range(0, len(times) - 1, every):
                plan.append(
                    {
                        **options,
                        "solver": solver,
                        "times": times[i : i + every + 1],
                        "seed": i > 0 and transient_mode == "restart",
                        "skip_repeated_bdf_init": skip_repeated_bdf_init,
                    }
                )
        elif batches is not None:
            if not isinstance(batches, list) or not batches or any(type(n) is not int or n <= 0 for n in batches):
                raise ValueError("Provide positive segregated iteration counts")
            for i, count in enumerate(batches):
                plan.append({"solver": solver, "iterations": count, "seed": i > 0})
        else:
            plan.append({"solver": solver})
    elif times is not None or batches is not None:
        raise ValueError("Segmented runs require solver_tag")
    if not plan:
        raise ValueError("Select at least one existing study or solver")
    reference_run.check_request(plan, checks, reference_job_id)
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
        baseline = load_reference(dict(reference_job_id=reference_job_id, plan=plan,
                                       source_sha256=digest, quality_checks=checks))
        reference_info = dict(reference_job_id=reference_job_id, reference=baseline["receipt"])
    report = preflight.check_resources(src, dst, root(), **resource_limits)
    if model_check != "off":
        model_guard.inspect(report, src, digest, plan, model_check, checks, timeout)
    if not report["ready"] and not preflight_only:
        return _resource_error(report)
    # Pin before creating a ticket. The worker rechecks after waiting for both locks.
    digest = digest or compute_file_hash(src)
    if preflight_only:
        preview = dict(preflight=report, source_sha256=digest, total=len(plan), preflight_only=True)
        preview.update({k: plan[-1][k] for k in _RESTART_OPTIONS if k in plan[-1]})
        preview.update(restart_preview(plan, 0))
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
                model_check=model_check,
                quality_checks=checks,
                **reference_info,
                model_inspection=report.get("model"),
                checkpoints=[],
                resource_limits=resource_limits,
                preflight=report,
                timeout_sec=timeout,
            ),
        )


def submit_solve(
    source_model: str,
    output_model: str,
    study_tags: list[str] | None = None,
    solver_tag: str | None = None,
    time_points_s: list[float] | None = None,
    checkpoint_every: int = 20,
    stationary_batches: list[int] | None = None,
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
) -> Job:
    """Queue existing studies in order, then optional existing solver. Use a new output MPH.
    The source is hashed before queuing and checked again by the worker. Optionally pass
    expected_source_sha256 from inspect_model to pin the previously inspected version.
    Set preflight_only=True to validate the plan, digest and available disk/RAM without
    creating a job. Check preflight.ready. Byte thresholds are rechecked before each stage.
    model_check='structure' opens the MPH read-only and checks studies, solver and mesh status.
    'physics' also checks active inlet, outlet and wall selections. Both start a local JVM.
    Optional quality_checks evaluate real scalar expressions before accepting each solver checkpoint
    (last study for study-only jobs). Provide name, expression, optional unit, min, max, max_abs_step,
    max_seam_gap (real transient restart only). Default method EvalGlobal. Av/Int methods on Line,
    Surface or Volume require component and named selection, with optional reference_selection to subtract.
    Compare segmented restarts with a successful continuous job via reference_job_id. Use identical
    input, solver, full time grid, base step controls and metric definitions. Add max_abs_error and
    optionally max_first_new_error to the desired metrics. Both limits are in the metric's units.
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
    Each stage checkpoints. For one Time solver pass absolute time_points_s and steps per checkpoint.
    For one segregated Stationary solver optionally pass fixed iteration counts per batch (not convergence).
    Default restart warm-starts each segment and returns the last segment. Timeout is per invocation.
    For free BDF with automatic steps, set bdf_steps_per_interval to bound the adaptive step
    by the smallest output interval divided by this value. Apply it to the continuous control too.
    For segmented restart with that cap H, bdf_restart_refinement=F (integer >=2) limits the
    maximum step to H/F for H seconds after each checkpoint, then restores H. Optionally set
    bdf_restart_window_s to a fixed duration in seconds from H/F through the first output interval.
    This rebuilds history locally from the last saved frame and leaves the first segment unchanged.
    Instead, bdf_restart_candidates accepts 1-6 ordered {refinement, window_s} settings.
    Optional first_interval_factor and second_interval_factor cap the remainder of
    interval one and interval two at H/factor, respectively. Use 1 < factor <= refinement.
    Each restart tries them independently until all checks pass. Requires a continuous
    reference_job_id, max_first_new_error, max_abs_error and bdf_steps_per_interval.
    Only new-frame reference errors permit another solve, each from the same accepted checkpoint.
    Replay reruns cumulative prefixes from the original input, costs extra computation
    and returns the full final series. It accepts the same bdf_steps_per_interval as
    a continuous control. Omit that option to retain the model's own BDF limits.
    Seeded BDF segments skip repeated backward Euler initialization by default. Set
    skip_repeated_bdf_init=False if the model requires consistency enforcement on restart or events.
    """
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
            min_available_memory_bytes=min_available_memory_bytes,
            memory_profile=memory_profile, license_check=license_check, license_products=license_products,
        ),
        preflight_only,
        bdf_restart_refinement,
        bdf_restart_window_s,
        model_check,
        quality_checks,
        reference_job_id,
        bdf_restart_candidates,
    )


def verify_accepted_results(j: Job) -> None:
    """Do not retry or publish if registered acceptance evidence has been lost."""
    checks = j.get("quality_checks")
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
    for index, cp in enumerate(j["checkpoints"]):
        if "solver" not in j["plan"][index] and index != len(j["plan"]) - 1:
            continue
        if j.get("reference_job_id") and (
            not j.get("reference") or cp.get("acceptance_sha256") != reference_run.acceptance_digest(j, cp)
        ):
            raise ModelValidationError(f"Reference evidence changed for stage {index + 1}")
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
                or type(item.get("last")) not in (int, float)
                or not -math.inf < item["last"] < math.inf
                or type(item.get("frames")) is not int or item["frames"] < 1
                or item.get("finite_frames") != item["frames"]
                or cp.get("saved_frames", item["frames"]) != item["frames"]
            ):
                raise ModelValidationError(f"Invalid quality evidence for stage {index + 1}")


def _resume(
    d: Path, j: Job, timeout_sec: float | None, bdf_steps_per_interval: int | None,
    preflight_only: bool, bdf_restart_refinement: int | None = None,
    bdf_restart_window_s: float | None = None,
    bdf_restart_candidates: list[dict] | None = None,
) -> Job:
    if j["state"] not in RESUMABLE:
        raise ValueError("Only stopped, incomplete jobs can resume")
    dest = Path(j["output_model"])
    n = len(j["checkpoints"])
    recovery = _recovery(j)
    publish_only = recovery["publish_only"]
    if dest.is_symlink() or (dest.exists() and not publish_only):
        raise FileExistsError("Destination already exists; refusing overwrite")
    if timeout_sec is not None and (
        isinstance(timeout_sec, bool) or not math.isfinite(timeout_sec) or timeout_sec <= 0
    ):
        raise ValueError("timeout_sec must be positive and finite")
    if publish_only and any(
        x is not None for x in (
            timeout_sec, bdf_steps_per_interval, bdf_restart_refinement, bdf_restart_window_s,
            bdf_restart_candidates,
        )
    ):
        raise ValueError("All stages are complete. Resume publication without solver options")
    verify_accepted_results(j)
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
            "failed_quality", "failed_restart_trials",
        )
    }
    j["previous_attempt"]["bdf_steps_per_interval"] = final.get("bdf_steps_per_interval")
    j["previous_attempt"].update({k: final[k] for k in _RESTART_OPTIONS if k in final})
    if timeout_sec is not None:
        j["timeout_sec"] = timeout_sec
    if bdf_steps_per_interval is not None:
        next_stage = j["plan"][n]
        if "times" not in next_stage or next_stage.get("transient_mode", "restart") != "restart":
            raise ValueError("Tighter BDF steps require an unfinished restart time segment")
        timeline = [s["times"] for s in j["plan"] if "times" in s]
        times = [timeline[0][0]] + [t for part in timeline for t in part[1:]]
        limits = _bdf_limits(times, bdf_steps_per_interval)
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
                stage.pop("restart_choices", None)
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

    if already_published:
        report = {"ready": True, "already_published": True, "blockers": [], "warnings": []}
    else:
        if not publish_only:
            load_reference(j)
        report = preflight.check_resources(
            src, dest, d, publish_only=publish_only, **j.get("resource_limits", {})
        )
        if not publish_only and j.get("model_check", "off") != "off":
            model_guard.inspect(
                report, src, recovery["input_sha256"], j["plan"][n:], j["model_check"],
                j.get("quality_checks", []), j.get("timeout_sec"),
            )
            j["model_inspection"] = report.get("model")
    if not report["ready"] and not preflight_only:
        return _resource_error(report, job_id=d.name)
    j["preflight"] = report
    if preflight_only:
        return {
            "preflight_only": True, "job_id": d.name, "recovery": recovery,
            "mcp_version": identity.SERVER_VERSION,
            **restart_preview(j["plan"], n),
            **({"reference": j["reference"]} if "reference" in j else {}),
            "preflight": j["preflight"], "timeout_sec": j["timeout_sec"],
            "bdf_steps_per_interval": final.get("bdf_steps_per_interval"),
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
    checkpoint_memory is the maximum measured Java process peak across committed
    checkpoints. Check all_stages_measured before comparing complete jobs.
    """
    return run_guarded("get_job_status", _action, job_id, "status")


def list_checkpoints(job_id: str, offset: int = 0, limit: int = 20) -> Job:
    """List committed checkpoints, hashes and endpoints. Optional logged_steps counts
    numbered time steps in a recognized solver log, separately from saved_frames.
    """

    def page() -> Job:
        if not 1 <= limit <= 50 or offset < 0:
            raise ValueError("limit must be 1..50 and offset nonnegative")
        d = directory(job_id)
        with control(d):
            records = read(d)["checkpoints"]
        return {
            "job_id": job_id,
            "total": len(records),
            "checkpoints": records[offset : offset + limit],
        }

    return run_guarded("list_checkpoints", page)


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
    Omitting refinement options preserves the pending policy. Fixed refinement replaces trials.
    """
    return run_guarded(
        "resume_job", _action, job_id, "resume", timeout_sec, bdf_steps_per_interval,
        preflight_only, bdf_restart_refinement, bdf_restart_window_s, bdf_restart_candidates,
    )


def list_jobs(limit: int = 20, offset: int = 0) -> Job:
    """List recent jobs and checkpoint_memory, newest first. Unreadable records count toward total and page size.
    Follow next_offset until null, even if a page contains only unavailable_jobs.
    """

    def page() -> Job:
        if not 1 <= limit <= 50 or offset < 0:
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
        unavailable = []
        for _, job_id in entries[offset : offset + limit]:
            try:
                d = directory(job_id)
                with control(d):
                    j = current(d)
                    row = {
                        k: j[k] for k in ("job_id", "state", "phase", "updated_at", "output_model")
                    }
                    row["checkpoint_memory"] = _checkpoint_memory(j)
                    rows.append(row)
            except (OSError, ValueError, TypeError, KeyError, OverflowError, RecursionError) as exc:
                unavailable.append({"job_id": job_id, "error": type(exc).__name__})
        return {
            "jobs": rows,
            "unavailable_jobs": unavailable,
            "total": len(entries),
            "next_offset": offset + limit if offset + limit < len(entries) else None,
        }

    return run_guarded("list_jobs", page)
