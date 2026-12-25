"""Detached job executor for the HydroDisturb COMSOL MCP service."""

from __future__ import annotations

import math
import os
import re
import subprocess
import sys
import threading
import time
import uuid
from contextlib import contextmanager
from pathlib import Path

from ..comsol_java.bridge import compute_file_hash
from ..comsol_java.errors import ComsolError, ModelValidationError
from ..comsol_java.file_transactions import (
    file_publish_lock,
    publish_staging_file,
    task_staging_session,
)
from ..comsol_toolbox.toolbox import execute_java
from . import adaptive_restart, identity, preflight, quality_reader, reference_run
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
    write,
)
from .safety import ERR_INSUFFICIENT_RESOURCES, ERR_MCP_VERSION_MISMATCH, ERR_RESULT_QUALITY_FAILED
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


def runner(d: Path, log: Path, *, measurements: Job | None = None):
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
        timeout = kwargs.get("timeout")
        deadline = time.monotonic() + timeout if timeout is not None else None
        with log.open("wb", buffering=0) as stream, start(cmd, kwargs["cwd"], kwargs.get("env")) as child:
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


_FREE_BDF = """
    if (!"implicit".equals(node.getString("odesolvertype")) ||
            !"bdf".equals(node.getString("timemethod")) ||
            !"free".equals(node.getString("tstepsbdf")) ||
            !"tlist".equals(node.getString("tout")) ||
            !"s".equals(node.getString("tunit")))
        throw new IllegalArgumentException("Requires free BDF with specified output times in seconds");
"""


def _time_tolerance(stage: Job, index: int) -> float:
    """Cap roundoff by both adjacent intervals, including across a restart seam."""
    points = stage.get("timeline", stage["times"])
    t = points[index]
    before = t - points[index - 1] if index else stage.get("left_gap", math.inf)
    after = points[index + 1] - t if index + 1 < len(points) else stage.get("right_gap", math.inf)
    if stage.get("transient_mode") == "replay":
        rounding = 32 * math.ulp(t)
    else:
        rounding = 1e-13 + 32 * sys.float_info.epsilon * abs(t)
    return min(rounding, 0.25 * min(before, after))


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


def _checkpoint_times(stage: Job, log: str) -> Job:
    """Persist measured endpoints only. A missing or ambiguous readback fails closed."""
    matches = re.findall(r"^HYDRO_CHECKPOINT_TIMES=([^\r\n]*)\r?$", log, re.M)
    try:
        (line,) = matches
        count_s, start_s, end_s = line.split()
        count, start, end = int(count_s), float(start_s), float(end_s)
    except ValueError as exc:
        raise ModelValidationError("Missing or invalid checkpoint time readback") from exc
    points = stage.get("timeline", stage["times"])
    target = stage["times"][-1]
    if (
        not 2 <= count <= len(points)
        or points[count - 1] < target
        or not math.isfinite(start)
        or not math.isfinite(end)
        or start >= end
        or abs(start - points[0]) > _time_tolerance(stage, 0)
        or abs(end - points[count - 1]) > _time_tolerance(stage, count - 1)
    ):
        raise ModelValidationError("Checkpoint time readback does not match the requested grid")
    return dict(
        transient_mode=stage.get("transient_mode", "restart"),
        start_time_s=start,
        time_s=end,
        target_time_s=target,
        saved_frames=count,
    )


