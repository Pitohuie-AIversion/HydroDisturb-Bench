"""Shared detached job executor core + optional M4 scheduler / M5 watchdog hooks."""

from __future__ import annotations

import inspect
import math
import os
import re
import subprocess
import sys
import threading
import time
import uuid
from collections.abc import Callable
from contextlib import contextmanager
from pathlib import Path
from typing import Any

from . import adaptive_restart as _default_adaptive_restart
from . import cudss_options
from . import reference_run as _default_reference_run
from . import trial_resume as _default_trial_resume
from .compatibility import PROFILE_64, ComsolVersionProfile, get_profile
from .errors import ComsolError, ModelValidationError
from .file_transactions import (
    compute_file_hash,
    file_publish_lock,
    publish_staging_file,
    task_staging_session,
)
from .jobs import Job, control, failure, read, tail, write
from .safety import (
    ERR_INSUFFICIENT_RESOURCES,
    ERR_MCP_VERSION_MISMATCH,
    ERR_RESULT_QUALITY_FAILED,
)
from .windows_peak import java_peak_working_set


class Cancelled(Exception):
    pass


def _load_scheduler() -> Any | None:
    try:
        from . import scheduler as _sched

        return _sched
    except ImportError:
        return None


def _load_watchdog() -> Any | None:
    try:
        from . import watchdog as _wd

        return _wd
    except ImportError:
        return None


def _resolve_profile(job: Job, profile: ComsolVersionProfile | None) -> ComsolVersionProfile:
    if profile is not None:
        return profile
    ver = str(job.get("comsol_major_version") or "").strip() if isinstance(job, dict) else ""
    if ver:
        try:
            return get_profile(ver)
        except (KeyError, ValueError):
            pass
    return PROFILE_64


@contextmanager
def scheduler_slot_context(
    job_id: str,
    job: Job,
    *,
    profile: ComsolVersionProfile | None = None,
):
    """Optionally acquire/release an M4 scheduler NUMA slot and apply NUMA env post-slot."""
    sched = _load_scheduler()
    acquire = getattr(sched, "acquire_slot", None) if sched is not None else None
    release = getattr(sched, "release_slot", None) if sched is not None else None
    get_cfg = getattr(sched, "get_numa_runtime_config", None) if sched is not None else None

    slot = None
    if callable(acquire):
        acq_kwargs: dict[str, Any] = {"job_id": job_id, "job": job}
        try:
            params = inspect.signature(acquire).parameters
            if "wait" in params:
                acq_kwargs["wait"] = True
        except (TypeError, ValueError):
            pass
        slot = acquire(**acq_kwargs)

    saved_env: dict[str, str | None] = {}
    try:
        if slot is not None and callable(get_cfg):
            target_profile = _resolve_profile(job, profile)
            cfg_kwargs: dict[str, Any] = {
                "job_id": job_id,
                "profile": target_profile,
            }
            try:
                cfg_params = inspect.signature(get_cfg).parameters
                if "slot" in cfg_params:
                    cfg_kwargs["slot"] = slot
                if "threads" in cfg_params and isinstance(slot, dict) and slot.get("threads"):
                    cfg_kwargs["threads"] = int(slot["threads"])
                if "base_env" in cfg_params:
                    cfg_kwargs["base_env"] = os.environ
            except (TypeError, ValueError):
                pass
            cfg = get_cfg(**cfg_kwargs)
            if isinstance(cfg, dict):
                for key, val in cfg.items():
                    if val is not None:
                        k_str = str(key)
                        if k_str not in saved_env:
                            saved_env[k_str] = os.environ.get(k_str)
                        os.environ[k_str] = str(val)
        yield slot
    finally:
        for k_str, prev in saved_env.items():
            if prev is None:
                os.environ.pop(k_str, None)
            else:
                os.environ[k_str] = prev
        if slot is not None and callable(release):
            release(slot)


def run_watchdog_analysis(
    log_path: Path,
    *,
    stage: Job | None = None,
    error: Job | None = None,
) -> Job | None:
    """Optionally run M5 watchdog log analysis on completion or failure."""
    wd = _load_watchdog()
    fn = getattr(wd, "analyze_job_log", None) if wd is not None else None
    if not callable(fn):
        return None
    try:
        return fn(log_path, stage=stage, error=error)
    except Exception:
        return None


