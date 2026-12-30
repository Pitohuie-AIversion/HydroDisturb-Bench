"""Bind solver output to an accepted continuous MCP run, using local job IDs only."""

from __future__ import annotations

import base64
import hashlib
import json
import math
import struct
from pathlib import Path
from typing import Any

from . import backend_reference, bdf_tolerance, fixed_bdf, solver_backend
from .adaptive_restart import RESTART_FIELDS
from .compatibility import PROFILE_64, ComsolVersionProfile
from .errors import ModelValidationError

_METRIC_KEYS = (
    "name",
    "expression",
    "method",
    "unit",
    "component",
    "selection",
    "reference_selection",
)
_STEP_KEYS = ("solver", "solver_backend", "bdf_steps_per_interval", "max_step_s", "initial_step_s")
_HISTORY_KEYS = ("restart_history_field", "restart_history_sha256")
_HISTORY_EVIDENCE = (*_HISTORY_KEYS, "restart_history_feature")


def check_request(
    plan: list[dict],
    checks: list[dict],
    job_id: str | None,
    mode: str = "segmentation",
) -> None:
    if mode not in ("segmentation", "backend"):
        raise ValueError("reference_mode must be segmentation or backend")
    required = any("max_abs_error" in c for c in checks)
    if job_id is None and not required and mode == "segmentation":
        return
    if not required or not isinstance(job_id, str) or not job_id:
        raise ValueError("Set reference_job_id and max_abs_error together")
    if mode == "backend":
        backend_reference.check_plan(plan, checks)
        return
    modes = {s.get("transient_mode") for s in plan}
    controlled_replay = modes == {"replay"} and (
        all("bdf_fixed_step_s" in s for s in plan)
        or all("bdf_steps_per_interval" in s for s in plan)
    )
    if len(plan) < 2 or any("times" not in s for s in plan) or not (
        modes == {"restart"} or controlled_replay
    ):
        raise ValueError(
            "Reference requires segmented restart or bounded or fixed BDF replay without studies"
        )


def metric_key(check: dict) -> tuple:
    return tuple(check.get(key) for key in _METRIC_KEYS)


def history_summary(job: dict) -> dict:
    """Report the policy and the job's own profile, even though stage one is unseeded."""
    if "restart_history_field" not in job:
        return {}
    return {
        "restart_history_field": job["restart_history_field"],
        "restart_history_sha256": job["plan"][0]["restart_history_sha256"],
    }


def failure_guidance(job: dict, index: int) -> dict:
    """Locate a failed comparison without inferring a numerical cause."""
    stage = job["plan"][index]
    if job.get("reference_mode") == "backend":
        scope = "backend"
        hint = "Repeat each backend's continuous run to check variability before attributing the difference to cuDSS."
    elif stage.get("transient_mode") == "replay":
        scope = "replay_prefix"
        hint = "Check the replayed prefix against the continuous run. A replay starts from the original input."
    elif stage.get("seed"):
        scope = "restarted_segment"
        hint = "Compare the shared and first new frames with the continuous run before retrying from the checkpoint."
    else:
        scope = "initial_segment"
        hint = (
            "The limit was exceeded before the first restart. Compare the initial segment with a repeated "
            "continuous run. Restart candidates only affect later segments."
        )
    return {"reference_failure_scope": scope, "reference_guidance": hint}


