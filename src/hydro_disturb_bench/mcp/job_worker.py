"""Detached job executor for the HydroDisturb COMSOL MCP service."""

from __future__ import annotations

import os
import re
import subprocess
import sys
import threading
import time
import uuid
from contextlib import contextmanager
from io import StringIO
from pathlib import Path

from comsol_mcp_core.job_worker import run_watchdog_analysis, scheduler_slot_context

from ..comsol_java.bridge import compute_file_hash
from ..comsol_java.errors import ComsolError, ModelValidationError
from ..comsol_java.file_transactions import (
    file_publish_lock,
    publish_staging_file,
    task_staging_session,
)
from ..comsol_toolbox.toolbox import execute_java
from . import (
    adaptive_restart,
    backend_reference,
    bdf_tolerance,
    cudss_options,
    fixed_bdf,
    identity,
    preflight,
    quality_reader,
    reference_run,
    restart_fields,
    restart_history,
    restart_minimization,
    restart_variables,
    solver_backend,
    solver_cores,
    startup_sampling,
    stationary,
    trial_resume,
)
from .bdf_steps import logged_steps as _logged_steps
from .checkpoint_series import accepted_log
from .checkpoint_series import checkpoint_times as _checkpoint_times
from .checkpoint_series import stage_grid as _stage
from .checkpoint_series import time_tolerance as _time_tolerance
from .jobs import (
    Job,
    control,
    directory,
    failure,
    load_reference,
    read,
    root,
    tail,
    verify_accepted_results,
    verify_reference_publication,
    verify_restart_logs,
    write,
)
from .safety import ERR_INSUFFICIENT_RESOURCES, ERR_MCP_VERSION_MISMATCH, ERR_RESULT_QUALITY_FAILED
from .windows_gpu import sample_java_gpu
from .windows_peak import java_peak_working_set


class Cancelled(Exception):
    pass


def _check_locked(d: Path) -> Job:
    j = read(d)
    if j["state"] == "cancelling":
        raise Cancelled
    return j


def check(d: Path) -> Job:
    # An open state.json can block another client's os.replace on Windows.
    with control(d):
        return _check_locked(d)


def change(d: Path, **kwargs) -> None:
    with control(d):
        write(d, _check_locked(d), **kwargs)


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


def _solver_tail(log: Path, size: int = 256 * 1024) -> str:
    """Keep metric chunks from displacing checkpoint and BDF markers in the bridge."""
    excerpt = tail(log, size)
    if "HYDRO_METRIC=" not in excerpt:
        return excerpt
    filtered = bytearray()
    with log.open("rb") as stream:
        while line := stream.readline(65536):
            if not line.startswith(b"HYDRO_METRIC="):
                filtered.extend(line)
                if len(filtered) > 2 * size:
                    del filtered[:-size]
    return filtered[-size:].decode("utf-8", "replace")


def runner(
    d: Path, log: Path, *, measurements: Job | None = None, measure_gpu: bool = False, cores: int | None = None,
    gpu_ids: list[int] | None = None,
):
    """Keep the actual javac/JVM handle here. Never kill processes by recorded PID."""

    def start(cmd, cwd, env):
        # Serialise only launch with cancel_job, never the solver's execution.
        with control(d):
            _check_locked(d)
            return subprocess.Popen(
                cmd,
                cwd=cwd,
                env=env,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )

    def run(cmd, **kwargs):
        if Path(cmd[0]).name.lower() not in ("javac", "javac.exe"):
            if cores is not None:
                cmd, kwargs["env"] = solver_cores.launch(cmd, Path(kwargs["cwd"]), kwargs.get("env"), cores)
            if gpu_ids is not None:
                child = dict(os.environ if kwargs.get("env") is None else kwargs["env"])
                child["CUDA_VISIBLE_DEVICES"] = cudss_options.device_mask(gpu_ids)
                kwargs["env"] = child
        timeout = kwargs.get("timeout")
        deadline = time.monotonic() + timeout if timeout is not None else None
        with (
            log.open("wb", buffering=0) as stream,
            start(cmd, kwargs["cwd"], kwargs.get("env")) as child,
            sample_java_gpu(child, cmd[0], measurements, enabled=measure_gpu),
        ):
            # Preserve stdout for the completion marker. COMSOL 6.4 can
            # swallow the marker when ModelUtil uses a separate progress file.
            pump_error: Exception | None = None

            def pump():
                nonlocal pump_error
                try:
                    assert child.stdout is not None
                    while data := child.stdout.read1(65536):
                        pending = memoryview(data)
                        while pending:
                            n = stream.write(pending)
                            if not n:
                                raise OSError("No progress writing the solver log")
                            pending = pending[n:]
                except Exception as exc:
                    # With no pipe reader, a verbose child can block indefinitely.
                    pump_error = exc

            reader = threading.Thread(target=pump, daemon=True)
            try:
                reader.start()
                while child.poll() is None:
                    if pump_error is not None:
                        raise pump_error
                    check(d)
                    interval = 1.0
                    if deadline is not None:
                        remaining = deadline - time.monotonic()
                        if remaining <= 0:
                            raise subprocess.TimeoutExpired(cmd, timeout)
                        interval = min(interval, remaining)
                    try:
                        child.wait(timeout=interval)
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
                if reader.ident is not None:
                    reader.join()
            # A short-lived child can exit before the last write failed.
            if pump_error is not None:
                raise pump_error
            if measurements is not None and child.returncode == 0:
                peak = java_peak_working_set(child, cmd[0])
                if peak is not None:
                    measurements.update(
                        peak_working_set_bytes=peak,
                        peak_working_set_scope="windows_java_process",
                    )
        return subprocess.CompletedProcess(cmd, child.returncode, _solver_tail(log), "")

    return run


