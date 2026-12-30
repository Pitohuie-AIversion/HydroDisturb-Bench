"""Shared persistent, server-local COMSOL solve jobs core + scheduler/compat hooks."""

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
from typing import Any

from . import adaptive_restart as _default_adaptive_restart
from . import model_guard as _default_model_guard
from . import reference_run as _default_reference_run
from . import trial_resume as _default_trial_resume
from .compatibility import (
    PROFILE_64,
    ComsolVersionProfile,
    check_model_version_compat,
    validate_checkpoint_version_compat,
)
from .errors import ComsolConnectionError, ModelValidationError
from .file_transactions import compute_file_hash, file_publish_lock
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


def _load_scheduler() -> Any | None:
    """Optionally load M4 scheduler module if present."""
    try:
        from . import scheduler as _sched

        return _sched
    except ImportError:
        return None


def check_scheduler_guardrails(output_model: Path | str | None = None) -> dict[str, Any] | None:
    """Consult optional M4 scheduler host guardrails before launching a job worker."""
    sched = _load_scheduler()
    if sched is None:
        return None
    fn = getattr(sched, "check_host_guardrails", None)
    if not callable(fn):
        return None
    out_dir = Path(output_model).parent if output_model is not None else None
    result = fn(output_dir=out_dir)
    if isinstance(result, dict) and result.get("allowed") is False:
        return format_error(
            ERR_INSUFFICIENT_RESOURCES,
            str(result.get("reason") or "Host scheduler guardrail blocked dispatch"),
            extra={"scheduler_guardrail": result},
        )
    return None


def apply_scheduler_numa_env(
    env: dict[str, str],
    *,
    profile: ComsolVersionProfile = PROFILE_64,
    job_id: str | None = None,
) -> dict[str, str]:
    """Attach optional NUMA runtime environment variables from M4 scheduler."""
    sched = _load_scheduler()
    if sched is None:
        return env
    fn = getattr(sched, "get_numa_runtime_config", None)
    if not callable(fn):
        return env
    cfg = fn(job_id=job_id, profile=profile)
    if isinstance(cfg, dict):
        for k, v in cfg.items():
            if v is not None:
                env[str(k)] = str(v)
    return env


def spawn_decoupled_worker(
    cmd: list[str],
    *,
    env: dict[str, str],
    log_path: Path,
    subprocess_mod: Any = subprocess,
    opts: dict[str, Any] | None = None,
) -> Any:
    """Spawn a detached job worker via M4 scheduler hook when available, else Popen."""
    popen_fn = subprocess_mod.Popen
    spawn_opts = dict(opts or {})
    if not spawn_opts:
        spawn_opts = {"start_new_session": True}
        if os.name == "nt":
            spawn_opts = {
                "creationflags": subprocess_mod.CREATE_NEW_PROCESS_GROUP
                | subprocess_mod.DETACHED_PROCESS
            }
    sched = _load_scheduler()
    launcher = getattr(sched, "launch_decoupled_worker", None) if sched is not None else None
    with log_path.open("ab") as log:
        if callable(launcher):
            return launcher(cmd, env=env, stdout=log, stderr=subprocess_mod.STDOUT, popen_fn=popen_fn)
        return popen_fn(
            cmd,
            stdin=subprocess_mod.DEVNULL,
            stdout=log,
            stderr=subprocess_mod.STDOUT,
            env=env,
            **spawn_opts,
        )


def enforce_checkpoint_version_compat(
    paths: list[Path],
    profile: ComsolVersionProfile,
    *,
    recorded_version: str | None = None,
) -> None:
    """Enforce same-major-version COMSOL compatibility on BDF checkpoints and `.mph` inputs."""
    if recorded_version:
        validate_checkpoint_version_compat(recorded_version, profile.version)
    for path in paths:
        if path.is_file():
            check_model_version_compat(path, profile.version, raise_on_mismatch=True)


def root_for_profile(profile: ComsolVersionProfile = PROFILE_64) -> Path:
    env_dir = os.environ.get(profile.job_dir_env, "").strip()
    if env_dir:
        return Path(env_dir).resolve()
    return Path(os.path.expanduser(profile.default_job_dir)).resolve()


