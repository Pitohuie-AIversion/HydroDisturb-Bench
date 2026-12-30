"""Bind solver output to an accepted continuous MCP run, using local job IDs only."""

from __future__ import annotations

import base64
import hashlib
import json
import math
import struct
from pathlib import Path
from typing import Any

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
_STEP_KEYS = ("solver", "bdf_steps_per_interval", "max_step_s", "initial_step_s")


def check_request(plan: list[dict], checks: list[dict], job_id: str | None) -> None:
    required = any("max_abs_error" in c for c in checks)
    if job_id is None and not required:
        return
    if not required or not isinstance(job_id, str) or not job_id:
        raise ValueError("Set reference_job_id and max_abs_error together")
    if len(plan) < 2 or any("times" not in s or s.get("transient_mode") != "restart" for s in plan):
        raise ValueError("A continuous reference requires a segmented restart without study stages")


def metric_key(check: dict) -> tuple:
    return tuple(check.get(key) for key in _METRIC_KEYS)


def acceptance_digest(job: dict, checkpoint: dict) -> str:
    """Bind the accepted measurement report to its checkpoint, baseline and tolerances."""
    payload: list[Any] = [
        job.get("reference"),
        job.get("quality_checks"),
        checkpoint.get("sha256"),
        checkpoint.get("quality"),
        checkpoint.get("index"),
    ]
    if "restart_trials" in checkpoint:
        payload.append(checkpoint["restart_trials"])
        payload.append({k: checkpoint[k] for k in RESTART_FIELDS if k in checkpoint})
    try:
        data = json.dumps(payload, sort_keys=True, allow_nan=False, separators=(",", ":"))
    except ValueError as exc:
        raise ModelValidationError("Malformed reference evidence") from exc
    return hashlib.sha256(data.encode()).hexdigest()


def series_digest(stage: dict, checks: list[dict], rows: list[list[float]]) -> str:
    """Bind the time axis and ordered definitions to exact IEEE-754 measurements."""
    header = [stage["times"], [stage.get(k) for k in _STEP_KEYS], [metric_key(c) for c in checks]]
    h = hashlib.sha256(json.dumps(header, allow_nan=False, separators=(",", ":")).encode())
    for row in rows:
        for i in range(0, len(row), 256):
            chunk = row[i : i + 256]
            h.update(struct.pack(f">{len(chunk)}d", *chunk))
    return h.hexdigest()


def read_metrics(
    lines: Any,
    count: int,
    frames: int | None,
    *,
    metric_prefix: bytes | str | None = None,
    profile: ComsolVersionProfile = PROFILE_64,
) -> list[list[float]]:
    if metric_prefix is None:
        prefix = profile.metric_marker.encode("ascii")
    elif isinstance(metric_prefix, str):
        prefix = metric_prefix.encode("ascii")
    else:
        prefix = metric_prefix
    result: list[list[float]] = [[] for _ in range(count)]
    for line in lines:
        if not line.startswith(prefix):
            continue
        raw_index, raw_offset, raw_size, payload = line[len(prefix) :].split()
        index, offset, size = int(raw_index), int(raw_offset), int(raw_size)
        if frames is None:
            frames = size
        if not 0 <= index < count or size != frames or not 0 <= offset < size:
            raise ValueError("Unexpected quality metric or frame count")
        row = result[index]
        if offset != len(row):
            raise ValueError("Duplicate or missing quality frames")
        chunk = base64.b64decode(payload, validate=True)
        n = min(256, size - offset)
        if len(chunk) != n * 8:
            raise ValueError("Truncated quality metric")
        row.extend(struct.unpack(f">{n}d", chunk))
    if not frames or any(len(r) != frames for r in result):
        raise ValueError("Missing quality metric readback")
    return result


def bind_reference(
    directory: Path,
    ref: dict,
    source_sha256: str,
    plan: list[dict],
    checks: list[dict],
    *,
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
    times = [plan[0]["times"][0]] + [t for s in plan for t in s["times"][1:]]
    if (
        stage.get("transient_mode") != "restart"
        or stage.get("seed") is not False
        or stage.get("times") != times
        or cp.get("saved_frames") != len(times)
        or not cp.get("sha256")
        or cp["sha256"] != ref.get("output_sha256")
        or any(stage.get(k) != s.get(k) for s in plan for k in _STEP_KEYS)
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
        with path.open("rb") as stream:
            rows = read_metrics(stream, len(definitions), len(times), profile=profile)
        if (
            not all(math.isfinite(x) for row in rows for x in row)
            or series_digest(stage, definitions, rows) != evidence["series_sha256"]
        ):
            raise ValueError("Reference data or definitions changed")
    except (OSError, ValueError) as exc:
        raise ModelValidationError(f"Cannot verify continuous reference: {exc}") from exc

    return {
        "receipt": dict(
            job_id=ref["job_id"],
            checkpoint_sha256=cp["sha256"],
            series_sha256=evidence["series_sha256"],
            frames=len(times),
            metrics=list(selected),
        ),
        "times": times,
        "rows": {k: rows[v] for k, v in selected.items()},
    }