def _bdf_guard(*, manual: bool) -> str:
    mode = "manual" if manual else "free"
    return f"""
    if (!"implicit".equals(node.getString("odesolvertype")) ||
            !"bdf".equals(node.getString("timemethod")) ||
            !"{mode}".equals(node.getString("tstepsbdf")) ||
            !"tlist".equals(node.getString("tout")) ||
            !"s".equals(node.getString("tunit")))
        throw new IllegalArgumentException("Requires {mode} BDF with specified output times in seconds");
"""


def _time_text(values: list[float]) -> str:
    """Render ASCII numbers without exceeding the JVM's 65,535-byte constant limit."""
    text = " ".join(map(str, values))
    if len(text) <= 60_000:
        return f'"{text}"'
    # Literal concatenation with + would be folded back into a single oversized string.
    chunks = ",".join(f'"{text[i : i + 60_000]}"' for i in range(0, len(text), 60_000))
    return f'String.join("",{chunks})'


def _time_check(stage: Job, *, previous: bool = False) -> str:
    """Check every saved frame inside execute_java before copying or saving a solution."""
    points = stage.get("timeline", stage["times"])
    required = points.index(stage["times"][-1]) + 1
    tolerances = [_time_tolerance(stage, i) for i in range(len(points))]
    # Parsing strings avoids a bytecode instruction per array entry on long output grids.
    code = f"""
    {{
        double[] requested=java.util.Arrays.stream({_time_text(points)}.split(" "))
                .mapToDouble(Double::parseDouble).toArray();
        double[] tolerance=java.util.Arrays.stream({_time_text(tolerances)}.split(" "))
                .mapToDouble(Double::parseDouble).toArray();
        double[] saved=sol.getPVals();
        if (saved.length<{required} || saved.length>requested.length)
            throw new IllegalStateException("Unexpected checkpoint frame count: "+saved.length);
        for(int i=0;i<saved.length;i++)
            if(!Double.isFinite(saved[i]) || (i>0 && saved[i]<=saved[i-1]) ||
                    Math.abs(saved[i]-requested[i])>tolerance[i])
                throw new IllegalStateException("Unexpected checkpoint time at frame "+(i+1)
                        +": requested "+requested[i]+", saved "+saved[i]);
    """
    if not previous:
        code += """
        System.out.println("HYDRO_CHECKPOINT_TIMES="+saved.length+" "+saved[0]+" "+saved[saved.length-1]);
        """
    return code + "}\n"


def _time_settings(stage: Job, points: list[float]) -> str:
    """Use the same start time and step controls as the corresponding continuous run."""
    code = f"""
    node.set("control","user");
    node.set("tlist",{_time_text(points)});
    """
    code += bdf_tolerance.settings(stage)
    code += bdf_tolerance.segregated(stage, apply=True)
    if (stage.get("transient_mode") == "replay" and "max_step_s" not in stage
            and "bdf_fixed_step_s" not in stage):
        # Plain replay preserves the model author's Variables settings.
        return code
    initial = (
        adaptive_restart.requested_initial_step(stage)
        if "initial_step_s" in stage else points[1] - points[0]
    )
    code += restart_variables.baseline(points[0], initial)
    if "bdf_fixed_step_s" in stage:
        code += fixed_bdf.settings(stage)
    elif "max_step_s" in stage:
        # Trial-specific startup requests never change the continuous baseline.
        constraint = "const"
        if stage.get("seed") and "bdf_restart_refinement" in stage:
            constraint = "expr"
            expression = adaptive_restart.step_expression(stage)
        code += f"""
        node.set("initialstepbdfactive",true);
        node.set("initialstepbdf","{initial}");
        node.set("maxstepconstraintbdf","{constraint}");
        """
        if constraint == "expr":
            code += f"""
            node.set("maxstepexpressionbdf","{expression}");
            if (!"{expression}".equals(node.getString("maxstepexpressionbdf")))
                throw new IllegalStateException("BDF restart expression readback mismatch");
            """
        code += f"""
        node.set("maxstepbdf","{stage['max_step_s']}");
        if (!"on".equals(node.getString("initialstepbdfactive")) ||
                !"{constraint}".equals(node.getString("maxstepconstraintbdf")) ||
                Double.parseDouble(node.getString("initialstepbdf"))!={initial} ||
                Double.parseDouble(node.getString("maxstepbdf"))!={stage['max_step_s']})
            throw new IllegalStateException("BDF step readback mismatch");
        """
        if "restart_initial_step_s" in stage or "bdf_initial_step_s" in stage:
            # COMSOL may append the time unit to the Variables entry on readback.
            code += f"""
            String[] hdInitialValues=vars.getStringArray("clist");
            if (hdInitialValues.length!=hdConstantNames.length)
                throw new IllegalStateException("BDF restart Variables list mismatch");
            String hdFirstStep=hdInitialValues[hdDtIndex].trim();
            if (hdFirstStep.endsWith("[s]"))
                hdFirstStep=hdFirstStep.substring(0,hdFirstStep.length()-3).trim();
            if (Double.parseDouble(hdFirstStep)!={initial})
                throw new IllegalStateException("BDF restart Variables timestep readback mismatch");
            """
    if restart_variables.KEY in stage:
        code += restart_variables.setup(stage)
        code += restart_variables.readback(stage, initial, after=False)
    return code