def directory_in_root(job_id: str, job_root: Path) -> Path:
    if not JOB_ID.fullmatch(job_id):
        raise ValueError("Invalid job ID")
    d = job_root / job_id
    if d.is_symlink() or not d.is_dir() or d.resolve().parent != job_root:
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


def next_input(j: Job) -> tuple[Path, str | None]:
    """A replayed time prefix uses the last study or the original input."""
    completed = len(j["checkpoints"])
    if completed < len(j["plan"]) and j["plan"][completed].get("transient_mode") == "replay":
        completed = next(i for i, stage in enumerate(j["plan"]) if "times" in stage)
    if completed:
        cp = j["checkpoints"][completed - 1]
        return Path(cp["path"]), cp["sha256"]
    return Path(j["source_model"]), j.get("source_sha256")


def recovery_info(j: Job) -> Job:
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
    src, digest = next_input(j)
    return {
        "action": action,
        "next_stage": None if done else n + 1,
        "publish_only": done,
        "input_model": str(src),
        "input_sha256": digest,
    }


def checkpoint_memory_summary(j: Job) -> Job | None:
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
        checkpoint_memory=checkpoint_memory_summary(j),
        latest_checkpoint=j["checkpoints"][-1] if j["checkpoints"] else None,
        job_dir=str(d),
        can_resume=j["state"] in RESUMABLE,
    )
    if result["can_resume"]:
        result["recovery"] = recovery_info(j)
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


def launch_impl(
    d: Path,
    j: Job,
    *,
    profile: ComsolVersionProfile = PROFILE_64,
    identity_mod: Any,
    pkg_parent: str,
    subprocess_mod: Any = subprocess,
    threading_mod: Any = threading,
    worker_module: str | None = None,
) -> Job:
    if blocked := check_scheduler_guardrails(j.get("output_model")):
        return blocked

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
        comsol_major_version=profile.version,
        mcp_version=identity_mod.SERVER_VERSION,
        mcp_source_sha256=identity_mod.SOURCE_SHA256,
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
        **(_default_trial_resume.bind(continuation["evidence_sha256"]) if continuation else {}),
    )
    opts: Job = {"start_new_session": True}
    if os.name == "nt":
        opts = {
            "creationflags": subprocess_mod.CREATE_NEW_PROCESS_GROUP
            | subprocess_mod.DETACHED_PROCESS
        }
    env = os.environ.copy()
    core_parent = str(Path(__file__).resolve().parents[1])
    env["PYTHONPATH"] = os.pathsep.join(
        filter(None, (pkg_parent, core_parent, env.get("PYTHONPATH")))
    )
    apply_scheduler_numa_env(env, profile=profile, job_id=d.name)
    target_worker = worker_module or profile.worker_module
    worker_bootstrap = (
        "import runpy, sys; "
        "p = sys.argv.pop(1); "
        f"cp = {core_parent!r}; "
        "[sys.path.insert(0, x) for x in (cp, p) if x not in sys.path]; "
        f"runpy.run_module({target_worker!r}, run_name='__main__', alter_sys=True)"
    )
    try:
        proc = spawn_decoupled_worker(
            [sys.executable, "-c", worker_bootstrap, pkg_parent, d.name, str(attempt)],
            env=env,
            log_path=d / "worker.log",
            subprocess_mod=subprocess_mod,
            opts=opts,
        )
        bv = getattr(proc, "breakaway_verified", None)
        if isinstance(bv, bool):
            write(d, j, breakaway_verified=bv)
        threading_mod.Thread(target=proc.wait, daemon=True).start()
    except OSError as exc:
        error = ComsolConnectionError("Could not start solve worker", details=str(exc))
        write(d, j, state="failed", phase="stopped", **failure(error))
        return {**exception_to_error_response(error), "job_id": d.name}
    return summary(d, j)