def check_locked(d: Path) -> Job:
    j = read(d)
    if j["state"] == "cancelling":
        raise Cancelled
    return j


def check(d: Path) -> Job:
    with control(d):
        return check_locked(d)


def change(d: Path, **kwargs: Any) -> None:
    with control(d):
        write(d, check_locked(d), **kwargs)


@contextmanager
def queued(d: Path, path: Path, *, check_fn: Callable[[Path], Job] = check):
    while True:
        check_fn(d)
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


def solver_tail(
    log: Path,
    size: int = 256 * 1024,
    *,
    profile: ComsolVersionProfile = PROFILE_64,
    tail_fn: Callable[[Path, int], str] = tail,
) -> str:
    """Keep metric chunks from displacing checkpoint and BDF markers in the bridge."""
    excerpt = tail_fn(log, size)
    marker = profile.metric_marker
    if marker not in excerpt:
        return excerpt
    marker_bytes = marker.encode("ascii")
    filtered = bytearray()
    with log.open("rb") as stream:
        while line := stream.readline(65536):
            if not line.startswith(marker_bytes):
                filtered.extend(line)
                if len(filtered) > 2 * size:
                    del filtered[:-size]
    return filtered[-size:].decode("utf-8", "replace")


def runner_impl(
    d: Path,
    log: Path,
    *,
    measurements: Job | None = None,
    gpu_ids: list[int] | None = None,
    profile: ComsolVersionProfile = PROFILE_64,
    check_locked_fn: Callable[[Path], Job] = check_locked,
    check_fn: Callable[[Path], Job] = check,
    subprocess_mod: Any = subprocess,
    time_mod: Any = time,
    tail_fn: Callable[[Path, int], str] = tail,
    peak_fn: Callable[..., int | None] = java_peak_working_set,
) -> Callable[..., subprocess.CompletedProcess]:
    """Keep the actual JVM handle here. Never kill processes by recorded PID."""

    def start(cmd, cwd, env):
        with control(d):
            check_locked_fn(d)
            return subprocess_mod.Popen(
                cmd,
                cwd=cwd,
                env=env,
                stdin=subprocess_mod.DEVNULL,
                stdout=subprocess_mod.PIPE,
                stderr=subprocess_mod.STDOUT,
                creationflags=getattr(subprocess_mod, "CREATE_NO_WINDOW", 0),
            )

    def run(cmd, **kwargs):
        if gpu_ids is not None and Path(cmd[0]).name.lower() not in ("javac", "javac.exe"):
            child = dict(os.environ if kwargs.get("env") is None else kwargs["env"])
            child["CUDA_VISIBLE_DEVICES"] = cudss_options.device_mask(gpu_ids)
            kwargs["env"] = child
        timeout = kwargs.get("timeout")
        deadline = time_mod.monotonic() + timeout if timeout is not None else None
        with log.open("wb", buffering=0) as stream, start(cmd, kwargs["cwd"], kwargs.get("env")) as child:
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
                    pump_error = exc

            reader = threading.Thread(target=pump, daemon=True)
            try:
                reader.start()
                while child.poll() is None:
                    if pump_error is not None:
                        raise pump_error
                    check_fn(d)
                    interval = 1.0
                    if deadline is not None:
                        remaining = deadline - time_mod.monotonic()
                        if remaining <= 0:
                            raise subprocess_mod.TimeoutExpired(cmd, timeout)
                        interval = min(interval, remaining)
                    try:
                        child.wait(timeout=interval)
                    except subprocess_mod.TimeoutExpired:
                        continue
            finally:
                if child.poll() is None:
                    child.terminate()
                    try:
                        child.wait(timeout=10)
                    except subprocess_mod.TimeoutExpired:
                        child.kill()
                        child.wait()
                if reader.ident is not None:
                    reader.join()
            if pump_error is not None:
                raise pump_error
            if measurements is not None and child.returncode == 0:
                peak = peak_fn(child, cmd[0])
                if peak is not None:
                    measurements.update(
                        peak_working_set_bytes=peak,
                        peak_working_set_scope="windows_java_process",
                    )
        return subprocess_mod.CompletedProcess(
            cmd,
            child.returncode,
            solver_tail(log, profile=profile, tail_fn=tail_fn),
            "",
        )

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
    text = " ".join(map(str, values))
    if len(text) <= 60_000:
        return f'"{text}"'
    sb = "new StringBuilder()"
    for i in range(0, len(text), 60_000):
        sb += f'.append("{text[i : i + 60_000]}")'
    return sb + ".toString()"