def _logged_steps(log: str, *, restart_diagnostics: Job | None = None) -> int | None:
    """Count a contiguous COMSOL time-step table, ignoring interpolated outputs.

    The runner may return only a log tail. Omit the diagnostic for truncated
    tables, other formats and multiple sequences. Only publish BDF diagnostics
    after the end marker. Rounded log times cannot locate an output precisely.
    """
    header = "Step Time Stepsize Res Jac Sol Order Tfail NLfail".split()
    in_table = False
    count = 0
    first_dt = 0.0
    first_higher = None
    max_order = tfail = nlfail = 0
    last_time = -math.inf
    for line in log.splitlines():
        if line.startswith("HYDRO_CHECKPOINT_TIMES="):
            if count and restart_diagnostics is not None:
                restart_diagnostics.update(
                    first_accepted_step_s=first_dt,
                    max_order=max_order,
                    time_step_failures=tfail,
                    nonlinear_failures=nlfail,
                )
                if first_higher is not None:
                    restart_diagnostics["first_order_ge_2_step"] = first_higher
            return count or None
        cells = line.split()
        if cells[:3] == header[:3]:
            if cells[:len(header)] != header:
                return None
            in_table = True
        if not in_table or not cells or not cells[0].isascii() or not cells[0].isdigit():
            continue
        if cells[0] == "0" and not count:
            continue
        start = 4 if cells[3:4] == ["out"] else 3
        if (
            cells[0] != str(count + 1)
            or len(cells) < start + 6
            or not all(c.isdigit() for c in cells[start:start + 6])
        ):
            return None
        try:
            t, dt = float(cells[1]), float(cells[2])
        except ValueError:
            return None
        if not math.isfinite(t) or not math.isfinite(dt) or dt <= 0:
            return None
        count += 1
        if restart_diagnostics is not None:
            try:
                order, failures, nonlinear = map(int, cells[start + 3:start + 6])
            except ValueError:
                return None
            if order < 1 or t < last_time or failures < tfail or nonlinear < nlfail:
                # Keep the step count, but suppress inconsistent BDF statistics.
                restart_diagnostics = None
                continue
            if count == 1:
                first_dt = dt
            if order >= 2 and first_higher is None:
                first_higher = count
            max_order = max(max_order, order)
            last_time, tfail, nlfail = t, failures, nonlinear
    return None


def _stage(plan: list[Job], index: int) -> Job:
    """Include adjacent time gaps for validating the first and last output frames."""
    stage = dict(plan[index])
    if "times" in stage and stage.get("transient_mode") != "replay":
        if index and "times" in plan[index - 1]:
            prior = plan[index - 1]["times"]
            stage["left_gap"] = prior[-1] - prior[-2]
        if index + 1 < len(plan):
            following = plan[index + 1]["times"]
            stage["right_gap"] = following[1] - following[0]
    return stage


