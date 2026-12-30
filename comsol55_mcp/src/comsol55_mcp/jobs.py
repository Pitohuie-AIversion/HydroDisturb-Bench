"""Persistent, server-local COMSOL 5.5 solve jobs adapter."""

from __future__ import annotations

import subprocess
import threading
from pathlib import Path
from typing import Any, Literal

from pydantic import StrictFloat, StrictInt

import comsol_mcp_core.job_analysis as _core_analysis
import comsol_mcp_core.jobs as _core
from comsol_mcp_core.compatibility import PROFILE_55 as _PROFILE
from comsol_mcp_core.file_transactions import compute_file_hash
from comsol_mcp_core.jobs import (
    ACTIVE,
    JOB_ID,
    RESUMABLE,
    Job,
    control,
    failure,
    read,
    summary,
    tail,
    write,
)
from comsol_mcp_core.safety import MAX_MCP_PAYLOAD_BYTES, run_guarded

from . import (
    adaptive_restart,
    identity,
    mesh_convergence,
    model_guard,
    preflight,
    quality_reader,
    reference_run,
    restart_timescale,
)


def root() -> Path:
    return _core.root_for_profile(_PROFILE)


def directory(job_id: str) -> Path:
    return _core.directory_in_root(job_id, root())


def current(d: Path) -> Job:
    return _core.current(d)


def launch(d: Path, j: Job) -> Job:
    return _core.launch_impl(
        d,
        j,
        profile=_PROFILE,
        identity_mod=identity,
        pkg_parent=str(Path(__file__).resolve().parents[1]),
        subprocess_mod=subprocess,
        threading_mod=threading,
    )


def verify_accepted_results(j: Job) -> None:
    _core_analysis.verify_accepted_results_v2_impl(
        j,
        profile=_PROFILE,
        reference_run_mod=reference_run,
    )


def _verify_legacy_source(job: Job, cache: dict[Path, str]) -> None:
    _core_analysis.verify_legacy_source_impl(job, cache, compute_hash_fn=compute_file_hash)


def _verify_carried_logs(d: Path, job: Job, *, through: int | None = None) -> None:
    _core_analysis.verify_carried_logs_impl(
        d,
        job,
        through=through,
        profile=_PROFILE,
        quality_reader_mod=quality_reader,
    )


def _verify_restart_logs(d: Path, job: Job) -> None:
    _core_analysis.verify_restart_logs_impl(
        d,
        job,
        profile=_PROFILE,
        quality_reader_mod=quality_reader,
    )


def load_reference(
    j: Job,
    *,
    window: tuple[str, int, int] | None = None,
    verify_solver: bool = False,
) -> Job | None:
    return _core_analysis.load_reference_impl(
        j,
        directory_fn=directory,
        read_fn=read,
        verify_accepted_results_fn=verify_accepted_results,
        verify_legacy_source_fn=_verify_legacy_source,
        profile=_PROFILE,
        reference_run_mod=reference_run,
        window=window,
        verify_solver=verify_solver,
    )


def _submit(*args: Any) -> Job:
    return _core.submit_impl(
        *args,
        profile=_PROFILE,
        root_fn=root,
        launch_fn=launch,
        load_reference_fn=load_reference,
        identity_mod=identity,
        preflight_mod=preflight,
        model_guard_mod=model_guard,
        reference_run_mod=reference_run,
        adaptive_restart_mod=adaptive_restart,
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
    """Queue existing studies in order, then optional existing solver on a fresh output MPH."""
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
            memory_profile=memory_profile,
            license_check=license_check,
            license_products=license_products,
        ),
        preflight_only,
        bdf_restart_refinement,
        bdf_restart_window_s,
        model_check,
        quality_checks,
        reference_job_id,
        bdf_restart_candidates,
        logger_name=_PROFILE.logger_name,
    )


def _resume(d: Path, j: Job, *options: Any) -> Job:
    return _core.resume_impl(
        d,
        j,
        *options,
        profile=_PROFILE,
        launch_fn=launch,
        load_reference_fn=load_reference,
        identity_mod=identity,
        preflight_mod=preflight,
        model_guard_mod=model_guard,
        reference_run_mod=reference_run,
        adaptive_restart_mod=adaptive_restart,
    )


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
    """Return job state, checkpoint and progress."""
    return run_guarded("get_job_status", _action, job_id, "status", logger_name=_PROFILE.logger_name)