def _time_check(stage: Job, *, previous: bool = False, profile: ComsolVersionProfile = PROFILE_64) -> str:
    points = stage.get("timeline", stage["times"])
    required = points.index(stage["times"][-1]) + 1
    tolerances = [_time_tolerance(stage, i) for i in range(len(points))]
    code = f"""
    {{
        String[] reqParts = {_time_text(points)}.split(" ");
        double[] requested = new double[reqParts.length];
        for (int i = 0; i < reqParts.length; i++) requested[i] = Double.parseDouble(reqParts[i]);
        String[] tolParts = {_time_text(tolerances)}.split(" ");
        double[] tolerance = new double[tolParts.length];
        for (int i = 0; i < tolParts.length; i++) tolerance[i] = Double.parseDouble(tolParts[i]);
        double[] saved = sol.getPVals();
        if (saved.length < {required} || saved.length > requested.length)
            throw new IllegalStateException("Unexpected checkpoint frame count: " + saved.length);
        for (int i = 0; i < saved.length; i++)
            if (!Double.isFinite(saved[i]) || (i > 0 && saved[i] <= saved[i - 1]) ||
                    Math.abs(saved[i] - requested[i]) > tolerance[i])
                throw new IllegalStateException("Unexpected checkpoint time at frame " + (i + 1)
                        + ": requested " + requested[i] + ", saved " + saved[i]);
    """
    if not previous:
        code += f"""
        System.out.println("{profile.checkpoint_times_marker}" + saved.length + " " + saved[0] + " " + saved[saved.length - 1]);
        """
    return code + "}\n"


def checkpoint_times(
    stage: Job,
    log: str,
    *,
    profile: ComsolVersionProfile = PROFILE_64,
) -> Job:
    marker = re.escape(profile.checkpoint_times_marker)
    matches = re.findall(rf"^{marker}([^\r\n]*)\r?$", log, re.M)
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


def logged_steps(
    log: str,
    *,
    restart_diagnostics: Job | None = None,
    profile: ComsolVersionProfile = PROFILE_64,
) -> int | None:
    header = "Step Time Stepsize Res Jac Sol Order Tfail NLfail".split()
    in_table = False
    count = 0
    first_dt = 0.0
    first_higher = None
    max_order = tfail = nlfail = 0
    last_time = -math.inf
    marker = profile.checkpoint_times_marker
    for line in log.splitlines():
        if line.startswith(marker):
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
            if cells[: len(header)] != header:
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
            or not all(c.isdigit() for c in cells[start : start + 6])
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
                order, failures, nonlinear = map(int, cells[start + 3 : start + 6])
            except ValueError:
                return None
            if order < 1 or t < last_time or failures < tfail or nonlinear < nlfail:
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
    stage = dict(plan[index])
    if "times" in stage and stage.get("transient_mode") != "replay":
        if index and "times" in plan[index - 1]:
            prior = plan[index - 1]["times"]
            stage["left_gap"] = prior[-1] - prior[-2]
        if index + 1 < len(plan):
            following = plan[index + 1]["times"]
            stage["right_gap"] = following[1] - following[0]
    return stage