def _replay_code(stage: Job) -> str:
    """Every prefix starts at the full timeline's origin, including after resume."""
    times = stage["timeline"]
    end = stage["times"][-1]
    required = times.index(end) + 1
    code = _time_settings(stage, times)
    if required < len(times):
        # COMSOL tests the condition before writing the crossing step's interpolated
        # frames. Wait until the *previous* accepted time reaches the checkpoint.
        code += f"""
        for (String sub:node.feature().tags())
            if (node.feature(sub).isActive() && "StopCondition".equals(node.feature(sub).getType()))
                throw new IllegalArgumentException("Replay incompatible with existing stop condition");
        var stop=node.create("hdReplayStop","StopCondition");
        stop.setIndex("stopcondarr","t-timestep>={end}[s]",0);
        stop.setIndex("stopcondActive","on",0);
        stop.setIndex("stopcondterminateon","true",0);
        stop.setIndex("stopconddesc","HydroDisturb checkpoint",0);
        stop.set("storestopcondsol","no");
        """
    return code + """
    sol.runAll();
    if (sol.isEmpty()) throw new IllegalStateException("Empty replay");
    """ + _time_check(stage)


def snippet(stage: Job) -> str:
    code = solver_cores.setup(stage) + _solve_code(stage)
    if stage.get("quality_checks"):
        code += quality_reader.evaluation_code(stage["quality_checks"], study="study" in stage)
    if "solver" in stage:
        # getSize() reads metadata, not the potentially huge solution vector.
        # A study can have multiple sequences and has no single DOF count.
        code += """
        try {
            int[] sizes = sol.getSize();
            if (sizes.length > 0 && sizes[0] > 0)
                System.out.println("HYDRO_SOLVER_DOFS=" + sizes[0]);
        } catch (RuntimeException ignored) {}
        """
    return code


def _solve_code(stage: Job) -> str:
    study = "study" in stage
    backend = stage.get("solver_backend", "cpu")
    options = stage.get(cudss_options.KEY)
    setup = solver_backend.configure(backend, study=study, options=options)
    if study:
        run = "study.runNoGen();" if backend == "cudss" else "study.run();"
        code = f"""
        var study=model.study("{stage["study"]}");
        {setup}
        {run}
        boolean hasSolution=false;
        for (String tag:study.getSolverSequences("All")) {{
            if (model.sol(tag).isAttached() && !model.sol(tag).isEmpty()) hasSolution=true;
        }}
        if (!hasSolution) throw new IllegalStateException("No solution for study {stage["study"]}");
        """
    else:
        code = 'var sol=model.sol("' + stage["solver"] + '");\n'
        code += setup + _run_solver(stage) + bdf_tolerance.readback(stage)
        code += bdf_tolerance.segregated(stage, emit=True)
    return code + solver_backend.readback(study=study, options=options)