def list_checkpoints(job_id: str, offset: int = 0, limit: int = 20) -> Job:
    """List committed checkpoints, hashes and endpoints."""
    return run_guarded(
        "list_checkpoints",
        _core.list_checkpoints_impl,
        job_id,
        offset=offset,
        limit=limit,
        directory_fn=directory,
        logger_name=_PROFILE.logger_name,
    )


def cancel_job(job_id: str) -> Job:
    """Request cancellation of this job only. Poll until cancelled."""
    return run_guarded("cancel_job", _action, job_id, "cancel", logger_name=_PROFILE.logger_name)


def resume_job(
    job_id: str,
    timeout_sec: float | None = None,
    bdf_steps_per_interval: int | None = None,
    preflight_only: bool = False,
    bdf_restart_refinement: int | None = None,
    bdf_restart_window_s: float | None = None,
    bdf_restart_candidates: list[dict[str, Any]] | None = None,
) -> Job:
    """Resume from the first unfinished stage."""
    return run_guarded(
        "resume_job",
        _action,
        job_id,
        "resume",
        timeout_sec,
        bdf_steps_per_interval,
        preflight_only,
        bdf_restart_refinement,
        bdf_restart_window_s,
        bdf_restart_candidates,
        logger_name=_PROFILE.logger_name,
    )


def list_jobs(limit: int = 20, offset: int = 0, state: str | None = None) -> Job:
    """List recent jobs and checkpoint_memory, newest first."""
    return run_guarded(
        "list_jobs",
        _core.list_jobs_impl,
        limit,
        offset,
        state,
        root_fn=root,
        directory_fn=directory,
        current_fn=current,
        logger_name=_PROFILE.logger_name,
    )


def read_checkpoint_series(
    job_id: str,
    checkpoint_index: StrictInt,
    metric_name: str,
    offset: StrictInt = 0,
    limit: StrictInt = 100,
) -> Job:
    """Page an accepted transient quality metric by 1-based checkpoint index and exact name.

    offset is zero-based, limit is 1..256. Follow next_offset until null. Rows contain
    1-based local frame and global_frame, requested time_s and value. Reference-checked
    metrics include reference_value and signed_error (value minus reference). Verifies
    the entire saved series on each call without loading an MPH. Requires a series digest.
    """

    def _run() -> Job:
        return _core_analysis.read_checkpoint_series_impl(
            job_id,
            checkpoint_index,
            metric_name,
            offset,
            limit,
            directory_fn=directory,
            read_fn=read,
            verify_accepted_results_fn=verify_accepted_results,
            verify_carried_logs_fn=_verify_carried_logs,
            load_reference_fn=load_reference,
            max_bytes=MAX_MCP_PAYLOAD_BYTES,
            profile=_PROFILE,
        )

    return run_guarded("read_checkpoint_series", _run, logger_name=_PROFILE.logger_name)