def _time_settings(
    stage: Job,
    points: list[float],
    *,
    adaptive_restart_mod: Any = _default_adaptive_restart,
) -> str:
    code = f"""
    node.set("control", "user");
    node.set("tlist", {_time_text(points)});
    """
    if stage.get("transient_mode") == "replay" and "max_step_s" not in stage:
        return code
    initial = stage.get("initial_step_s", points[1] - points[0])
    code += f"""
    vars.set("control", "user");
    vars.set("cname", new String[]{{"t", "timestep"}});
    vars.set("clist", new String[]{{"{points[0]}", "{initial}"}});
    """
    if "max_step_s" in stage:
        constraint = "const"
        if stage.get("seed") and "bdf_restart_refinement" in stage:
            constraint = "expr"
            expression = adaptive_restart_mod.step_expression(stage)
        code += f"""
        node.set("initialstepbdfactive", true);
        node.set("initialstepbdf", "{stage['initial_step_s']}");
        node.set("maxstepconstraintbdf", "{constraint}");
        """
        if constraint == "expr":
            code += f"""
            node.set("maxstepexpressionbdf", "{expression}");
            if (!"{expression}".equals(node.getString("maxstepexpressionbdf")))
                throw new IllegalStateException("BDF restart expression readback mismatch");
            """
        code += f"""
        node.set("maxstepbdf", "{stage['max_step_s']}");
        if (!"on".equals(node.getString("initialstepbdfactive")) ||
                !"{constraint}".equals(node.getString("maxstepconstraintbdf")) ||
                Double.parseDouble(node.getString("initialstepbdf")) != {stage['initial_step_s']} ||
                Double.parseDouble(node.getString("maxstepbdf")) != {stage['max_step_s']})
            throw new IllegalStateException("BDF step readback mismatch");
        """
    return code


def _replay_code(
    stage: Job,
    *,
    profile: ComsolVersionProfile = PROFILE_64,
    adaptive_restart_mod: Any = _default_adaptive_restart,
) -> str:
    times = stage["timeline"]
    end = stage["times"][-1]
    required = times.index(end) + 1
    code = _time_settings(stage, times, adaptive_restart_mod=adaptive_restart_mod)
    if required < len(times):
        code += f"""
        String[] subTags = node.feature().tags();
        for (int si = 0; si < subTags.length; si++) {{
            String sub = subTags[si];
            if (node.feature(sub).isActive() && "StopCondition".equals(node.feature(sub).getType()))
                throw new IllegalArgumentException("Replay incompatible with existing stop condition");
        }}
        SolverFeature stop = node.create("{profile.replay_stop_tag}", "StopCondition");
        stop.setIndex("stopcondarr", "t-timestep>={end}[s]", 0);
        stop.setIndex("stopcondActive", "on", 0);
        stop.setIndex("stopcondterminateon", "true", 0);
        stop.setIndex("stopconddesc", "{profile.replay_stop_desc}", 0);
        stop.set("storestopcondsol", "no");
        """
    return (
        code
        + """
    sol.runAll();
    if (sol.isEmpty()) throw new IllegalStateException("Empty replay");
    """
        + _time_check(stage, profile=profile)
    )