def _run_solver(stage: Job) -> str:
    # runAll() can return normally for an empty solver sequence.
    run_and_check = """
    sol.runAll();
    if (sol.isEmpty()) throw new IllegalStateException("No solution for solver " + sol.tag());
    """
    if "seed" not in stage:
        return run_and_check
    transient = "times" in stage
    skip_init = transient and stage["seed"] and stage.get("skip_repeated_bdf_init", True)
    kind = "Time" if transient else "Stationary"
    code = f"""
    String variables=null, step=null;
    for (String tag:sol.feature().tags()) {{
        if (!sol.feature(tag).isActive()) continue;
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
    replay = stage.get("transient_mode") == "replay"
    fixed = "bdf_fixed_step_s" in stage
    if replay or "max_step_s" in stage or fixed or any(k in stage for k in bdf_tolerance.KEYS):
        code += _bdf_guard(manual=fixed and stage["seed"])
        if bdf_tolerance.KEY in stage and stage["seed"]:
            code += bdf_tolerance.check(stage)
        if stage["seed"]:
            code += bdf_tolerance.segregated(stage)
        if fixed and stage["seed"]:
            code += fixed_bdf.settings(stage, check_only=True)
        if (fixed or "max_step_s" in stage) and (replay or not stage["seed"] or stage.get("require_auto_steps")):
            code += """
            if (!"off".equals(node.getString("initialstepbdfactive")) ||
                    !"auto".equals(node.getString("maxstepconstraintbdf")))
                throw new IllegalArgumentException("BDF limits require automatic initial and maximum steps");
            """
    manages_constants = transient and (not replay or fixed or "max_step_s" in stage)
    if manages_constants:
        code += restart_variables.CAPTURE
    if replay and not fixed:
        code += _replay_code(stage)
        return code + ("hdVerifyConstants.run();\n" if manages_constants else "")
    if stage["seed"]:
        code += 'if (sol.isEmpty()) throw new IllegalStateException("Empty checkpoint");\n'
        if transient:
            # Recheck older checkpoints too, including frames saved by a previous worker.
            prior = stage.get("prior_stage")
            if prior is None or prior["times"][-1] != stage["times"][0]:
                raise ModelValidationError("Checkpoint end time does not match restart time")
            code += _time_check(prior, previous=True)
        code += """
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
        code += _time_settings(stage, stage.get("timeline", stage["times"]))
        if skip_init:
            # Repeating backward Euler initialization changes the algebraic fields
            # (notably pressure) at the shared time even with an exact solution seed.
            code += """
            if ("bdf".equals(node.getString("timemethod")) &&
                    "bweuler".equals(node.getString("consistent"))) {
                node.set("consistent","off");
                if (!"off".equals(node.getString("consistent")))
                    throw new IllegalStateException("Could not disable repeated BDF initialization");
            }
            """
    else:
        code += f"""
        int groups=0, activeSteps=0;
        String batchGroup=null;
        for (String tag:node.feature().tags()) {{
            var group=node.feature(tag);
            if (group.isActive() && group.getType().equals("Segregated")) {{
                batchGroup=tag;
                for (String part:group.feature().tags()) {{
                    var sub=group.feature(part);
                    if (sub.isActive() && "SegregatedStep".equals(sub.getType())) activeSteps++;
                }}
                group.set("segterm","iter");
                group.set("segiter","{stage["iterations"]}");
                if (!"iter".equals(group.getString("segterm")) ||
                        group.getInt("segiter")!={stage["iterations"]})
                    throw new IllegalStateException("Stationary batch iteration readback mismatch");
                groups++;
            }}
        }}
        if (groups!=1) throw new IllegalArgumentException("Expected one active Segregated solver");
        if (activeSteps==0) throw new IllegalArgumentException("No active SegregatedStep");
        """
    if stage["seed"]:
        # Verify after all controls have been set. Repeating an unseeded batch
        # could otherwise look like zero change between two stationary results.
        code += """
        if (!"sol".equals(vars.getString("initmethod")) ||
                !seed.equals(vars.getString("initsol")) ||
                !"current".equals(vars.getString("initsoluse")) ||
                !"last".equals(vars.getString("solnum")))
            throw new IllegalStateException("Checkpoint last-frame selection readback mismatch");
        """
    code += restart_history.snippet(stage) if restart_history.KEY in stage else run_and_check
    if manages_constants:
        code += "hdVerifyConstants.run();\n"
    if restart_variables.KEY in stage:
        code += restart_variables.readback(stage, adaptive_restart.requested_initial_step(stage), after=True)
    if not transient:
        code += f"""
        var acceptedGroup=node.feature(batchGroup);
        if (!acceptedGroup.isActive() || !"iter".equals(acceptedGroup.getString("segterm")) ||
                acceptedGroup.getInt("segiter")!={stage["iterations"]})
            throw new IllegalStateException("Stationary batch iteration settings changed during solve");
        """
    if skip_init:
        # Report the effective setting after the solve, inside the captured log tail.
        code += """
        if ("bdf".equals(node.getString("timemethod")) && "off".equals(node.getString("consistent")))
            System.out.println("HYDRO_BDF_RESTART=consistent_off");
        """
    if transient:
        if fixed:
            code += fixed_bdf.settings(stage, check_only=True)
            if fixed_bdf.ORDER in stage:
                code += f'System.out.println("{fixed_bdf.MARKER}"+node.getString("bdforder"));\n'
        code += _time_check(stage)
        if restart_fields.KEY in stage:
            code += restart_fields.snippet(
                stage[restart_fields.KEY], _time_tolerance(stage, 0), stage.get(restart_fields.LIMITS),
            )
    return code