def _time_settings(stage: Job, points: list[float]) -> str:
    """Use the same start time and step controls as the corresponding continuous run."""
    code = f"""
    node.set("control","user");
    node.set("tlist",{_time_text(points)});
    """
    if stage.get("transient_mode") == "replay" and "max_step_s" not in stage:
        # Plain replay preserves the model author's Variables settings.
        return code
    initial = stage.get("initial_step_s", points[1] - points[0])
    code += f"""
    vars.set("control","user");
    vars.set("cname",new String[]{{"t","timestep"}});
    vars.set("clist",new String[]{{"{points[0]}","{initial}"}});
    """
    if "max_step_s" in stage:
        # Keep the ordinary initial-step request for error control. Only the upper
        # bound varies in time while the restarted integrator rebuilds its history.
        constraint = "const"
        if stage.get("seed") and "bdf_restart_refinement" in stage:
            constraint = "expr"
            expression = adaptive_restart.step_expression(stage)
        code += f"""
        node.set("initialstepbdfactive",true);
        node.set("initialstepbdf","{stage['initial_step_s']}");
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
                Double.parseDouble(node.getString("initialstepbdf"))!={stage['initial_step_s']} ||
                Double.parseDouble(node.getString("maxstepbdf"))!={stage['max_step_s']})
            throw new IllegalStateException("BDF step readback mismatch");
        """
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
    code = _solve_code(stage)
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
    if "study" in stage:
        # An unrelated study may already have a solution in the input MPH.
        return f"""
        var study=model.study("{stage["study"]}");
        study.run();
        boolean hasSolution=false;
        for (String tag:study.getSolverSequences("SolverSequence")) {{
            if (!model.sol(tag).isEmpty()) {{
                hasSolution=true;
                break;
            }}
        }}
        if (!hasSolution) throw new IllegalStateException("No solution for study {stage["study"]}");
        """
    code = 'var sol=model.sol("' + stage["solver"] + '");\n'
    # runAll() can return normally for an empty solver sequence.
    run_and_check = """
    sol.runAll();
    if (sol.isEmpty()) throw new IllegalStateException("No solution for solver " + sol.tag());
    """
    if "seed" not in stage:
        return code + run_and_check
    transient = "times" in stage
    skip_init = transient and stage["seed"] and stage.get("skip_repeated_bdf_init", True)
    kind = "Time" if transient else "Stationary"
    code += f"""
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
    if replay or "max_step_s" in stage:
        code += _FREE_BDF
        if "max_step_s" in stage and (replay or not stage["seed"] or stage.get("require_auto_steps")):
            code += """
            if (!"off".equals(node.getString("initialstepbdfactive")) ||
                    !"auto".equals(node.getString("maxstepconstraintbdf")))
                throw new IllegalArgumentException("BDF limits require automatic initial and maximum steps");
            """
    if replay:
        return code + _replay_code(stage)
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
        code += _time_settings(stage, stage["times"])
        if stage["seed"]:
            # Changing control or the time list must not switch the seed back to
            # automatic selection, even when the saved times themselves are valid.
            code += """
            if (!"sol".equals(vars.getString("initmethod")) ||
                    !seed.equals(vars.getString("initsol")) ||
                    !"current".equals(vars.getString("initsoluse")) ||
                    !"last".equals(vars.getString("solnum")))
                throw new IllegalStateException("Checkpoint last-frame selection readback mismatch");
            """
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
        int groups=0;
        for (String tag:node.feature().tags()) {{
            var group=node.feature(tag);
            if (group.isActive() && group.getType().equals("Segregated")) {{
                group.set("segterm","iter");
                group.set("segiter","{stage["iterations"]}");
                groups++;
            }}
        }}
        if (groups!=1) throw new IllegalArgumentException("Expected one active Segregated solver");
        """
    code += run_and_check
    if skip_init:
        # Report the effective setting after the solve, inside the captured log tail.
        code += """
        if ("bdf".equals(node.getString("timemethod")) && "off".equals(node.getString("consistent")))
            System.out.println("HYDRO_BDF_RESTART=consistent_off");
        """
    if transient:
        code += _time_check(stage)
    return code