def _solve_code(
    stage: Job,
    *,
    profile: ComsolVersionProfile = PROFILE_64,
    adaptive_restart_mod: Any = _default_adaptive_restart,
) -> str:
    if "study" in stage:
        return f"""
        Study study = model.study("{stage["study"]}");
        study.run();
        boolean hasSolution = false;
        String[] seqTags = study.getSolverSequences("{profile.solver_sequences_arg}");
        for (int ti = 0; ti < seqTags.length; ti++) {{
            if (!model.sol(seqTags[ti]).isEmpty()) {{
                hasSolution = true;
                break;
            }}
        }}
        if (!hasSolution) throw new IllegalStateException("No solution for study {stage["study"]}");
        """
    code = 'SolverSequence sol = model.sol("' + stage["solver"] + '");\n'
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
    String variables = null, step = null;
    String[] sftags = sol.feature().tags();
    for (int fi = 0; fi < sftags.length; fi++) {{
        String tag = sftags[fi];
        if (!sol.feature(tag).isActive()) continue;
        String type = sol.feature(tag).getType();
        if (type.equals("Variables")) {{
            if (variables != null) throw new IllegalArgumentException("Multiple Variables nodes");
            variables = tag;
        }}
        if (type.equals("Time") || type.equals("Stationary")) {{
            if (step != null || !type.equals("{kind}")) throw new IllegalArgumentException("Expected one {kind} step");
            step = tag;
        }}
        if (type.equals("Parametric")) throw new IllegalArgumentException("Segmented sweep unsupported");
    }}
    if (variables == null || step == null) throw new IllegalArgumentException("Missing Variables or solver step");
    SolverFeature vars = sol.feature(variables);
    SolverFeature node = sol.feature(step);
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
        return code + _replay_code(stage, profile=profile, adaptive_restart_mod=adaptive_restart_mod)
    if stage["seed"]:
        code += 'if (sol.isEmpty()) throw new IllegalStateException("Empty checkpoint");\n'
        if transient:
            prior = stage.get("prior_stage")
            if prior is None or prior["times"][-1] != stage["times"][0]:
                raise ModelValidationError("Checkpoint end time does not match restart time")
            code += _time_check(prior, previous=True, profile=profile)
        code += """
        String seed = "{}";
        if (java.util.Arrays.asList(model.sol().tags()).contains(seed))
            throw new IllegalStateException("Checkpoint solution tag already in use");
        sol.copySolution(seed);
        sol.clearSolutionData();
        vars.set("control", "user");
        vars.set("initmethod", "sol");
        vars.set("initsol", seed);
        vars.set("initsoluse", "current");
        vars.set("solnum", "last");
        """.format(stage["seed_tag"])
        if stage.get("prior_seed"):
            code += 'model.sol().remove("' + stage["prior_seed"] + '");\n'
    if transient:
        code += _time_settings(stage, stage["times"], adaptive_restart_mod=adaptive_restart_mod)
        if stage["seed"]:
            code += """
            if (!"sol".equals(vars.getString("initmethod")) ||
                    !seed.equals(vars.getString("initsol")) ||
                    !"current".equals(vars.getString("initsoluse")) ||
                    !"last".equals(vars.getString("solnum")))
                throw new IllegalStateException("Checkpoint last-frame selection readback mismatch");
            """
        if skip_init:
            code += """
            if ("bdf".equals(node.getString("timemethod")) &&
                    "bweuler".equals(node.getString("consistent"))) {
                node.set("consistent", "off");
                if (!"off".equals(node.getString("consistent")))
                    throw new IllegalStateException("Could not disable repeated BDF initialization");
            }
            """
    else:
        code += f"""
        int groups = 0;
        String[] ntags = node.feature().tags();
        for (int gi = 0; gi < ntags.length; gi++) {{
            SolverFeature group = node.feature(ntags[gi]);
            if (group.isActive() && group.getType().equals("Segregated")) {{
                group.set("segterm", "iter");
                group.set("segiter", "{stage["iterations"]}");
                groups++;
            }}
        }}
        if (groups != 1) throw new IllegalArgumentException("Expected one active Segregated solver");
        """
    code += run_and_check
    if skip_init:
        code += f"""
        if ("bdf".equals(node.getString("timemethod")) && "off".equals(node.getString("consistent")))
            System.out.println("{profile.bdf_restart_marker}consistent_off");
        """
    if transient:
        code += _time_check(stage, profile=profile)
    return code


def snippet_impl(
    stage: Job,
    *,
    profile: ComsolVersionProfile = PROFILE_64,
    quality_reader_mod: Any,
    adaptive_restart_mod: Any = _default_adaptive_restart,
) -> str:
    code = _solve_code(stage, profile=profile, adaptive_restart_mod=adaptive_restart_mod)
    if stage.get("quality_checks"):
        code += quality_reader_mod.evaluation_code(
            stage["quality_checks"], study="study" in stage, profile=profile
        )
    if "solver" in stage:
        code += f"""
        try {{
            int[] sizes = sol.getSize();
            if (sizes.length > 0 && sizes[0] > 0)
                System.out.println("{profile.solver_dofs_marker}" + sizes[0]);
        }} catch (RuntimeException ignored) {{}}
        """
    return code