def read_restart_trial_series(
    job_id: str,
    stage_index: StrictInt,
    trial_index: StrictInt,
    metric_name: str,
    offset: StrictInt = 0,
    limit: StrictInt = 100,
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

    def _run() -> Job:
        return _core_analysis.read_restart_trial_series_impl(
            job_id,
            stage_index,
            trial_index,
            metric_name,
            offset,
            limit,
            directory_fn=directory,
            read_fn=read,
            verify_accepted_results_fn=verify_accepted_results,
            verify_restart_logs_fn=_verify_restart_logs,
            load_reference_fn=load_reference,
            quality_reader_mod=quality_reader,
            max_bytes=MAX_MCP_PAYLOAD_BYTES,
            profile=_PROFILE,
        )

    return run_guarded("read_restart_trial_series", _run, logger_name=_PROFILE.logger_name)


def estimate_restart_timescale(
    job_id: str,
    checkpoint_index: StrictInt,
    field_names: list[str],
    timeout_sec: StrictInt | StrictFloat = 120,
) -> Job:
    """Inspect the final frame of a committed real transient MPH via read-only COMSOL.

    Supply 1 to 3 qualified DOF names for components of the same physical quantity
    with the same units, e.g. ["duct.u","duct.v","duct.w"]. Computes the unweighted
    Euclidean norm ratio ||U||/||UDot|| in seconds and their directional cosine.
    A zero norm yields no candidate. The optional restart_variables_timestep_s proposal
    is for a new reference-checked trial only. This never solves or changes a job.
    """

    def _run() -> Job:
        return _core_analysis.estimate_restart_timescale_impl(
            job_id,
            checkpoint_index,
            field_names,
            timeout_sec,
            directory_fn=directory,
            read_fn=read,
            verify_accepted_results_fn=verify_accepted_results,
            verify_carried_logs_fn=_verify_carried_logs,
            preflight_mod=preflight,
            execute_java_fn=restart_timescale._execute_java,
            compute_hash_fn=compute_file_hash,
            profile=_PROFILE,
        )

    return run_guarded("estimate_restart_timescale", _run, logger_name=_PROFILE.logger_name)


def _compare_kwargs() -> dict[str, Any]:
    return dict(
        directory_fn=directory,
        read_fn=read,
        verify_accepted_results_fn=verify_accepted_results,
        verify_carried_logs_fn=_verify_carried_logs,
        verify_legacy_source_fn=_verify_legacy_source,
        load_reference_fn=load_reference,
        preflight_mod=preflight,
        inspect_model_fn=mesh_convergence._inspect_model,
        compute_hash_fn=compute_file_hash,
        profile=_PROFILE,
    )


def assess_time_step_convergence(
    job_ids: list[str],
    metric_name: str,
    max_abs_change: StrictFloat,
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

    def _run() -> Job:
        return _core_analysis.assess_time_step_convergence_impl(
            job_ids,
            metric_name,
            max_abs_change,
            max_first_new_change,
            **_compare_kwargs(),
        )

    return run_guarded("assess_time_step_convergence", _run, logger_name=_PROFILE.logger_name)


def assess_mesh_convergence(
    job_ids: list[str],
    metric_name: str,
    component_tag: str,
    mesh_tag: str,
    max_abs_change: StrictFloat,
    max_first_new_change: StrictFloat | None = None,
    max_change_fraction_of_peak: StrictFloat | None = None,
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

    def _run() -> Job:
        return _core_analysis.assess_mesh_convergence_impl(
            job_ids,
            metric_name,
            component_tag,
            mesh_tag,
            max_abs_change,
            max_first_new_change,
            max_change_fraction_of_peak,
            **_compare_kwargs(),
        )

    return run_guarded("assess_mesh_convergence", _run, logger_name=_PROFILE.logger_name)


def compare_solver_runs(
    left_job_id: str,
    right_job_id: str,
    metric_name: str,
    max_abs_error: StrictFloat,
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

    def _run() -> Job:
        return _core_analysis.compare_solver_runs_impl(
            left_job_id,
            right_job_id,
            metric_name,
            max_abs_error,
            max_first_new_error,
            **_compare_kwargs(),
        )

    return run_guarded("compare_solver_runs", _run, logger_name=_PROFILE.logger_name)


def assess_solver_repeatability(
    job_ids: list[str],
    metric_name: str,
    max_abs_error: StrictFloat,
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

    def _run() -> Job:
        return _core_analysis.assess_solver_repeatability_impl(
            job_ids,
            metric_name,
            max_abs_error,
            max_first_new_error,
            **_compare_kwargs(),
        )

    return run_guarded("assess_solver_repeatability", _run, logger_name=_PROFILE.logger_name)


def assess_restart_accuracy(
    job_ids: list[str],
    metric_name: str,
    max_abs_error: StrictFloat,
    max_first_new_error: StrictFloat,
    max_seam_gap: StrictFloat | None = None,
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

    def _run() -> Job:
        return _core_analysis.assess_restart_accuracy_impl(
            job_ids,
            metric_name,
            max_abs_error,
            max_first_new_error,
            max_seam_gap,
            **_compare_kwargs(),
        )

    return run_guarded("assess_restart_accuracy", _run, logger_name=_PROFILE.logger_name)


__all__ = [
    "ACTIVE",
    "JOB_ID",
    "RESUMABLE",
    "Job",
    "assess_mesh_convergence",
    "assess_restart_accuracy",
    "assess_solver_repeatability",
    "assess_time_step_convergence",
    "cancel_job",
    "compare_solver_runs",
    "compute_file_hash",
    "control",
    "current",
    "directory",
    "estimate_restart_timescale",
    "failure",
    "get_job_status",
    "launch",
    "list_checkpoints",
    "list_jobs",
    "load_reference",
    "read",
    "read_checkpoint_series",
    "read_restart_trial_series",
    "resume_job",
    "root",
    "submit_solve",
    "summary",
    "tail",
    "verify_accepted_results",
    "write",
]
