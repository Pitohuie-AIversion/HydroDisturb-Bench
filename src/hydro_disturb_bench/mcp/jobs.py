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
from typing import Any

from ..comsol_java.file_transactions import file_publish_lock
from .safety import run_guarded, validate_cow_paths

ACTIVE = {"queued", "running", "cancelling", "publishing"}
Job = dict[str, Any]


def root() -> Path:
    return Path(
        os.environ.get("HYDROBENCH_JOB_DIR", Path.home() / ".hydrodisturb" / "jobs")
    ).resolve()


def directory(job_id: str) -> Path:
    if not re.fullmatch("[a-f0-9]{32}", job_id):
        raise ValueError("Invalid job ID")
    d = root() / job_id
    if d.is_symlink() or not d.is_dir() or d.resolve().parent != root():
        raise ValueError("Unknown job ID")
    return d


def control(d: Path):
    return file_publish_lock(d / "control.lock", timeout_sec=10)


def read(d: Path) -> Job:
    return json.loads((d / "state.json").read_text("utf-8"))


def write(d: Path, job: Job, **changes: Any) -> None:
    # All updates are serialized by control.lock, except initial creation.
    job.update(changes, updated_at=time.time())
    tmp = d / "state.tmp"
    with tmp.open("w", encoding="utf-8") as f:
        json.dump(job, f, allow_nan=False)
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, d / "state.json")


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
                write(d, j, state="interrupted", error="Worker lease lost")
        except TimeoutError:
            pass
    return j


def summary(d: Path, j: Job, detail: bool = True) -> Job:
    result = {k: v for k, v in j.items() if k not in ("plan", "checkpoints")}
    result.update(
        completed=len(j["checkpoints"]),
        total=len(j["plan"]),
        latest_checkpoint=j["checkpoints"][-1] if j["checkpoints"] else None,
        job_dir=str(d),
        can_resume=j["state"] in ("failed", "cancelled", "interrupted"),
    )
    if detail:
        progress = d / j["progress_file"]
        result["progress_tail"] = tail(progress)
        result["progress_updated_at"] = progress.stat().st_mtime if progress.exists() else None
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
        error=None,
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
        write(d, j, state="failed", error=str(exc))
        raise
    return summary(d, j)


def _submit(
    source: str,
    output: str,
    studies: list[str],
    solver: str | None,
    times: list[float] | None,
    every: int,
    batches: list[int] | None,
    timeout: float | None,
) -> Job:
    err = validate_cow_paths(source, output, allow_overwrite=False)
    if err:
        return err
    src, dst = Path(source).resolve(), Path(output).resolve()
    if any(p.suffix.lower() != ".mph" for p in (src, dst)) or dst.exists():
        raise ValueError("Expected source MPH and a new output MPH")
    if timeout is not None and (not math.isfinite(timeout) or timeout <= 0):
        raise ValueError("timeout_sec must be positive")
    if not all(
        re.fullmatch(r"[A-Za-z][A-Za-z0-9_]*", t) for t in studies + ([solver] if solver else [])
    ):
        raise ValueError("Invalid COMSOL tag")
    plan: list[Job] = [{"study": t} for t in studies]
    if times is not None and batches is not None:
        raise ValueError("Choose transient or stationary checkpoints")
    if solver:
        if times is not None:
            if (
                len(times) < 2
                or every < 1
                or not all(map(math.isfinite, times))
                or any(a >= b for a, b in zip(times, times[1:]))
            ):
                raise ValueError(
                    "Provide increasing times in seconds and a positive checkpoint interval"
                )
            for i in range(0, len(times) - 1, every):
                plan.append({"solver": solver, "times": times[i : i + every + 1], "seed": i > 0})
        elif batches is not None:
            if not batches or any(n <= 0 for n in batches):
                raise ValueError("Provide positive segregated iteration counts")
            for i, count in enumerate(batches):
                plan.append({"solver": solver, "iterations": count, "seed": i > 0})
        else:
            plan.append({"solver": solver})
    elif times is not None or batches is not None:
        raise ValueError("Segmented runs require solver_tag")
    if not plan:
        raise ValueError("Select at least one existing study or solver")
    d = root() / uuid.uuid4().hex
    d.mkdir(mode=0o700, parents=True)
    with control(d):
        return launch(
            d,
            dict(
                job_id=d.name,
                source_model=str(src),
                output_model=str(dst),
                created_at=time.time(),
                plan=plan,
                checkpoints=[],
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
) -> Job:
    """Queue existing studies in order, then optional existing solver. Use a new output MPH.
    Each stage checkpoints. For one Time solver pass absolute time_points_s and steps per checkpoint.
    For one segregated Stationary solver optionally pass fixed iteration counts per batch (not convergence).
    Segments warm-start from prior solution. Output holds last segment. Timeout is per solver invocation.
    """
    return run_guarded(
        "submit_solve",
        _submit,
        source_model,
        output_model,
        study_tags or [],
        solver_tag,
        time_points_s,
        checkpoint_every,
        stationary_batches,
        timeout_sec,
    )


def _action(job_id: str, action: str) -> Job:
    d = directory(job_id)
    with control(d):
        j = current(d)
        if action == "resume":
            if j["state"] not in ("failed", "cancelled", "interrupted"):
                raise ValueError("Only stopped, incomplete jobs can resume")
            if Path(j["output_model"]).exists() and len(j["checkpoints"]) != len(j["plan"]):
                raise ValueError("Destination already exists; refusing overwrite")
            return launch(d, j)
        if action == "cancel" and j["state"] in ("queued", "running"):
            write(d, j, state="cancelling")
        return summary(d, j)


def get_job_status(job_id: str) -> Job:
    """Return durable job state, checkpoint, progress tail and errors. SUCCESS describes the RPC only."""
    return run_guarded("get_job_status", _action, job_id, "status")


def list_checkpoints(job_id: str, offset: int = 0, limit: int = 20) -> Job:
    """List published MPH checkpoints in order, including paths, hashes and segment endpoints."""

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


def resume_job(job_id: str) -> Job:
    """Restart an incomplete job at the first unfinished stage, verifying the latest saved MPH."""
    return run_guarded("resume_job", _action, job_id, "resume")


def list_jobs(limit: int = 20, offset: int = 0) -> Job:
    """List recent server jobs, newest first, including jobs submitted in previous sessions."""

    def page() -> Job:
        if not 1 <= limit <= 50 or offset < 0:
            raise ValueError("limit must be 1..50 and offset nonnegative")
        entries = sorted(
            (p for p in root().glob("*/state.json") if not p.parent.is_symlink()),
            key=lambda p: p.stat().st_mtime,
            reverse=True,
        )
        rows = []
        for path in entries[offset : offset + limit]:
            d = directory(path.parent.name)
            with control(d):
                j = current(d)
                rows.append(
                    {k: j[k] for k in ("job_id", "state", "phase", "updated_at", "output_model")}
                )
        return {"jobs": rows, "total": len(entries)}

    return run_guarded("list_jobs", page)
