"""Manual COMSOL BDF1 or BDF2 with an independent check of each accepted step."""

from __future__ import annotations

import math
from pathlib import Path

from ..comsol_java.errors import ModelValidationError
from .restart_plan import trial_limit

ORDER = "bdf_fixed_order"
MARKER = "HYDRO_BDF_FIXED_ORDER="


def order(stage: dict) -> int:
    """A missing order on an existing manual plan always means BDF2."""
    value = stage.get(ORDER, 2)
    if type(value) is not int or value not in (1, 2):
        raise ModelValidationError("Invalid fixed BDF order")
    return value


def consistent_counts(stage: dict, cp: dict) -> bool:
    if (ORDER in stage) != (ORDER in cp) or order(stage) != order(cp):
        return False
    n = cp.get("logged_steps")
    first = cp.get("bdf1_startup_steps")
    second = cp.get("bdf2_steps")
    if type(n) is not int or n < 1 or type(first) is not int or type(second) is not int:
        return False
    if order(stage) == 1:
        return first == second == 0 and type(cp.get("bdf1_steps")) is int and cp["bdf1_steps"] == n
    return "bdf1_steps" not in cp and 0 <= first <= 2 and second >= 0 and first + second == n


def verify_plan(job: dict) -> None:
    """Keep the submitted order across pending stages, retries and accepted outputs."""
    if ORDER in job:
        order(job)
        if not any("times" in stage for stage in job["plan"]):
            raise ModelValidationError("Fixed BDF order requires a transient plan")
    for i, stage in enumerate(job["plan"]):
        requested = ORDER in job and "times" in stage
        if requested != (ORDER in stage) or (
            requested and ("bdf_fixed_step_s" not in stage or order(stage) != order(job))
        ):
            raise ModelValidationError("Fixed BDF order differs from the submitted plan")
        if i < len(job["checkpoints"]):
            cp = job["checkpoints"][i]
            if (
                requested != (ORDER in cp)
                or (requested and not consistent_counts(stage, cp))
                or (not requested and "bdf1_steps" in cp)
            ):
                raise ModelValidationError("Inconsistent fixed BDF order or step counts")


def steps(times: list[float], dt: float) -> int:
    """Reject interpolation between internal steps and partial end steps."""
    if type(dt) not in (int, float) or not 0 < dt < math.inf:
        raise ValueError("bdf_fixed_step_s must be finite and positive")
    previous = 0
    for t in times[1:]:
        span = t - times[0]
        count = span / dt
        if not math.isfinite(count) or count > 2**53:
            raise ValueError("Fixed BDF step count exceeds floating-point precision")
        n = round(count)
        tol = 32 * max(math.ulp(span), math.ulp(t), math.ulp(times[0]))
        if n <= previous or tol >= dt / 4 or abs(span - n * dt) > tol:
            raise ValueError("Every output and checkpoint must align to bdf_fixed_step_s")
        previous = n
    return previous


def settings(stage: dict, *, check_only: bool = False) -> str:
    dt = stage["bdf_fixed_step_s"]
    target = order(stage)
    # The startup fraction is a BDF2 control. BDF1 takes a full step directly.
    fraction = 'node.set("initialstepfractionbdf-2","1");' if target == 2 else ""
    check_fraction = (
        ' || Double.parseDouble(node.getString("initialstepfractionbdf-2"))!=1.0'
        if target == 2
        else ""
    )
    code = (
        ""
        if check_only
        else f"""
    node.set("tstepsbdf","manual");
    node.set("bdforder","{target}");
    node.set("timestepbdf","{dt}");
    {fraction}
    """
    )
    return (
        code
        + f"""
    if (!"manual".equals(node.getString("tstepsbdf")) ||
        !"{target}".equals(node.getString("bdforder")) ||
        Double.parseDouble(node.getString("timestepbdf"))!={dt}{check_fraction})
        throw new IllegalStateException("Fixed BDF step readback mismatch");
    """
    )


def stage_steps(stage: dict, origin: float) -> int:
    """For fixed replay, each segment costs the entire prefix from the original start."""
    times = stage["times"]
    if stage["transient_mode"] == "replay":
        times = [origin, times[-1]]
    return steps(times, stage["bdf_fixed_step_s"])