def publish_impl(
    d: Path,
    j: Job,
    source: Path,
    dest: Path,
    *,
    preflight_mod: Any,
    check_fn: Callable[[Path], Job] = check,
    change_fn: Callable[..., None] = change,
) -> None:
    digest = j["checkpoints"][-1]["sha256"]
    report = preflight_mod.check_resources(
        source, dest, None, publish_only=True, **j.get("resource_limits", {})
    )
    if not report["ready"]:
        change_fn(d, phase="preflight", preflight=report)
        raise ComsolError(
            ERR_INSUFFICIENT_RESOURCES, "Publication disk check failed", "; ".join(report["blockers"])
        )
    stage_id = uuid.uuid4().hex[:12]
    tmp = dest.parent / ".staging" / f"stage_{stage_id}_{dest.name}"
    with task_staging_session(tmp, stage_id):
        try:
            with source.open("rb") as src, tmp.open("xb") as out:
                while chunk := src.read(8 * 1024 * 1024):
                    check_fn(d)
                    out.write(chunk)
                out.flush()
                os.fsync(out.fileno())
            if compute_file_hash(tmp) != digest:
                raise ModelValidationError("Final checkpoint digest mismatch")
            change_fn(d, state="publishing", phase="commit")
            publish_staging_file(tmp, dest, stage_id, allow_overwrite=False)
        finally:
            tmp.unlink(missing_ok=True)
    change_fn(d, state="succeeded", phase="done", output_sha256=digest)