def acceptance_digest(job: dict, checkpoint: dict) -> str:
    """Bind the accepted measurement report to its checkpoint, baseline and tolerances."""
    payload: list[Any] = [
        job.get("reference"),
        job.get("quality_checks"),
        checkpoint.get("sha256"),
        checkpoint.get("quality"),
        checkpoint.get("index"),
    ]
    if "quality_binding_version" in checkpoint:
        version = checkpoint["quality_binding_version"]
        number = checkpoint.get("index")
        if (
            type(version) is not int
            or version != 2
            or type(number) is not int
            or not 1 <= number <= len(job["plan"])
            or not job.get("source_sha256")
        ):
            raise ModelValidationError("Invalid transient quality binding")
        payload.append(
            [
                version,
                job["source_sha256"],
                job["plan"][number - 1],
                checkpoint.get("solver_backend_sha256"),
                checkpoint.get("bdf_restart_consistent"),
            ]
        )
    if history := {k: checkpoint[k] for k in _HISTORY_EVIDENCE if k in checkpoint}:
        payload.append(history)
    if "restart_trials" in checkpoint:
        payload.append(checkpoint["restart_trials"])
        payload.append({k: checkpoint[k] for k in RESTART_FIELDS if k in checkpoint})
        if "accepted_trial" in checkpoint:
            payload.append({"accepted_trial": checkpoint["accepted_trial"]})
        if "restart_trial_resume" in checkpoint:
            payload.append({"restart_trial_resume": checkpoint["restart_trial_resume"]})
    try:
        data = json.dumps(payload, sort_keys=True, allow_nan=False, separators=(",", ":"))
    except ValueError as exc:
        raise ModelValidationError("Malformed reference evidence") from exc
    return hashlib.sha256(data.encode()).hexdigest()


def _series_hash(stage: dict, checks: list[dict], frames: int):
    step = [stage.get(k) for k in _STEP_KEYS if k != "solver_backend" or k in stage]
    header = [stage["times"], step, [metric_key(c) for c in checks]]
    if "bdf_fixed_step_s" in stage:
        header.append({"bdf_fixed_step_s": stage["bdf_fixed_step_s"]})
        if fixed_bdf.ORDER in stage:
            header.append({fixed_bdf.ORDER: fixed_bdf.order(stage)})
    header.extend({k: stage[k]} for k in bdf_tolerance.KEYS if k in stage)
    if "solver_cores" in stage:
        header.append({"solver_cores": stage["solver_cores"]})
    if "gpu_options" in stage:
        header.append({"gpu_options": stage["gpu_options"]})
    header.extend({k: stage[k]} for k in _HISTORY_KEYS if k in stage)
    if stage.get("transient_mode") == "replay":
        timeline = stage["timeline"]
        if not 2 <= frames <= len(timeline) or timeline[frames - 1] < stage["times"][-1]:
            raise ValueError("Invalid replay prefix")
        header.append({"replay": timeline[:frames]})
    return hashlib.sha256(json.dumps(header, allow_nan=False, separators=(",", ":")).encode())


def series_digest(stage: dict, checks: list[dict], rows: list[list[float]]) -> str:
    """Bind the time axis and ordered definitions to exact IEEE-754 measurements."""
    h = _series_hash(stage, checks, len(rows[0]) if rows else 0)
    for row in rows:
        for i in range(0, len(row), 256):
            chunk = row[i : i + 256]
            h.update(struct.pack(f">{len(chunk)}d", *chunk))
    return h.hexdigest()


def _resolve_metric_prefix(
    metric_prefix: bytes | str | None,
    profile: ComsolVersionProfile,
) -> bytes:
    if metric_prefix is None:
        return profile.metric_marker.encode("ascii")
    if isinstance(metric_prefix, str):
        return metric_prefix.encode("ascii")
    return metric_prefix


def _metric_chunks(
    lines: Any,
    count: int,
    frames: int | None,
    *,
    metric_prefix: bytes | str | None = None,
    profile: ComsolVersionProfile = PROFILE_64,
):
    prefix = _resolve_metric_prefix(metric_prefix, profile)
    lengths = [0] * count
    for line in lines:
        if not line.startswith(prefix):
            continue
        if len(line) > 3000:
            raise ValueError("Oversized quality metric")
        raw_index, raw_offset, raw_size, payload = line[len(prefix) :].split()
        if not all(s.isdigit() for s in (raw_index, raw_offset, raw_size)):
            raise ValueError("Invalid quality metric header")
        index, offset, size = int(raw_index), int(raw_offset), int(raw_size)
        if frames is None:
            frames = size
        if not 0 <= index < count or size != frames or not 0 <= offset < size:
            raise ValueError("Unexpected quality metric or frame count")
        if offset != lengths[index]:
            raise ValueError("Duplicate or missing quality frames")
        chunk = base64.b64decode(payload, validate=True)
        n = min(256, size - offset)
        if len(chunk) != n * 8:
            raise ValueError("Truncated quality metric")
        lengths[index] += n
        yield index, offset, chunk
    if not frames or any(length != frames for length in lengths):
        raise ValueError("Missing quality metric readback")