def step_budget(plan: list[dict], completed: int = 0, completed_trials: int = 0) -> dict:
    """Count remaining manual steps, including repeated prefixes and trial costs."""
    if not plan or "bdf_fixed_step_s" not in plan[-1]:
        return {}
    origin = next(stage["times"][0] for stage in plan if "times" in stage)
    expected = maximum = 0
    for index, stage in enumerate(plan[completed:], start=completed):
        if "times" not in stage:
            continue
        count = stage_steps(stage, origin)
        expected += count
        maximum += count * (trial_limit(stage) - (completed_trials if index == completed else 0))
    return dict(expected_steps=expected, max_steps_with_retries=maximum)


def _matches(value: float, target: float) -> bool:
    # COMSOL prints five significant digits, dropping trailing zeros.
    if not math.isfinite(value):
        return False
    if not target:
        return value == 0
    half_unit = 0.5 * 10 ** (math.floor(math.log10(abs(target))) - 4)
    return abs(value - target) <= half_unit + 8 * math.ulp(target)


def verify(stage: dict, progress: Path) -> dict:
    """Stream the full worker log, not the bounded tail returned by the bridge."""
    dt = stage["bdf_fixed_step_s"]
    target = order(stage)
    expected_marker = f"{MARKER}{target}" if ORDER in stage else None
    marker = None
    points = stage.get("timeline", stage["times"])
    start = points[0]
    expected = steps(points, dt)
    count = 0
    startup = 0
    seen = False
    low, high = math.inf, 0.0
    header = "Step Time Stepsize Res Jac Sol Order Tfail NLfail".split()
    with progress.open("r", encoding="utf-8", errors="replace") as stream:
        for line in stream:
            if line.startswith(MARKER):
                # Preserve whitespace in the value just as runtime_readback does.
                value = line.rstrip("\r\n")
                if marker is not None or value != expected_marker:
                    raise ModelValidationError("Unexpected fixed BDF order readback")
                marker = value
                continue
            if line.startswith("HYDRO_CHECKPOINT_TIMES="):
                if marker != expected_marker or any(rest.startswith(MARKER) for rest in stream):
                    raise ModelValidationError("Missing fixed BDF order readback")
                if count == expected:
                    result = dict(
                        bdf_fixed_step_s=dt,
                        logged_steps=count,
                        bdf1_startup_steps=startup,
                        bdf2_steps=count - startup if target == 2 else 0,
                        fixed_step_verified=True,
                        logged_min_step_s=low,
                        logged_max_step_s=high,
                    )
                    if ORDER in stage:
                        result[ORDER] = target
                    if target == 1:
                        result["bdf1_steps"] = count
                    return result
                break
            cells = line.split()
            if cells[:3] == header[:3]:
                if seen or cells[: len(header)] != header:
                    break
                seen = True
                continue
            if not seen or not cells or not cells[0].isascii() or not cells[0].isdigit():
                continue
            if cells[0] == "0" and not count and cells[2:3] == ["-"]:
                continue
            base = 4 if cells[3:4] == ["out"] else 3
            if (
                cells[0] != str(count + 1)
                or len(cells) < base + 6
                or not all(x.isdigit() for x in cells[base : base + 6])
            ):
                break
            try:
                t, actual = float(cells[1]), float(cells[2])
            except ValueError:
                break
            observed = cells[base + 3]
            # COMSOL 6.4 starts manual BDF2 with up to two first-order steps.
            # Reject a later downgrade even if the nominal step size is unchanged.
            if target == 2 and observed == "1" and count == startup and count < 2:
                startup += 1
            elif observed != str(target):
                raise ModelValidationError(
                    f"Unexpected fixed BDF order {observed} at step {count + 1}"
                )
            if (
                actual <= 0
                or not _matches(actual, dt)
                or not _matches(t, start + (count + 1) * dt)
                or cells[base + 4 : base + 6] != ["0", "0"]
            ):
                raise ModelValidationError(
                    f"Fixed BDF verification failed at step {count + 1}: time={t}, step={actual}, "
                    f"requested={dt}, Tfail/NLfail={cells[base + 4 : base + 6]}"
                )
            low, high = min(low, actual), max(high, actual)
            count += 1
    raise ModelValidationError(
        f"Incomplete or inconsistent fixed BDF log: {count}/{expected} steps"
    )