def bdf_limits(times: list[float], steps: int) -> Job:
    if type(steps) is not int or steps <= 0:
        raise ValueError("bdf_steps_per_interval must be a positive integer")
    interval = min(b - a for a, b in zip(times, times[1:]))
    limit = interval / steps
    initial = min((times[-1] - times[0]) / 1000, limit)
    if not (0 < initial <= limit < math.inf):
        raise ValueError("BDF time steps must be positive and finite")
    return dict(bdf_steps_per_interval=steps, initial_step_s=initial, max_step_s=limit)


def resource_error(report: Job, preflight_mod: Any, **extra: Any) -> Job:
    return format_error(
        "MODEL_VALIDATION_FAILED"
        if report.get("model", {}).get("errors")
        else preflight_mod.failure_code(report),
        "Solve blocked by preflight",
        extra={"preflight": report, **extra},
    )


def verify_accepted_results(
    j: Job,
    *,
    reference_run_mod: Any = _default_reference_run,
) -> None:
    """Do not retry or publish if registered acceptance evidence has been lost."""
    checks = j.get("quality_checks")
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
    for index, cp in enumerate(j["checkpoints"]):
        if "solver" not in j["plan"][index] and index != len(j["plan"]) - 1:
            continue
        if j.get("reference_job_id") and (
            not j.get("reference")
            or cp.get("acceptance_sha256") != reference_run_mod.acceptance_digest(j, cp)
        ):
            raise ModelValidationError(f"Reference evidence changed for stage {index + 1}")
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
                or type(item.get("last")) not in (int, float)
                or not -math.inf < item["last"] < math.inf
                or type(item.get("frames")) is not int
                or item["frames"] < 1
                or item.get("finite_frames") != item["frames"]
                or cp.get("saved_frames", item["frames"]) != item["frames"]
            ):
                raise ModelValidationError(f"Invalid quality evidence for stage {index + 1}")


def load_reference_impl(
    j: Job,
    *,
    directory_fn: Callable[[str], Path],
    profile: ComsolVersionProfile = PROFILE_64,
    reference_run_mod: Any = _default_reference_run,
    window: tuple[str, int, int] | None = None,
) -> Job | None:
    job_id = j.get("reference_job_id")
    checks = j.get("quality_checks", [])
    reference_run_mod.check_request(j["plan"], checks, job_id)
    if job_id is None:
        return None
    if job_id == j.get("job_id"):
        raise ModelValidationError("A job cannot be its own continuous reference")
    d = directory_fn(job_id)
    with control(d):
        reference = read(d)
    verify_accepted_results(reference, reference_run_mod=reference_run_mod)
    bind_kwargs: dict[str, Any] = {"profile": profile}
    if window is not None:
        bind_kwargs["window"] = window
    result = reference_run_mod.bind_reference(
        d, reference, j["source_sha256"], j["plan"], checks, **bind_kwargs
    )
    if "job_id" in j and result["receipt"] != j.get("reference"):
        raise ModelValidationError("The pinned continuous reference changed")
    return result


