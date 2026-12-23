"""Detached job executor for the HydroDisturb COMSOL MCP service."""

from __future__ import annotations

import os
import subprocess
import sys
import threading
import time
import uuid
from contextlib import contextmanager
from pathlib import Path

from ..comsol_java.bridge import compute_file_hash
from ..comsol_java.file_transactions import (
    file_publish_lock,
    publish_staging_file,
    task_staging_session,
)
from ..comsol_toolbox.toolbox import execute_java
from .jobs import Job, control, directory, read, root, tail, write


class Cancelled(Exception):
    pass


def check(d: Path) -> Job:
    j = read(d)
    if j["state"] == "cancelling":
        raise Cancelled
    return j


def change(d: Path, **kwargs) -> None:
    with control(d):
        write(d, check(d), **kwargs)


@contextmanager
def queued(d: Path, path: Path):
    while True:
        check(d)
        lease = file_publish_lock(path, timeout_sec=1)
        try:
            lease.__enter__()
        except TimeoutError:
            continue
        break
    try:
        yield
    finally:
        lease.__exit__(None, None, None)


def runner(d: Path, log: Path):
    """Keep the actual javac/JVM handle here. Never kill processes by recorded PID."""

    def run(cmd, **kwargs):
        timeout = kwargs.get("timeout")
        started = time.monotonic()
        check(d)
        with (
            log.open("wb", buffering=0) as stream,
            subprocess.Popen(
                cmd,
                cwd=kwargs["cwd"],
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            ) as child,
        ):
            # Preserve stdout for the completion marker. COMSOL 6.4 can
            # swallow the marker when ModelUtil uses a separate progress file.
            def pump():
                assert child.stdout is not None
                while data := child.stdout.read1(65536):
                    stream.write(data)

            reader = threading.Thread(target=pump, daemon=True)
            reader.start()
            try:
                while child.poll() is None:
                    check(d)
                    if timeout and time.monotonic() - started >= timeout:
                        raise subprocess.TimeoutExpired(cmd, timeout)
                    try:
                        child.wait(timeout=1)
                    except subprocess.TimeoutExpired:
                        continue
            finally:
                if child.poll() is None:
                    child.terminate()
                    try:
                        child.wait(timeout=10)
                    except subprocess.TimeoutExpired:
                        child.kill()
                        child.wait()
                reader.join()
        return subprocess.CompletedProcess(cmd, child.returncode, tail(log, 256 * 1024), "")

    return run


def snippet(stage: Job) -> str:
    if "study" in stage:
        return 'model.study("' + stage["study"] + '").run();'
    code = 'var sol=model.sol("' + stage["solver"] + '");\n'
    if "seed" not in stage:
        return code + "sol.runAll();"
    transient = "times" in stage
    kind = "Time" if transient else "Stationary"
    code += f"""
    String variables=null, step=null;
    for (String tag:sol.feature().tags()) {{
        String type=sol.feature(tag).getType();
        if (type.equals("Variables")) {{
            if (variables!=null) throw new IllegalArgumentException("Multiple Variables nodes");
            variables=tag;
        }}
        if (type.equals("Time") || type.equals("Stationary")) {{
            if (step!=null || !type.equals("{kind}")) throw new IllegalArgumentException("Expected one {kind} step");
            step=tag;
        }}
        if (type.equals("Parametric")) throw new IllegalArgumentException("Segmented sweep unsupported");
    }}
    if (variables==null || step==null) throw new IllegalArgumentException("Missing Variables or solver step");
    var vars=sol.feature(variables);
    var node=sol.feature(step);
    """
    if stage["seed"]:
        code += """
        if (sol.isEmpty()) throw new IllegalStateException("Empty checkpoint");
        String seed="{}";
        if (java.util.Arrays.asList(model.sol().tags()).contains(seed))
            throw new IllegalStateException("Checkpoint solution tag already in use");
        sol.copySolution(seed);
        sol.clearSolutionData();
        vars.set("control","user");
        vars.set("initmethod","sol");
        vars.set("initsol",seed);
        vars.set("initsoluse","current");
        vars.set("solnum","last");
        """.format(stage["seed_tag"])
        if stage.get("prior_seed"):
            code += 'model.sol().remove("' + stage["prior_seed"] + '");\n'
    if transient:
        points = stage["times"]
        code += """
        node.set("control","user");
        node.set("tlist","{}");
        vars.set("control","user");
        vars.set("cname",new String[]{{"t","timestep"}});
        vars.set("clist",new String[]{{"{}","{}"}});
        """.format(" ".join(map(str, points)), points[0], points[1] - points[0])
    else:
        code += f"""
        int groups=0;
        for (String tag:node.feature().tags()) {{
            var group=node.feature(tag);
            if (group.getType().equals("Segregated")) {{
                group.set("segterm","iter");
                group.set("segiter","{stage["iterations"]}");
                groups++;
            }}
        }}
        if (groups!=1) throw new IllegalArgumentException("Expected one Segregated solver");
        """
    code += """
    sol.runAll();
    if (sol.isEmpty()) throw new IllegalStateException("No solution");
    """
    if transient:
        code += """
        double[] requested={{{}}};
        double[] saved=sol.getPVals();
        if (saved.length!=requested.length) throw new IllegalStateException("Unexpected output frame count");
        for(int i=0;i<saved.length;i++)
            if(!Double.isFinite(saved[i]) || Math.abs(saved[i]-requested[i])>1e-9*Math.max(1,Math.abs(requested[i])))
                throw new IllegalStateException("Unexpected checkpoint times");
        """.format(",".join(map(str, points)))
    return code