def solve_impl(
    d: Path,
    *,
    profile: ComsolVersionProfile = PROFILE_64,
    identity_mod: Any,
    preflight_mod: Any,
    quality_reader_mod: Any,
    reference_run_mod: Any = _default_reference_run,
    adaptive_restart_mod: Any = _default_adaptive_restart,
    trial_resume_mod: Any = _default_trial_resume,
    verify_accepted_results_fn: Callable[[Job], None],
    load_reference_fn: Callable[[Job], Job | None],
    execute_java_fn: Callable[..., dict[str, Any]],
    runner_fn: Callable[..., Any],
    publish_fn: Callable[[Path, Job, Path, Path], None],
    snippet_fn: Callable[[Job], str],
    check_fn: Callable[[Path], Job] = check,
    change_fn: Callable[..., None] = change,
) -> None:
    j = check_fn(d)
    verify_accepted_results_fn(j)
    if len(j["checkpoints"]) < len(j["plan"]) and (
        j.get("worker_version_match") is False or identity_mod.server_identity()["restart_required"]
    ):
        raise ComsolError(
            ERR_MCP_VERSION_MISMATCH,
            f"MCP changed before solving. Reconnect {profile.mcp_mount_name} and preview resume_job.",
        )
    dest = Path(j["output_model"])
    if dest.exists() or dest.is_symlink():
        if (
            dest.is_file()
            and not dest.is_symlink()
            and len(j["checkpoints"]) == len(j["plan"])
            and compute_file_hash(dest) == j["checkpoints"][-1]["sha256"]
        ):
            change_fn(d, state="succeeded", phase="done", output_sha256=j["checkpoints"][-1]["sha256"])
            return
        raise FileExistsError(f"Output already exists: {dest}")
    src = Path(j["source_model"])
    expected = j.get("source_sha256")
    if j["checkpoints"]:
        latest = j["checkpoints"][-1]
        src, expected = Path(latest["path"]), latest["sha256"]
    change_fn(d, phase="checking_input")
    digest = compute_file_hash(src)
    if expected and digest != expected:
        raise ModelValidationError("Input or checkpoint changed; refusing to resume")
    if not j["checkpoints"]:
        change_fn(d, source_sha256=digest)
    reference = load_reference_fn(j) if len(j["checkpoints"]) < len(j["plan"]) else None
    replay = j["plan"][-1].get("transient_mode") == "replay"
    if replay:
        segments = [item["times"] for item in j["plan"] if "times" in item]
        timeline = [segments[0][0]] + [t for segment in segments for t in segment[1:]]
        first = len(j["plan"]) - len(segments)
        original_digest = j.get("source_sha256") if j["checkpoints"] else digest
    trials: list[Job] = (
        trial_resume_mod.restore(d, j, reference, profile=profile, quality_reader_mod=quality_reader_mod)
        if "restart_trial_resume" in j
        else []
    )
    trial_hashes: list[str | None] = list(
        j.get("restart_trial_resume", {}).get("log_sha256", [])
    )
    dofs_pattern = rf"(?m)^{re.escape(profile.solver_dofs_marker)}([1-9][0-9]{{0,9}})\r?$"
    bdf_restart_marker = f"{profile.bdf_restart_marker}consistent_off"
    while len(j["checkpoints"]) < len(j["plan"]):
        i = len(j["checkpoints"])
        stage = _stage(j["plan"], i)
        choices = stage.get("restart_choices")
        if choices:
            check_fn(d)
            if not reference or not stage.get("seed") or not j.get("quality_checks"):
                raise ModelValidationError("BDF trials require a reference-checked restart")
            if identity_mod.server_identity()["restart_required"]:
                raise ComsolError(ERR_MCP_VERSION_MISMATCH, "MCP changed during BDF trials")
            if compute_file_hash(src) != digest:
                raise ModelValidationError("Checkpoint changed before BDF trial")
            if trials:
                reference = load_reference_fn(j)
            next_fn = getattr(adaptive_restart_mod, "next_choice", None)
            choice = (
                next_fn(stage, trials, j["quality_checks"])
                if callable(next_fn)
                else choices[len(trials)]
            )
            if choice is None:
                raise ModelValidationError("No matching BDF restart candidate for this trial")
            stage.update(choice)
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
            stage["seed_tag"] = profile.seed_prefix + uuid.uuid4().hex
        stem = f"attempt-{j['attempt']}-stage-{i + 1}"
        if choices:
            stem += f"-trial-{len(trials) + 1}"
        progress = d / f"{stem}.log"
        progress.unlink(missing_ok=True)
        cp = d / f"{stem}.mph"
        cp.unlink(missing_ok=True)
        change_fn(d, state="running", phase=f"stage_{i + 1}", stage_index=i + 1, progress_file=progress.name)
        report = preflight_mod.check_resources(
            src, d / "checkpoint.mph", d, publish_only=False, **j.get("resource_limits", {})
        )
        if not report["ready"]:
            change_fn(d, preflight=report)
            raise ComsolError(
                ERR_INSUFFICIENT_RESOURCES, "Insufficient host resources for stage", "; ".join(report["blockers"])
            )
        check_fn(d)
        measurements: Job = {}
        with scheduler_slot_context(d.name, j, profile=profile):
            result = execute_java_fn(
                snippet_fn(stage),
                source_model=src,
                output_model=cp,
                standalone=True,
                timeout_sec=j.get("timeout_sec"),
                process_runner=runner_fn(d, progress, measurements=measurements),
            )
        run_watchdog_analysis(progress, stage=stage)
        record: Job = {
            "index": i + 1,
            "attempt": j["attempt"],
            "path": str(cp),
            "sha256": result["output_sha256"],
            "log": progress.name,
            "solver_backend": stage.get("solver_backend", "cpu"),
        }
        if "seed_tag" in stage:
            record["seed_tag"] = stage["seed_tag"]
        record.update(measurements)
        sizes = re.findall(dofs_pattern, result.get("log", ""))
        if "solver" in stage and len(sizes) == 1:
            dofs_val = int(sizes[0])
            record["dofs"] = dofs_val
            record["solver_dofs"] = dofs_val
        if "times" in stage:
            record.update(checkpoint_times(stage, result.get("log", ""), profile=profile))
            if "bdf_steps_per_interval" in stage:
                restart_diagnostics: Job | None = {} if stage["seed"] else None
                steps = logged_steps(
                    result.get("log", ""), restart_diagnostics=restart_diagnostics, profile=profile
                )
                if steps is None:
                    raise ModelValidationError("Missing BDF step count for bounded transient stage")
                record["logged_steps"] = steps
                if restart_diagnostics:
                    record["bdf_restart_diagnostics"] = restart_diagnostics
                for key in (
                    "bdf_steps_per_interval",
                    "initial_step_s",
                    "max_step_s",
                    *adaptive_restart_mod.RESTART_FIELDS,
                ):
                    if key in stage:
                        record[key] = stage[key]
            if stage["seed"] and bdf_restart_marker in result.get("log", ""):
                record["bdf_restart_consistent"] = "off"
        if stage.get("quality_checks"):
            previous = (
                j["checkpoints"][-1]["quality"]
                if j["checkpoints"] and stage.get("seed") and "times" in stage
                else None
            )
            quality = quality_reader_mod.check_result(
                stage["quality_checks"],
                progress,
                result.get("log", ""),
                record.get("saved_frames"),
                previous,
                stage=stage,
                reference=reference,
            )
            binding: Job = {}
            if choices:
                trials.append(adaptive_restart_mod.trial_record(stage, record, quality, digest))
                record["restart_trials"] = trials
                if not quality["passed"]:
                    trial_hashes.append(compute_file_hash(progress) if progress.is_file() else None)
                    binding = trial_resume_mod.record_evidence(j, trials, trial_hashes)
            if not quality["passed"]:
                if choices and len(trials) < len(choices) and adaptive_restart_mod.retryable(quality):
                    change_fn(d, phase="retrying_restart", failed_restart_trials=trials, **binding)
                    cp.unlink(missing_ok=True)
                    continue
                change_fn(
                    d,
                    failed_quality=quality,
                    failed_restart_trials=trials or None,
                    pending_restart_trials=None,
                    **binding,
                )
                raise ComsolError(
                    ERR_RESULT_QUALITY_FAILED,
                    "Result did not satisfy acceptance checks. Inspect failed_quality before resuming.",
                )
            record["quality"] = quality
            if "restart_trial_resume" in j:
                record["restart_trial_resume"] = j["restart_trial_resume"]
                trial_resume_mod.verify_logs(d, record, j)
            if "times" in stage:
                record["quality_binding_version"] = 2
            digest_key = "acceptance_sha256" if reference else "quality_sha256"
            record[digest_key] = reference_run_mod.acceptance_digest(j, record)
        with control(d):
            j = read(d)
            j["checkpoints"].append(record)
            trial_resume_mod.clear(j)
            write(d, j, phase="checkpointed", failed_restart_trials=None)
        src, digest = cp, record["sha256"]
        trials = []
        trial_hashes = []
        check_fn(d)
    publish_fn(d, j, src, dest)