def submit_impl(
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
    *,
    profile: ComsolVersionProfile = PROFILE_64,
    root_fn: Callable[[], Path],
    launch_fn: Callable[[Path, Job], Job],
    load_reference_fn: Callable[[Job], Job | None],
    identity_mod: Any,
    preflight_mod: Any,
    model_guard_mod: Any = _default_model_guard,
    reference_run_mod: Any = _default_reference_run,
    adaptive_restart_mod: Any = _default_adaptive_restart,
) -> Job:
    err = validate_cow_paths(source, output, allow_overwrite=False)
    if err:
        return err
    src, dst = Path(source).resolve(), Path(output).resolve()
    if any(p.suffix.lower() != ".mph" for p in (src, dst)) or dst.exists():
        raise ValueError("Expected source MPH and a new output MPH")
    enforce_checkpoint_version_compat([src], profile)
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
                not isinstance(times, list)
                or len(times) < 2
                or type(every) is not int
                or every < 1
                or not all(type(t) in (int, float) and -math.inf < t < math.inf for t in times)
                or any(a >= b for a, b in zip(times, times[1:]))
                or not math.isfinite(times[-1] - times[0])
            ):
                raise ValueError(
                    "Provide increasing times in seconds and a positive checkpoint interval"
                )
            options: Job = {"transient_mode": transient_mode}
            if bdf_steps_per_interval is not None:
                options.update(bdf_limits(times, bdf_steps_per_interval))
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
            if (
                not isinstance(batches, list)
                or not batches
                or any(type(n) is not int or n <= 0 for n in batches)
            ):
                raise ValueError("Provide positive segregated iteration counts")
            for i, count in enumerate(batches):
                plan.append({"solver": solver, "iterations": count, "seed": i > 0})
        else:
            plan.append({"solver": solver})
    elif times is not None or batches is not None:
        raise ValueError("Segmented runs require solver_tag")
    if not plan:
        raise ValueError("Select at least one existing study or solver")
    reference_run_mod.check_request(plan, checks, reference_job_id)
    adaptive_restart_mod.configure_candidates(
        plan,
        checks,
        bdf_restart_candidates,
        factor=bdf_restart_refinement,
        window=bdf_restart_window_s,
    )
    adaptive_restart_mod.refine_restarts(plan, bdf_restart_refinement, bdf_restart_window_s)
    if any("max_seam_gap" in c for c in checks) and not any(
        s.get("seed") and "times" in s for s in plan
    ):
        raise ValueError("max_seam_gap requires at least one real transient restart")
    if expected_source_sha256 is not None and (
        not isinstance(expected_source_sha256, str)
        or not re.fullmatch(r"[0-9A-Fa-f]{64}", expected_source_sha256)
    ):
        raise ValueError("expected_source_sha256 must contain 64 hexadecimal digits")
    digest = compute_file_hash(src) if expected_source_sha256 is not None or model_check != "off" else None
    if expected_source_sha256 is not None and digest != expected_source_sha256.upper():
        raise ModelValidationError("Source model differs from expected_source_sha256")
    if blocked := preflight_mod.version_block(preflight_only):
        return blocked
    reference_info = {}
    if reference_job_id is not None:
        digest = digest or compute_file_hash(src)
        baseline = load_reference_fn(
            dict(
                reference_job_id=reference_job_id,
                plan=plan,
                source_sha256=digest,
                quality_checks=checks,
            )
        )
        reference_info = dict(reference_job_id=reference_job_id, reference=baseline["receipt"])
    report = preflight_mod.check_resources(src, dst, root_fn(), **resource_limits)
    if model_check != "off":
        model_guard_mod.inspect(report, src, digest, plan, model_check, checks, timeout)
    if not report["ready"] and not preflight_only:
        return resource_error(report, preflight_mod)
    digest = digest or compute_file_hash(src)
    if preflight_only:
        preview = dict(preflight=report, source_sha256=digest, total=len(plan), preflight_only=True)
        preview.update({k: plan[-1][k] for k in _RESTART_OPTIONS if k in plan[-1]})
        preview.update(restart_preview(plan, 0))
        preview.update(reference_info)
        preview["mcp_version"] = identity_mod.SERVER_VERSION
        if checks:
            preview["quality_check_names"] = [c["name"] for c in checks]
        return preview
    if blocked := check_scheduler_guardrails(dst):
        return blocked
    d = root_fn() / uuid.uuid4().hex
    d.mkdir(mode=0o700, parents=True)
    with control(d):
        return launch_fn(
            d,
            dict(
                job_id=d.name,
                source_model=str(src),
                source_sha256=digest,
                output_model=str(dst),
                created_at=time.time(),
                comsol_major_version=profile.version,
                plan=plan,
                model_check=model_check,
                quality_checks=checks,
                **reference_info,
                model_inspection=report.get("model"),
                checkpoints=[],
                resource_limits=resource_limits,
                solver_backend="cpu",
                preflight=report,
                timeout_sec=timeout,
            ),
        )