def publish(d: Path, j: Job, source: Path, dest: Path) -> None:
    digest = j["checkpoints"][-1]["sha256"]
    stage_id = uuid.uuid4().hex[:12]
    tmp = dest.parent / ".staging" / f"stage_{stage_id}_{dest.name}"
    with task_staging_session(tmp, stage_id):
        try:
            with source.open("rb") as src, tmp.open("xb") as out:
                while chunk := src.read(8 * 1024 * 1024):
                    check(d)
                    out.write(chunk)
                out.flush()
                os.fsync(out.fileno())
            if compute_file_hash(tmp) != digest:
                raise ValueError("Final checkpoint digest mismatch")
            change(d, state="publishing", phase="commit")
            publish_staging_file(tmp, dest, stage_id, allow_overwrite=False)
        finally:
            tmp.unlink(missing_ok=True)
    change(d, state="succeeded", phase="done", output_sha256=digest)


def solve(d: Path) -> None:
    j = check(d)
    dest = Path(j["output_model"])
    if dest.exists() or dest.is_symlink():
        if (
            dest.is_file()
            and not dest.is_symlink()
            and len(j["checkpoints"]) == len(j["plan"])
            and compute_file_hash(dest) == j["checkpoints"][-1]["sha256"]
        ):
            change(d, state="succeeded", phase="done", output_sha256=j["checkpoints"][-1]["sha256"])
            return
        raise FileExistsError(f"Output already exists: {dest}")
    src = Path(j["source_model"])
    expected = j.get("source_sha256")
    if j["checkpoints"]:
        latest = j["checkpoints"][-1]
        src, expected = Path(latest["path"]), latest["sha256"]
    change(d, phase="checking_input")
    digest = compute_file_hash(src)
    if expected and digest != expected:
        raise ValueError("Input or checkpoint changed; refusing to resume")
    if not j["checkpoints"]:
        change(d, source_sha256=digest)
    for i in range(len(j["checkpoints"]), len(j["plan"])):
        stage = dict(j["plan"][i])
        if stage.get("seed"):
            stage["prior_seed"] = j["checkpoints"][-1].get("seed_tag")
            stage["seed_tag"] = "hdseed" + uuid.uuid4().hex
        stem = f"attempt-{j['attempt']}-stage-{i + 1}"
        cp = d / (stem + ".mph")
        progress = d / (stem + ".log")
        change(
            d,
            state="running",
            phase="solving",
            stage_index=i + 1,
            progress_file=progress.name,
            solver_log=str(progress),
        )
        result = execute_java(
            snippet(stage),
            source_model=src,
            output_model=cp,
            standalone=True,
            timeout_sec=j["timeout_sec"],
            process_runner=runner(d, progress),
        )
        if result["source_sha256"] != digest:
            raise ValueError("Solver input changed")
        digest = result["output_sha256"]
        record = dict(index=i + 1, path=str(cp), sha256=digest, saved_at=time.time())
        if stage.get("seed"):
            record["seed_tag"] = stage["seed_tag"]
        if "times" in stage:
            record["time_s"] = stage["times"][-1]
        if "iterations" in stage:
            record["iterations"] = stage["iterations"]
        # Commit a fully published checkpoint even if cancellation arrived during saving.
        with control(d):
            j = read(d)
            j["checkpoints"].append(record)
            write(d, j, phase="checkpointed")
        src = cp
        check(d)
    publish(d, j, src, dest)


def main(job_id: str, attempt: int) -> None:
    d = directory(job_id)
    with file_publish_lock(d / "worker.lock", timeout_sec=10):
        with control(d):
            j = read(d)
            if j["attempt"] != attempt or j["state"] not in ("queued", "cancelling"):
                return
            write(d, j, worker_pid=os.getpid(), phase="waiting_for_solver")
        try:
            # Serialize jobs across output directories, then share the synchronous solver lock.
            lock = Path(j["output_model"]).parent / ".locks" / "comsol_solver.lock"
            with queued(d, root() / "queue.lock"), queued(d, lock):
                solve(d)
        except Exception as exc:
            with control(d):
                j = read(d)
                cancelled = j["state"] == "cancelling" or isinstance(exc, Cancelled)
                write(
                    d,
                    j,
                    state="cancelled" if cancelled else "failed",
                    phase="stopped",
                    error=None if cancelled else f"{type(exc).__name__}: {exc}"[:2048],
                )


if __name__ == "__main__":
    main(sys.argv[1], int(sys.argv[2]))