def read_metrics(
    lines: Any,
    count: int,
    frames: int | None,
    *,
    metric_prefix: bytes | str | None = None,
    profile: ComsolVersionProfile = PROFILE_64,
) -> list[list[float]]:
    result: list[list[float]] = [[] for _ in range(count)]
    for index, _, chunk in _metric_chunks(
        lines, count, frames, metric_prefix=metric_prefix, profile=profile
    ):
        result[index].extend(struct.unpack(f">{len(chunk) // 8}d", chunk))
    return result


def verified_window(
    lines: Any,
    stage: dict,
    checks: list[dict],
    frames: int,
    digest: str,
    index: int,
    offset: int,
    limit: int,
    *,
    metric_prefix: bytes | str | None = None,
    profile: ComsolVersionProfile = PROFILE_64,
) -> list[float]:
    """Verify the complete Java stream in metric order. Retain just one requested slice."""
    h = _series_hash(stage, checks, frames)
    result = []
    previous = -1
    for number, start, chunk in _metric_chunks(
        lines, len(checks), frames, metric_prefix=metric_prefix, profile=profile
    ):
        if number < previous:
            raise ValueError("Out-of-order quality metric")
        previous = number
        h.update(chunk)
        values = struct.unpack(f">{len(chunk) // 8}d", chunk)
        if not all(map(math.isfinite, values)):
            raise ValueError("Nonfinite quality metric")
        if number == index and start < offset + limit and start + len(values) > offset:
            result.extend(values[max(0, offset - start) : offset + limit - start])
    if h.hexdigest() != digest:
        raise ValueError("Series data or definitions changed")
    return result


def verify_fixed_log(
    stage: dict,
    cp: dict,
    path: Path,
    *,
    profile: ComsolVersionProfile = PROFILE_64,
) -> int | None:
    """Verify the manual step table and recover the BDF1 prefix even for older receipts."""
    if "bdf_fixed_step_s" not in stage:
        return None
    measured = fixed_bdf.verify(stage, path, profile=profile)
    for key, value in measured.items():
        if fixed_bdf.ORDER not in stage and key in ("bdf1_startup_steps", "bdf2_steps") and key not in cp:
            continue
        if cp.get(key) != value:
            raise ModelValidationError("Fixed BDF log differs from checkpoint")
    return measured["bdf1_startup_steps"]