def resume_impl(
    d: Path,
    j: Job,
    timeout_sec: float | None,
    bdf_steps_per_interval: int | None,
    preflight_only: bool,
    bdf_restart_refinement: int | None = None,
    bdf_restart_window_s: float | None = None,
    bdf_restart_candidates: list[dict] | None = None,
    *,
    profile: ComsolVersionProfile = PROFILE_64,
    launch_fn: Callable[[Path, Job], Job],
    load_reference_fn: Callable[[Job], Job | None],
    identity_mod: Any,
    preflight_mod: Any,
    model_guard_mod: Any = _default_model_guard,
    reference_run_mod: Any = _default_reference_run,
    adaptive_restart_mod: Any = _default_adaptive_restart,
) -> Job:
    if j["state"] not in RESUMABLE:
        raise ValueError("Only stopped, incomplete jobs can resume")
    dest = Path(j["output_model"])
    n = len(j["checkpoints"])
    recovery = recovery_info(j)
    publish_only = recovery["publish_only"]
    if dest.is_symlink() or (dest.exists() and not publish_only):
        raise FileExistsError("Destination already exists; refusing overwrite")
    if timeout_sec is not None and (
        isinstance(timeout_sec, bool) or not math.isfinite(timeout_sec) or timeout_sec <= 0
    ):
        raise ValueError("timeout_sec must be positive and finite")
    if publish_only and any(
        x is not None
        for x in (
            timeout_sec,
            bdf_steps_per_interval,
            bdf_restart_refinement,
            bdf_restart_window_s,
            bdf_restart_candidates,
        )
    ):
        raise ValueError("All stages are complete. Resume publication without solver options")
    verify_accepted_results(j, reference_run_mod=reference_run_mod)
    src = Path(recovery["input_model"])
    already_published = publish_only and dest.exists()
    check_paths_list = [dest] if already_published else [src]
    if not already_published and n:
        check_paths_list.append(Path(j["checkpoints"][-1]["path"]))
    enforce_checkpoint_version_compat(
        check_paths_list,
        profile,
        recorded_version=j.get("comsol_major_version"),
    )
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
        k: j.get(k)
        for k in (
            "attempt",
            "state",
            "stage_index",
            "timeout_sec",
            "job_error_code",
            "job_diagnosis",
            "solver_log",
            "mcp_version",
            "mcp_source_sha256",
            "worker_version",
            "worker_version_match",
            "failed_quality",
            "failed_restart_trials",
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
        limits = bdf_limits(times, bdf_steps_per_interval)
        if limits["max_step_s"] >= next_stage.get("max_step_s", math.inf):
            raise ValueError("Recovery must decrease the previous maximum step")
        if "max_step_s" not in next_stage:
            next_stage["require_auto_steps"] = True
        for stage in j["plan"][n:]:
            stage.update(limits)
    if not publish_only:
        pending = j["plan"][n:]
        if bdf_restart_candidates is not None:
            adaptive_restart_mod.configure_candidates(
                pending,
                j.get("quality_checks", []),
                bdf_restart_candidates,
                factor=bdf_restart_refinement,
                window=bdf_restart_window_s,
            )
        elif bdf_restart_refinement is not None or bdf_restart_window_s is not None:
            for stage in pending:
                stage.pop("restart_choices", None)
            adaptive_restart_mod.refine_restarts(
                pending,
                final.get("bdf_restart_refinement")
                if bdf_restart_refinement is None
                else bdf_restart_refinement,
                final.get("bdf_restart_window_s")
                if bdf_restart_window_s is None
                else bdf_restart_window_s,
            )
        elif bdf_steps_per_interval is not None:
            for stage in pending:
                adaptive_restart_mod.refine_restarts(
                    [stage], stage.get("bdf_restart_refinement"), stage.get("bdf_restart_window_s")
                )
        if blocked := preflight_mod.version_block(preflight_only, job_id=d.name, recovery=recovery):
            return blocked

    if already_published:
        report = {"ready": True, "already_published": True, "blockers": [], "warnings": []}
    else:
        if not publish_only:
            load_reference_fn(j)
        report = preflight_mod.check_resources(
            src, dest, d, publish_only=publish_only, **j.get("resource_limits", {})
        )
        if not publish_only and j.get("model_check", "off") != "off":
            model_guard_mod.inspect(
                report,
                src,
                recovery["input_sha256"],
                j["plan"][n:],
                j["model_check"],
                j.get("quality_checks", []),
                j.get("timeout_sec"),
            )
            j["model_inspection"] = report.get("model")
    if not report["ready"] and not preflight_only:
        return resource_error(report, preflight_mod, job_id=d.name)
    j["preflight"] = report
    if preflight_only:
        return {
            "preflight_only": True,
            "job_id": d.name,
            "recovery": recovery,
            "mcp_version": identity_mod.SERVER_VERSION,
            **restart_preview(j["plan"], n),
            **({"reference": j["reference"]} if "reference" in j else {}),
            "preflight": j["preflight"],
            "timeout_sec": j["timeout_sec"],
            "bdf_steps_per_interval": final.get("bdf_steps_per_interval"),
            "bdf_restart_refinement": final.get("bdf_restart_refinement"),
            "bdf_restart_window_s": final.get("bdf_restart_window_s"),
            "max_step_s": final.get("max_step_s"),
        }
    return launch_fn(d, j)


def list_jobs_impl(
    limit: int = 20,
    offset: int = 0,
    state: str | None = None,
    *,
    root_fn: Callable[[], Path],
    directory_fn: Callable[[str], Path],
    current_fn: Callable[[Path], Job],
) -> Job:
    if not 1 <= limit <= 50 or offset < 0:
        raise ValueError("limit must be 1..50 and offset nonnegative")
    entries = []
    for path in root_fn().glob("*/state.json"):
        if not JOB_ID.fullmatch(path.parent.name) or path.parent.is_symlink():
            continue
        try:
            timestamp = path.lstat().st_mtime_ns
        except OSError:
            timestamp = 0
        entries.append((timestamp, path.parent.name))
    entries.sort(reverse=True)
    rows = []
    unavailable = []
    for _, job_id in entries[offset : offset + limit]:
        try:
            d = directory_fn(job_id)
            with control(d):
                j = current_fn(d)
                if state is not None and j.get("state") != state:
                    continue
                row = {k: j[k] for k in ("job_id", "state", "phase", "updated_at", "output_model")}
                row["checkpoint_memory"] = checkpoint_memory_summary(j)
                rows.append(row)
        except (OSError, ValueError, TypeError, KeyError, OverflowError, RecursionError) as exc:
            unavailable.append({"job_id": job_id, "error": type(exc).__name__})
    return {
        "jobs": rows,
        "unavailable_jobs": unavailable,
        "total": len(entries),
        "next_offset": offset + limit if offset + limit < len(entries) else None,
    }


def list_checkpoints_impl(
    job_id: str,
    *,
    offset: int = 0,
    limit: int = 20,
    directory_fn: Callable[[str], Path],
) -> Job:
    if not 1 <= limit <= 50 or offset < 0:
        raise ValueError("limit must be 1..50 and offset nonnegative")
    d = directory_fn(job_id)
    with control(d):
        records = read(d)["checkpoints"]
    return {
        "job_id": job_id,
        "total": len(records),
        "checkpoints": records[offset : offset + limit],
    }


__all__ = [
    "ACTIVE",
    "JOB_ID",
    "RESUMABLE",
    "Job",
    "apply_scheduler_numa_env",
    "bdf_limits",
    "check_scheduler_guardrails",
    "checkpoint_memory_summary",
    "control",
    "current",
    "directory_in_root",
    "enforce_checkpoint_version_compat",
    "failure",
    "launch_impl",
    "list_checkpoints_impl",
    "list_jobs_impl",
    "load_reference_impl",
    "next_input",
    "read",
    "recovery_info",
    "resource_error",
    "resume_impl",
    "root_for_profile",
    "run_guarded",
    "spawn_decoupled_worker",
    "submit_impl",
    "summary",
    "tail",
    "verify_accepted_results",
    "write",
]