def publish(d: Path, j: Job, source: Path, dest: Path) -> None:
    digest = j["checkpoints"][-1]["sha256"]
    report = preflight.check_resources(
        source, dest, None, publish_only=True,
        solver_backend=j.get("solver_backend", "cpu"), **j.get("resource_limits", {})
    )
    if not report["ready"]:
        change(d, phase="preflight", preflight=report)
        raise ComsolError(
            ERR_INSUFFICIENT_RESOURCES, "Publication disk check failed", "; ".join(report["blockers"])
        )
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
                raise ModelValidationError("Final checkpoint digest mismatch")
            change(d, state="publishing", phase="commit")
            publish_staging_file(tmp, dest, stage_id, allow_overwrite=False)
        finally:
            tmp.unlink(missing_ok=True)
    change(d, state="succeeded", phase="done", output_sha256=digest)


def _verify_winner(d: Path, job: Job, record: Job) -> None:
    """An earlier winning output may have been waiting through several later solves."""
    number = record["index"]
    stage = job["plan"][number - 1]
    path = accepted_log(d, record, number, job["attempt"])
    model = Path(record["path"])
    if model.is_symlink() or not model.is_file() or compute_file_hash(model) != record["sha256"]:
        raise ModelValidationError("Selected restart output changed before acceptance")
    solver_backend.verify_saved_log(record, path)
    reference_run.verify_fixed_log(stage, record, path)
    try:
        with path.open("rb") as stream:
            reference_run.verified_window(
                stream, stage, job["quality_checks"], record["saved_frames"],
                record["quality"]["series_sha256"], 0, 0, 1,
            )
    except (ValueError, KeyError) as exc:
        raise ModelValidationError("Selected restart series changed before acceptance") from exc


def solve(d: Path) -> None:
    pending: set[Path] = set()
    try:
        _solve(d, pending)
    finally:
        # Only uncommitted outputs created by this worker. Preserve diagnostic logs.
        for path in pending:
            path.unlink(missing_ok=True)