def publish(d: Path, j: Job, source: Path, dest: Path) -> None:
    digest = j["checkpoints"][-1]["sha256"]
    report = preflight.check_resources(
        source, dest, None, publish_only=True, **j.get("resource_limits", {})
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


def solve(d: Path) -> None:
    j = check(d)
    verify_accepted_results(j)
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
    trials: list[Job] = []
    while len(j["checkpoints"]) < len(j["plan"]):
        i = len(j["checkpoints"])
        stage = _stage(j["plan"], i)
        choices = stage.get("restart_choices")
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
            stage.update(choices[len(trials)])
        if j.get("quality_checks") and ("solver" in stage or i == len(j["plan"]) - 1):
            stage["quality_checks"] = j["quality_checks"]
        if replay and "times" in stage:
            stage["timeline"] = timeline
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
        report = preflight.check_resources(src, dest, d, process_runner=probe_runner, **limits)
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
        result = execute_java(
            snippet(stage),
            source_model=src,
            output_model=cp,
            standalone=True,
            timeout_sec=j["timeout_sec"],
            process_runner=runner(d, progress, measurements=measurements),
        )
        if result["source_sha256"] != digest:
            raise ModelValidationError("Solver input changed")
        record = dict(
            index=i + 1, attempt=j["attempt"], path=str(cp), sha256=result["output_sha256"],
            saved_at=time.time(), worker_version=identity.SERVER_VERSION,
        )
        record.update(measurements)
        sizes = re.findall(r"(?m)^HYDRO_SOLVER_DOFS=([1-9][0-9]{0,9})\r?$", result.get("log", ""))
        if "solver" in stage and len(sizes) == 1:
            record["solver_dofs"] = int(sizes[0])
        if "peak_working_set_bytes" in record:
            sample = {"peak_bytes": record["peak_working_set_bytes"]}
            if "solver_dofs" in record:
                sample["dofs"] = record["solver_dofs"]
            record["memory_sample"] = sample
        if stage.get("seed"):
            record["seed_tag"] = stage["seed_tag"]
        if "times" in stage:
            record.update(_checkpoint_times(stage, result.get("log", "")))
            diagnostics: Job = {}
            bounded_restart = stage["seed"] and "max_step_s" in stage
            logged_steps = _logged_steps(
                result.get("log", ""), restart_diagnostics=diagnostics if bounded_restart else None
            )
            if logged_steps is not None:
                record["logged_steps"] = logged_steps
            if diagnostics:
                record["bdf_restart_diagnostics"] = diagnostics
            if "max_step_s" in stage:
                record.update(initial_step_s=stage["initial_step_s"], max_step_s=stage["max_step_s"])
            if "bdf_restart_refinement" in stage:
                for key in adaptive_restart.RESTART_FIELDS:
                    if key in stage:
                        record[key] = stage[key]
            if stage["seed"] and "HYDRO_BDF_RESTART=consistent_off" in result.get("log", ""):
                record["bdf_restart_consistent"] = "off"
        if "iterations" in stage:
            record["iterations"] = stage["iterations"]
        if stage.get("quality_checks"):
            previous = None
            if stage.get("seed") and "times" in stage:
                previous = j["checkpoints"][-1].get("quality")
                if not previous:
                    raise ComsolError(ERR_RESULT_QUALITY_FAILED, "Missing previous quality report")
            quality = quality_reader.check_result(
                stage["quality_checks"], progress, result.get("log", ""),
                record.get("saved_frames"), previous,
                stage=stage, reference=reference,
            )
            if choices:
                trials.append(adaptive_restart.trial_record(stage, record, quality, digest))
                record["restart_trials"] = trials
            if not quality["passed"]:
                if choices and len(trials) < len(choices) and adaptive_restart.retryable(quality):
                    change(d, phase="retrying_restart", failed_restart_trials=trials)
                    # The rejected solution never becomes a seed. Retain the log for diagnosis.
                    cp.unlink(missing_ok=True)
                    continue
                change(d, failed_quality=quality, failed_restart_trials=trials or None)
                raise ComsolError(
                    ERR_RESULT_QUALITY_FAILED,
                    "Result did not satisfy acceptance checks. Inspect failed_quality before resuming.",
                )
            record["quality"] = quality
            if reference:
                record["acceptance_sha256"] = reference_run.acceptance_digest(j, record)
        # Commit a fully published checkpoint even if cancellation arrived during saving.
        with control(d):
            j = read(d)
            j["checkpoints"].append(record)
            write(d, j, phase="checkpointed", failed_restart_trials=None)
        src, digest = cp, record["sha256"]
        trials = []
        check(d)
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
            # Serialize jobs across output directories, then share the synchronous solver lock.
            lock = Path(j["output_model"]).parent / ".locks" / "comsol_solver.lock"
            with queued(d, root() / "queue.lock"), queued(d, lock):
                solve(d)
        except Exception as exc:
            with control(d):
                j = read(d)
                cancelled = j["state"] == "cancelling" or isinstance(exc, Cancelled)
                error = {} if cancelled else failure(exc)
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
                write(
                    d,
                    j,
                    state="cancelled" if cancelled else "failed",
                    phase="stopped",
                    **error,
                )


if __name__ == "__main__":
    main(sys.argv[1], int(sys.argv[2]))
