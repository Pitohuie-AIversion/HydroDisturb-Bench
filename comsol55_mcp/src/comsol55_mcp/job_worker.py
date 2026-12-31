"""Detached job executor adapter for COMSOL 5.5."""

from __future__ import annotations

import subprocess
import sys
import time
from pathlib import Path
from typing import Any

import comsol_mcp_core.job_worker as _core
from comsol_mcp_core.compatibility import PROFILE_55 as _PROFILE

from . import adaptive_restart, identity, preflight, quality_reader, reference_run
from .jobs import (
    Job,
    control,
    directory,
    load_reference,
    root,
    tail,
    verify_accepted_results,
)
from .toolbox import execute_java
from .windows_peak import java_peak_working_set


def _check_locked(d: Path) -> Job:
    return _core.check_locked(d)


def check(d: Path) -> Job:
    with control(d):
        return _check_locked(d)


def change(d: Path, **kwargs: Any) -> None:
    with control(d):
        from .jobs import write

        write(d, _check_locked(d), **kwargs)


def runner(d: Path, log: Path, *, measurements: Job | None = None, gpu_ids: list[int] | None = None):
    return _core.runner_impl(
        d,
        log,
        measurements=measurements,
        gpu_ids=gpu_ids,
        profile=_PROFILE,
        check_locked_fn=_check_locked,
        check_fn=check,
        subprocess_mod=subprocess,
        time_mod=time,
        tail_fn=tail,
        peak_fn=java_peak_working_set,
    )


def _time_check(stage: Job, *, previous: bool = False) -> str:
    return _core._time_check(stage, previous=previous, profile=_PROFILE)


def snippet(stage: Job) -> str:
    return _core.snippet_impl(
        stage,
        profile=_PROFILE,
        quality_reader_mod=quality_reader,
        adaptive_restart_mod=adaptive_restart,
    )


def publish(d: Path, j: Job, source: Path, dest: Path) -> None:
    _core.publish_impl(
        d,
        j,
        source,
        dest,
        preflight_mod=preflight,
        check_fn=check,
        change_fn=change,
    )


def solve(d: Path) -> None:
    _core.solve_impl(
        d,
        profile=_PROFILE,
        identity_mod=identity,
        preflight_mod=preflight,
        quality_reader_mod=quality_reader,
        reference_run_mod=reference_run,
        adaptive_restart_mod=adaptive_restart,
        verify_accepted_results_fn=verify_accepted_results,
        load_reference_fn=load_reference,
        execute_java_fn=execute_java,
        runner_fn=runner,
        publish_fn=publish,
        snippet_fn=snippet,
        check_fn=check,
        change_fn=change,
    )


def main(job_id: str, attempt: int) -> None:
    _core.main_impl(
        job_id,
        attempt,
        profile=_PROFILE,
        directory_fn=directory,
        root_fn=root,
        identity_mod=identity,
        solve_fn=solve,
        check_locked_fn=_check_locked,
    )


if __name__ == "__main__":
    main(sys.argv[1], int(sys.argv[2]))