def _solve(d: Path, pending: set[Path]) -> None:
    j = check(d)
    verify_accepted_results(j)
    verify_restart_logs(d, j)
    verify_reference_publication(d, j)
    if len(j["checkpoints"]) < len(j["plan"]) and (
        j.get("worker_version_match") is False or identity.server_identity()["restart_required"]
    ):
        raise ComsolError(
            ERR_MCP_VERSION_MISMATCH,
            "MCP changed before solving. Reconnect hydro_comsol and preview resume_job.",
        )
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
        raise ModelValidationError("Input or checkpoint changed; refusing to resume")
    if not j["checkpoints"]:
        change(d, source_sha256=digest)
    reference = load_reference(j) if len(j["checkpoints"]) < len(j["plan"]) else None
    replay = j["plan"][-1].get("transient_mode") == "replay"
    if replay:
        # Reconstruct one timeline instead of persisting a copy per checkpoint.
        segments = [item["times"] for item in j["plan"] if "times" in item]
        timeline = [segments[0][0]] + [t for segment in segments for t in segment[1:]]
        first = len(j["plan"]) - len(segments)
        original_digest = j.get("source_sha256") if j["checkpoints"] else digest
    trials = trial_resume.restore(d, j, reference)
    trial_hashes = list(j.get("restart_trial_resume", {}).get("log_sha256", []))
    best: Job | None = None
    while len(j["checkpoints"]) < len(j["plan"]):
        i = len(j["checkpoints"])
        stage = _stage(j["plan"], i)
        choices = stage.get("restart_choices")
        minimizing = restart_minimization.POLICY in stage
        if choices:
            check(d)
            if not reference or not stage.get("seed") or not j.get("quality_checks"):
                raise ModelValidationError("BDF trials require a reference-checked restart")
            if identity.server_identity()["restart_required"]:
                raise ComsolError(ERR_MCP_VERSION_MISMATCH, "MCP changed during BDF trials")
            if compute_file_hash(src) != digest:
                raise ModelValidationError("Checkpoint changed before BDF trial")
            if trials:
                reference = load_reference(j)
            choice = adaptive_restart.next_choice(stage, trials, j["quality_checks"])
            if choice is None:
                raise ModelValidationError("No matching BDF restart candidate for this trial")
            stage.update(choice)
        if j.get("quality_checks") and ("solver" in stage or i == len(j["plan"]) - 1):
            stage["quality_checks"] = j["quality_checks"]
        if replay and "times" in stage:
            stage["timeline"] = timeline
            if "bdf_fixed_step_s" in stage:
                # Manual steps land on every output. End exactly at the checkpoint
                # without the extra crossing step used by free-BDF StopCondition.
                stage["timeline"] = timeline[: timeline.index(stage["times"][-1]) + 1]
            if first:
                base = j["checkpoints"][first - 1]
                src, expected = Path(base["path"]), base["sha256"]
            else:
                src, expected = Path(j["source_model"]), original_digest
            digest = compute_file_hash(src)
            if digest != expected:
                raise ModelValidationError("Replay input or study checkpoint changed")
        if stage.get("seed"):
            if "times" in stage:
                stage["prior_stage"] = _stage(j["plan"], i - 1)
            stage["prior_seed"] = j["checkpoints"][-1].get("seed_tag")
            if stage["prior_seed"] is not None and (
                not isinstance(stage["prior_seed"], str)
                or not re.fullmatch(r"hdseed[0-9a-f]{32}", stage["prior_seed"])
            ):
                raise ModelValidationError("Invalid prior checkpoint seed tag")
            stage["seed_tag"] = "hdseed" + uuid.uuid4().hex
        stem = f"attempt-{j['attempt']}-stage-{i + 1}"
        if choices:
            stem += f"-trial-{len(trials) + 1}"
        cp = d / (stem + ".mph")
        progress = d / (stem + ".log")
        limits = j.get("resource_limits", {})
        probe_runner = None
        if limits.get("license_check", "off") != "off":
            change(d, phase="checking_license", stage_index=i + 1)
            probe_runner = runner(d, d / (stem + "-license.log"))
        report = preflight.check_resources(
            src, dest, d, process_runner=probe_runner,
            solver_backend=j.get("solver_backend", "cpu"), **limits
        )
        if not report["ready"]:
            change(
                d, phase="preflight", stage_index=i + 1, preflight=report,
                solver_log=None, progress_file=progress.name,
            )
            raise ComsolError(
                preflight.failure_code(report), "Stage preflight failed", "; ".join(report["blockers"])
            )
        change(
            d,
            state="running",
            phase="solving",
            preflight=report,
            stage_index=i + 1,
            progress_file=progress.name,
            solver_log=str(progress),
        )
        measurements: Job = {}
        with scheduler_slot_context(d.name, j):
            result = execute_java(
                snippet(stage),
                source_model=src,
                output_model=cp,
                standalone=True,
                timeout_sec=j["timeout_sec"],
                process_runner=runner(
                    d, progress, measurements=measurements,
                    measure_gpu=stage.get("solver_backend") == "cudss",
                    cores=stage.get(solver_cores.KEY),
                    gpu_ids=stage.get(cudss_options.KEY, {}).get("gpu_ids"),
                ),
            )
        run_watchdog_analysis(progress, stage=stage)
        if choices:
            pending.add(cp)
        if result["source_sha256"] != digest:
            raise ModelValidationError("Solver input changed")
        record = dict(
            index=i + 1, attempt=j["attempt"], path=str(cp), sha256=result["output_sha256"],
            saved_at=time.time(), worker_version=identity.SERVER_VERSION,
            solver_backend=stage.get("solver_backend", "cpu"),
        )
        record.update(measurements)
        record["solver_backend_evidence"], controls = solver_backend.runtime_readback(
            progress, record["solver_backend"], result.get("log", ""), requested_cores=stage.get(solver_cores.KEY),
            require_log=any(k in stage for k in (cudss_options.KEY, restart_fields.KEY, *bdf_tolerance.KEYS)),
        )
        cudss_options.verify_marker(stage, controls)
        if cudss_options.KEY in stage:
            record[cudss_options.KEY] = stage[cudss_options.KEY]
        if solver_cores.KEY in stage:
            record.update(solver_cores=stage[solver_cores.KEY], solver_cores_evidence=solver_cores.PROOF)
        record.update(bdf_tolerance.verify_marker(stage, controls))
        record.update(restart_variables.verify_marker(stage, controls))
        record["solver_backend_direct_nodes"] = solver_backend.direct_count(controls, record["solver_backend"])
        record["solver_backend_routes"] = solver_backend.route_report(controls)
        size = solver_backend.dof_count(controls)
        if restart_fields.KEY in stage:
            record[restart_fields.KEY] = stage[restart_fields.KEY]
        for key in (restart_fields.LIMITS, restart_fields.PIN, restart_history.PIN):
            if key in stage:
                record[key] = stage[key]
        record.update(restart_fields.readback(stage, controls, size))
        record.update(restart_history.readback(stage, controls))
        if "solver" in stage and size is not None:
            record["solver_dofs"] = size
        if (
            record["solver_backend_evidence"] == "cudss_log_and_settings"
            and record.get("gpu_memory_sampled_peak_bytes", 0) > 0
            and not record.get("gpu_memory_sampling_error")
        ):
            gpu_sample = {"gpu_peak_bytes": record["gpu_memory_sampled_peak_bytes"]}
            if "solver_dofs" in record:
                gpu_sample["dofs"] = record["solver_dofs"]
            record["gpu_memory_sample"] = gpu_sample
        if "peak_working_set_bytes" in record:
            sample = {"peak_bytes": record["peak_working_set_bytes"]}
            if "solver_dofs" in record:
                sample["dofs"] = record["solver_dofs"]
            record["memory_sample"] = sample
        if stage.get("seed"):
            record["seed_tag"] = stage["seed_tag"]
            record["seed_verified"] = True
        if "times" in stage:
            record.update(_checkpoint_times(stage, controls))
            if "bdf_fixed_step_s" in stage:
                record.update(fixed_bdf.verify(stage, progress))
            else:
                diagnostics: Job = {}
                bounded_restart = stage["seed"] and "max_step_s" in stage
                inspect_start = bounded_restart or "bdf_initial_step_s" in stage
                # The bridge returns only the tail. Use the same complete file as
                # runtime_readback, falling back for runners without a progress file.
                with (
                    progress.open("r", encoding="utf-8", errors="replace")
                    if progress.is_file() else StringIO(result.get("log", ""))
                ) as stream:
                    logged_steps = _logged_steps(
                        stream, restart_diagnostics=diagnostics if inspect_start else None
                    )
                if logged_steps is not None:
                    record["logged_steps"] = logged_steps
                if diagnostics and bounded_restart:
                    record["bdf_restart_diagnostics"] = diagnostics
                if "bdf_initial_step_s" in stage:
                    record.update(
                        bdf_initial_step_s=stage["bdf_initial_step_s"],
                        bdf_steps_per_interval=stage["bdf_steps_per_interval"],
                    )
                    if diagnostics:
                        record["first_accepted_step_s"] = diagnostics["first_accepted_step_s"]
            if "max_step_s" in stage:
                record.update(initial_step_s=stage["initial_step_s"], max_step_s=stage["max_step_s"])
            if "bdf_restart_refinement" in stage:
                for key in adaptive_restart.RESTART_FIELDS:
                    if key in stage:
                        record[key] = stage[key]
            if stage["seed"] and "HYDRO_BDF_RESTART=consistent_off" in controls.splitlines():
                record["bdf_restart_consistent"] = "off"
        if "iterations" in stage:
            record["iterations"] = stage["iterations"]
        record["solver_backend_sha256"] = solver_backend.evidence_digest(record)
        solver_backend.verify_routes(record, required=True)
        if j.get("reference_mode") == "backend":
            if not progress.is_file() or progress.is_symlink():
                raise ModelValidationError("Missing backend comparison log")
            backend_reference.check_result(j["reference"], record)
        prior_solver = j["checkpoints"][-1] if i and "solver" in j["plan"][i - 1] else None
        solver_backend.check_assignment(j, stage, record["solver_backend_routes"], prior_solver)
        if restart_fields.LIMITS in stage and not stage.get("quality_checks"):
            fields_only = restart_fields.assess(stage, record, {"passed": True, "checks": []})
            if not fields_only["passed"]:
                change(d, failed_quality=fields_only)
                raise ComsolError(
                    ERR_RESULT_QUALITY_FAILED,
                    "Restart field limits exceeded. Inspect failed_quality before resuming.",
                )
        if stage.get("quality_checks"):
            previous = None
            if stage.get("seed") and "times" in stage:
                previous = j["checkpoints"][-1].get("quality")
                if not previous:
                    raise ComsolError(ERR_RESULT_QUALITY_FAILED, "Missing previous quality report")
            compare_batches = "iterations" in stage and stationary.enabled(stage["quality_checks"])
            quality = quality_reader.check_result(
                stage["quality_checks"], progress, result.get("log", ""),
                1 if compare_batches else record.get("saved_frames"), previous,
                stage=stage, reference=reference,
            )
            if compare_batches:
                prior = j["checkpoints"][-1].get("quality") if stage.get("seed") else None
                if stage.get("seed") and not prior:
                    raise ModelValidationError("Missing previous stationary batch evidence")
                stationary.assess_changes(
                    stage["quality_checks"], quality, prior, final=i == len(j["plan"]) - 1,
                )
            quality = restart_fields.assess(stage, record, quality)
            binding = {}
            if choices:
                trials.append(adaptive_restart.trial_record(stage, record, quality, digest))
                record["restart_trials"] = trials
                if not quality["passed"] or minimizing:
                    # An inline-only diagnostic can never be recovered as a complete trial log.
                    trial_hashes.append(compute_file_hash(progress) if progress.is_file() else None)
                    binding = trial_resume.record_evidence(j, trials, trial_hashes)
            if minimizing and (quality["passed"] or adaptive_restart.retryable(quality)):
                # Retain only the best eligible MPH. Keep all ordered trial receipts
                # and always start the next trial at the original checkpoint.
                selected = restart_minimization.winner(stage, trials, stage["quality_checks"])
                if selected == len(trials):
                    record.update(accepted_trial=selected, quality=quality)
                    best = record
                for path in pending.copy():
                    if best is None or path != Path(best["path"]):
                        path.unlink(missing_ok=True)
                        pending.remove(path)
                if adaptive_restart.next_choice(stage, trials, stage["quality_checks"]):
                    change(d, phase="comparing_restarts", pending_restart_trials=trials, **binding)
                    continue
                if best is not None:
                    record = best
                    cp = Path(record["path"])
                    progress = cp.with_suffix(".log")
                    quality = record["quality"]
                    _verify_winner(d, j, record)
            if not quality["passed"]:
                if (
                    choices and not minimizing and adaptive_restart.retryable(quality)
                    and adaptive_restart.next_choice(stage, trials, stage["quality_checks"])
                ):
                    change(d, phase="retrying_restart", failed_restart_trials=trials, **binding)
                    # The rejected solution never becomes a seed. Retain the log for diagnosis.
                    cp.unlink(missing_ok=True)
                    pending.discard(cp)
                    continue
                # With no candidate list there is no trial receipt for this rejected stage.
                if not choices and restart_fields.RESULT in record:
                    quality = {**quality, restart_fields.RESULT: record[restart_fields.RESULT]}
                change(
                    d, failed_quality=quality, failed_restart_trials=trials or None,
                    pending_restart_trials=None, **binding,
                )
                raise ComsolError(
                    ERR_RESULT_QUALITY_FAILED,
                    "Result did not satisfy acceptance checks. Inspect failed_quality before resuming.",
                )
            record["quality"] = quality
            if "restart_trial_resume" in j:
                record["restart_trial_resume"] = j["restart_trial_resume"]
                trial_resume.verify_logs(d, record, j)
            if "times" in stage:
                record["quality_binding_version"] = 2
            key = "acceptance_sha256" if reference else "quality_sha256"
            record[key] = reference_run.acceptance_digest(j, record)
        # Commit a fully published checkpoint even if cancellation arrived during saving.
        with control(d):
            j = _check_locked(d) if minimizing else read(d)
            j["checkpoints"].append(record)
            trial_resume.clear(j)
            changes = {}
            if minimizing:
                changes.update(pending_restart_trials=None, progress_file=progress.name, solver_log=str(progress))
            write(d, j, phase="checkpointed", failed_restart_trials=None, **changes)
            pending.discard(cp)
        src, digest = cp, record["sha256"]
        trials = []
        trial_hashes = []
        best = None
        check(d)
    verify_accepted_results(j)
    if (
        j.get("reference_job_id") or restart_fields.KEY in j or solver_cores.KEY in j or cudss_options.KEY in j
        or startup_sampling.KEY in j
        or fixed_bdf.ORDER in j
        or any(k in j for k in bdf_tolerance.KEYS)
        or any("restart_trial_resume" in cp for cp in j["checkpoints"])
    ):
        verify_restart_logs(d, j)
    verify_reference_publication(d, j)
    publish(d, j, src, dest)