def bind_reference(
    directory: Path,
    ref: dict,
    source_sha256: str,
    plan: list[dict],
    checks: list[dict],
    *,
    window: tuple[str, int, int] | None = None,
    mode: str = "segmentation",
    profile: ComsolVersionProfile = PROFILE_64,
) -> dict[str, Any]:
    """A time-aligned comparison must never interpolate or infer a missing value."""
    if (
        ref.get("state") != "succeeded"
        or len(ref.get("plan", ())) != 1
        or len(ref.get("checkpoints", ())) != 1
        or ref.get("source_sha256") != source_sha256
    ):
        raise ModelValidationError("Reference must be a successful single solve of the same input")
    stage = ref["plan"][0]
    cp = ref["checkpoints"][0]
    if any(k in item for item in (ref, stage, cp) for k in _HISTORY_EVIDENCE):
        raise ModelValidationError("The continuous reference cannot apply a restart history policy")
    times = [plan[0]["times"][0]] + [t for s in plan for t in s["times"][1:]]
    if (
        stage.get("transient_mode") != "restart"
        or stage.get("seed") is not False
        or stage.get("times") != times
        or cp.get("saved_frames") != len(times)
        or not cp.get("sha256")
        or cp["sha256"] != ref.get("output_sha256")
        or (
            mode != "backend"
            and any(stage.get("solver_backend", "cpu") != s.get("solver_backend", "cpu") for s in plan)
        )
        or any(stage.get(k) != s.get(k) for s in plan for k in _STEP_KEYS if k != "solver_backend")
        or any(stage.get("bdf_fixed_step_s") != s.get("bdf_fixed_step_s") for s in plan)
        or any(fixed_bdf.order(stage) != fixed_bdf.order(s) for s in plan)
        or any(stage.get(k) != s.get(k) for s in plan for k in bdf_tolerance.KEYS)
        or any(stage.get("solver_cores") != s.get("solver_cores") for s in plan)
        or (mode != "backend" and any(stage.get("gpu_options") != s.get("gpu_options") for s in plan))
    ):
        raise ModelValidationError("Reference solver, full time grid or base step controls differ")
    definitions = ref.get("quality_checks") or []
    evidence = cp.get("quality") or {}
    if not definitions or not evidence.get("series_sha256") or evidence.get("passed") is not True:
        raise ModelValidationError(
            "Reference lacks verified scalar history. Run a new continuous job"
        )
    indices = {metric_key(c): i for i, c in enumerate(definitions)}
    selected = {}
    for item in checks:
        if "max_abs_error" not in item:
            continue
        index = indices.get(metric_key(item))
        if index is None:
            raise ModelValidationError(f"Reference metric definition differs for {item['name']}")
        selected[item["name"]] = index
    attempt = cp.get("attempt")
    if type(attempt) is not int or attempt < 1:
        raise ModelValidationError("Invalid reference attempt")
    path = directory / f"attempt-{attempt}-stage-1.log"
    try:
        if path.is_symlink() or not path.is_file() or path.resolve().parent != directory.resolve():
            raise ValueError("Reference log missing or redirected")
        extra = (
            backend_reference.bind(ref, plan[0], cp, path, profile=profile)
            if mode == "backend"
            else {}
        )
        if mode != "backend" and any(
            k in stage for k in (*bdf_tolerance.KEYS, "solver_cores", "gpu_options")
        ):
            solver_backend.verify_saved_log(cp, path, profile=profile, job=ref)
        verify_fixed_log(stage, cp, path, profile=profile)
        with path.open("rb") as stream:
            if window is None:
                rows = read_metrics(stream, len(definitions), len(times), profile=profile)
                if (
                    not all(math.isfinite(x) for row in rows for x in row)
                    or series_digest(stage, definitions, rows) != evidence["series_sha256"]
                ):
                    raise ValueError("Reference data or definitions changed")
                data = {k: rows[v] for k, v in selected.items()}
            else:
                name, offset, limit = window
                values = verified_window(
                    stream,
                    stage,
                    definitions,
                    len(times),
                    evidence["series_sha256"],
                    selected.get(name, -1),
                    offset,
                    limit,
                    profile=profile,
                )
                data = {name: values} if name in selected else {}
    except (OSError, ValueError) as exc:
        if window is not None:
            raise ModelValidationError("Cannot verify continuous reference series") from exc
        raise ModelValidationError(f"Cannot verify continuous reference: {exc}") from exc

    return {
        "receipt": dict(
            job_id=ref["job_id"],
            checkpoint_sha256=cp["sha256"],
            series_sha256=evidence["series_sha256"],
            frames=len(times),
            metrics=list(selected),
            **{k: stage[k] for k in (*bdf_tolerance.KEYS, fixed_bdf.ORDER) if k in stage},
            **({"solver_cores": stage["solver_cores"]} if "solver_cores" in stage else {}),
            **extra,
        ),
        "times": times,
        "rows": data,
    }
