"""Persistent, server-local COMSOL 6.0 solve jobs adapter."""

from __future__ import annotations

import subprocess
import threading
from pathlib import Path
from typing import Any, Literal

import comsol_mcp_core.jobs as _core
from comsol_mcp_core.compatibility import PROFILE_60 as _PROFILE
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
from comsol_mcp_core.safety import run_guarded

from . import adaptive_restart, identity, model_guard, preflight, reference_run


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
    _core.verify_accepted_results(j, reference_run_mod=reference_run)


def load_reference(j: Job) -> Job | None:
    return _core.load_reference_impl(
        j,
        directory_fn=directory,
        profile=_PROFILE,
        reference_run_mod=reference_run,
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


__all__ = [
    "ACTIVE",
    "JOB_ID",
    "RESUMABLE",
    "Job",
    "cancel_job",
    "compute_file_hash",
    "control",
    "current",
    "directory",
    "failure",
    "get_job_status",
    "launch",
    "list_checkpoints",
    "list_jobs",
    "load_reference",
    "read",
    "resume_job",
    "root",
    "submit_solve",
    "summary",
    "tail",
    "verify_accepted_results",
    "write",
]