def main_impl(
    job_id: str,
    attempt: int,
    *,
    profile: ComsolVersionProfile = PROFILE_64,
    directory_fn: Callable[[str], Path],
    root_fn: Callable[[], Path],
    identity_mod: Any,
    solve_fn: Callable[[Path], None],
    check_locked_fn: Callable[[Path], Job] = check_locked,
) -> None:
    d = directory_fn(job_id)
    with file_publish_lock(d / "worker.lock", timeout_sec=10):
        with control(d):
            j = read(d)
            if j["attempt"] != attempt or j["state"] not in ("queued", "cancelling"):
                return
            expected = j.get("mcp_source_sha256")
            actual = identity_mod.SOURCE_SHA256
            match = expected == actual if expected and actual else None
            write(
                d,
                j,
                worker_pid=os.getpid(),
                phase="waiting_for_solver",
                worker_version=identity_mod.SERVER_VERSION,
                worker_version_match=match,
            )
        try:
            lock = Path(j["output_model"]).parent / ".locks" / profile.solver_lock_name
            with queued(d, root_fn() / "queue.lock", check_fn=check):
                pass
            with queued(d, lock, check_fn=check):
                solve_fn(d)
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
                remaining = j["plan"][len(j["checkpoints"]) :]
                if (
                    "bdf_settings_conflict" in symptoms
                    and remaining
                    and remaining[0].get("require_auto_steps")
                ):
                    error["job_diagnosis"]["rejected_bdf_steps_per_interval"] = remaining[0][
                        "bdf_steps_per_interval"
                    ]
                    for stage in remaining:
                        for key in (
                            "require_auto_steps",
                            "initial_step_s",
                            "max_step_s",
                            "bdf_steps_per_interval",
                            "bdf_restart_refinement",
                            "bdf_restart_window_s",
                            "restart_max_step_s",
                            "restart_until_s",
                        ):
                            stage.pop(key, None)
                write(
                    d,
                    j,
                    state="cancelled" if cancelled else "failed",
                    phase="stopped",
                    **error,
                )


__all__ = [
    "Cancelled",
    "change",
    "check",
    "check_locked",
    "checkpoint_times",
    "logged_steps",
    "main_impl",
    "publish_impl",
    "queued",
    "run_watchdog_analysis",
    "runner_impl",
    "scheduler_slot_context",
    "snippet_impl",
    "solve_impl",
    "solver_tail",
]