def main(job_id: str, attempt: int) -> None:
    d = directory(job_id)
    with file_publish_lock(d / "worker.lock", timeout_sec=10):
        with control(d):
            j = read(d)
            if j["attempt"] != attempt or j["state"] not in ("queued", "cancelling"):
                return
            expected = j.get("mcp_source_sha256")
            actual = identity.SOURCE_SHA256
            # Older launchers did not record a digest. Leave their provenance unknown.
            match = expected == actual if expected and actual else None
            write(
                d, j, worker_pid=os.getpid(), phase="waiting_for_solver",
                worker_version=identity.SERVER_VERSION, worker_version_match=match,
            )
        try:
            # Brief queue.lock admission check, then per-destination lock so distinct models run concurrently across NUMA slots.
            lock = Path(j["output_model"]).parent / ".locks" / "comsol_solver.lock"
            with queued(d, root() / "queue.lock"):
                pass
            with queued(d, lock):
                solve(d)
        except Exception as exc:
            with control(d):
                j = read(d)
                cancelled = j["state"] == "cancelling" or isinstance(exc, Cancelled)
                error = {} if cancelled else failure(exc)
                wd_report = None
                if not cancelled and j.get("progress_file"):
                    wd_report = run_watchdog_analysis(d / j["progress_file"], error=error)
                if wd_report is not None:
                    error["watchdog_diagnosis"] = wd_report
                symptoms = (error.get("job_diagnosis") or {}).get("symptoms", [])
                remaining = j["plan"][len(j["checkpoints"]):]
                if (
                    "bdf_settings_conflict" in symptoms
                    and remaining and remaining[0].get("require_auto_steps")
                ):
                    # The model rejected a newly requested cap. Do not pin a stopped
                    # job to that incompatible override on all subsequent retries.
                    error["job_diagnosis"]["rejected_bdf_steps_per_interval"] = remaining[0][
                        "bdf_steps_per_interval"
                    ]
                    for stage in remaining:
                        for key in (
                            "require_auto_steps", "initial_step_s", "max_step_s", "bdf_steps_per_interval",
                            "bdf_restart_refinement", "bdf_restart_window_s",
                            "restart_max_step_s", "restart_until_s",
                        ):
                            stage.pop(key, None)
                if j.get("pending_restart_trials"):
                    # Once stopped there is no in-memory winner to resume from.
                    error.update(failed_restart_trials=j["pending_restart_trials"], pending_restart_trials=None)
                write(
                    d,
                    j,
                    state="cancelled" if cancelled else "failed",
                    phase="stopped",
                    **error,
                )


if __name__ == "__main__":
    main(sys.argv[1], int(sys.argv[2]))
