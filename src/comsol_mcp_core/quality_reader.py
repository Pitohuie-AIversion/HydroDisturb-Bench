"""Extract stage-local scalars in the solver JVM without persisting evaluation nodes."""

from __future__ import annotations

import base64
import math
from bisect import bisect_left
from collections.abc import Callable
from pathlib import Path
from typing import Any

from .compatibility import PROFILE_64, ComsolVersionProfile
from .errors import ComsolError
from .quality import assess, spatial_dimension
from .reference_run import read_metrics, series_digest
from .safety import ERR_RESULT_QUALITY_FAILED


def _finite(value: object, field: str) -> float:
    if type(value) not in (int, float) or not -math.inf < value < math.inf:
        raise ValueError(f"{field} must be a finite number")
    try:
        return float(value)
    except OverflowError as exc:
        raise ValueError(f"{field} is outside the floating-point range") from exc


def evaluate_reference(
    values: list[float],
    reference: list[float],
    times: list[float],
    *,
    offset: int,
    restart: bool,
    max_abs_error: float,
    max_first_new_error: float | None = None,
    first_new_frame: int | None = None,
) -> dict[str, Any]:
    """Compare a transient segment with a continuous solution on the same output grid."""
    if not all(isinstance(row, list) and row for row in (values, reference, times)):
        raise ValueError("values, reference and times must be nonempty lists")
    if len(reference) != len(times):
        raise ValueError("Reference values must cover the full time grid")
    if type(offset) is not int or offset < 0 or offset + len(values) > len(times):
        raise ValueError("Segment falls outside the reference grid")
    if type(restart) is not bool or (restart and len(values) < 2):
        raise ValueError("restart must be boolean and a restart must include a new frame")
    if first_new_frame is not None and (
        type(first_new_frame) is not int or not 2 <= first_new_frame <= len(values)
    ):
        raise ValueError("first_new_frame must fall inside the segment")
    limit = _finite(max_abs_error, "max_abs_error")
    first_limit = (
        None if max_first_new_error is None else _finite(max_first_new_error, "max_first_new_error")
    )
    if limit < 0 or (first_limit is not None and first_limit < 0):
        raise ValueError("Reference tolerances must be nonnegative")

    previous = -math.inf
    peak = 0.0
    for t, ref in zip(times, reference, strict=True):
        t = _finite(t, "time")
        if t <= previous:
            raise ValueError("Reference times must be strictly increasing")
        previous = t
        peak = max(peak, abs(_finite(ref, "reference")))

    failures: dict[str, dict[str, Any]] = {}
    worst = -1.0
    worst_frame = 1
    worst_time = None
    first_error = first_time = None
    target_frame = first_new_frame if first_new_frame is not None else (2 if restart else None)
    for frame, value in enumerate(values, start=1):
        index = offset + frame - 1
        t = float(times[index])
        delta = _finite(_finite(value, "value") - float(reference[index]), "signed error")
        error = abs(delta)
        if error > worst:
            worst, worst_frame, worst_time = error, frame, t
        if error > limit and "max_abs_error" not in failures:
            failures["max_abs_error"] = dict(
                reason="max_abs_error",
                frame=frame,
                value=error,
                limit=limit,
                signed_error=delta,
                time_s=t,
            )
        if target_frame is not None and frame == target_frame:
            first_error, first_time = delta, t
            if first_limit is not None and error > first_limit:
                failures["max_first_new_error"] = dict(
                    reason="max_first_new_error",
                    frame=frame,
                    value=error,
                    limit=first_limit,
                    signed_error=delta,
                    time_s=t,
                )
    fraction = _finite(worst / peak, "peak error fraction") if peak else None
    ref_index = offset + (target_frame - 1 if target_frame is not None else 1)
    return {
        "passed": not failures,
        "failures": list(failures.values()),
        "max_abs_error": worst,
        "max_abs_error_frame": worst_frame,
        "max_abs_error_time_s": worst_time,
        "worst_value": values[worst_frame - 1],
        "worst_reference_value": reference[offset + worst_frame - 1],
        "first_new_signed_error": first_error,
        "first_new_time_s": first_time,
        "first_new_value": values[target_frame - 1] if target_frame is not None else None,
        "first_new_reference_value": reference[ref_index] if target_frame is not None else None,
        "peak_reference": peak,
        "max_error_fraction_of_peak": fraction,
    }


def _encoded(value: str) -> str:
    payload = base64.b64encode(value.encode()).decode()
    return f'new String(Base64.getDecoder().decode("{payload}"),StandardCharsets.UTF_8)'


def evaluation_code(
    checks: list[dict[str, Any]],
    *,
    study: bool = False,
    profile: ComsolVersionProfile = PROFILE_64,
) -> str:
    """Bind a temporary Solution dataset to the target solver without persisting nodes."""
    vp = profile.var_prefix
    metric_prefix = profile.metric_marker
    seq_arg = profile.solver_sequences_arg
    definitions = []
    for item in checks:
        fields = ("method", "expression", "unit", "component", "selection", "reference_selection")
        fields_java = [_encoded(item.get(k, "")) for k in fields]
        fields_java.append(f'"{spatial_dimension(item["method"])}"')
        definitions.append("{" + ",".join(fields_java) + "}")

    solver_var = f"{vp}Solver"
    criteria_var = f"{vp}Criteria"
    data_var = f"{vp}Data"
    ds_tag_prefix = f"{vp}Quality"
    metric_tag_prefix = f"{vp}Metric"

    sequence = f"String {solver_var} = sol.tag();"
    if study:
        attached_check = "!model.sol(key).isAttached() || " if profile.version == "6.4" else ""
        sequence = f"""
        String {solver_var} = null;
        String[] seqTags = study.getSolverSequences("{seq_arg}");
        for (int si = 0; si < seqTags.length; si++) {{
            String key = seqTags[si];
            if ({attached_check}model.sol(key).isEmpty()) continue;
            if ({solver_var} != null) throw new IllegalStateException("Ambiguous study results, specify solver_tag");
            {solver_var} = key;
        }}
        if ({solver_var} == null) throw new IllegalStateException("Missing attached study result");
        """

    entities_call = (
        "readSelectionEntities(selected)"
        if profile.version in ("5.5", "6.0")
        else "selected.entities()"
    )
    sel_entities_call = (
        "readSelectionEntities(a.selection())"
        if profile.version in ("5.5", "6.0")
        else "a.selection().entities()"
    )
    return (
        f"""
    {{
    {sequence}
    String[][] {criteria_var} = {{"""
        + ",".join(definitions)
        + f"""}};
    String {data_var} = model.result().dataset().uniquetag("{ds_tag_prefix}");
    model.result().dataset().create({data_var}, "Solution");
    try {{
        DatasetFeature ds = model.result().dataset({data_var});
        ds.set("solution", {solver_var});
        if (!{solver_var}.equals(ds.getString("solution")))
            throw new IllegalStateException("Quality dataset is not bound to the requested solver");
        for (int i = 0; i < {criteria_var}.length; i++) {{
            String[] spec = {criteria_var}[i];
            if (!spec[3].isEmpty()) {{
                String[] geoms = model.component(spec[3]).geom().tags();
                if (!spec[3].equals(ds.getString("comp"))) ds.set("comp", spec[3]);
                if (geoms.length != 1 || !spec[3].equals(ds.getString("comp")) ||
                        !geoms[0].equals(ds.getString("geom")) ||
                        !{solver_var}.equals(ds.getString("solution")))
                    throw new IllegalStateException("Ambiguous quality dataset geometry at check " + i);
            }}
            double[] values = null;
            for (int side = 0; side < (spec[5].isEmpty() ? 1 : 2); side++) {{
                String id = model.result().numerical().uniquetag("{metric_tag_prefix}");
                model.result().numerical().create(id, spec[0]);
                try {{
                    NumericalFeature a = model.result().numerical(id);
                    a.set("data", {data_var});
                    if (!spec[3].isEmpty()) {{
                        String tag = spec[4 + side];
                        SelectionFeature selected = model.component(spec[3]).selection(tag);
                        int[] dims = {{Integer.parseInt(spec[6])}};
                        if (!Arrays.equals(dims, selected.dimension()) || {entities_call}.length == 0)
                            throw new IllegalArgumentException("Invalid quality selection " + tag);
                        a.selection().named(tag);
                        if (!tag.equals(a.selection().named()) ||
                                !Arrays.equals(a.selection().dimension(), dims) ||
                                !Arrays.equals({sel_entities_call}, {entities_call}))
                            throw new IllegalStateException("Quality selection readback mismatch " + tag);
                    }}
                    a.set("expr", new String[]{{spec[1]}});
                    if (!spec[2].isEmpty()) a.set("unit", new String[]{{spec[2]}});
                    double[][] data = a.getReal();
                    if (a.isComplex() || data.length != 1 || data[0].length == 0)
                        throw new IllegalStateException("Quality check needs one real scalar per frame");
                    if (!spec[2].isEmpty() && !spec[2].equals(a.getStringArray("unit")[0]))
                        throw new IllegalStateException("Quality unit readback mismatch at check " + i);
                    if (side == 0) values = data[0].clone();
                    else {{
                        if (values.length != data[0].length)
                            throw new IllegalStateException("Quality selections have different frame counts");
                        for (int j = 0; j < values.length; j++) values[j] -= data[0][j];
                    }}
                }} finally {{ model.result().numerical().remove(id); }}
            }}
            for (int j = 0; j < values.length; j += 256) {{
                int n = Math.min(256, values.length - j);
                java.nio.ByteBuffer chunk = java.nio.ByteBuffer.allocate(n * 8);
                for (int k = 0; k < n; k++) chunk.putDouble(values[j + k]);
                System.out.println("{metric_prefix}" + i + " " + j + " " + values.length + " " +
                    Base64.getEncoder().encodeToString(chunk.array()));
            }}
        }}
    }} finally {{ model.result().dataset().remove({data_var}); }}
    }}
    """
    )


def check_result(
    checks: list[dict[str, Any]],
    progress: Path,
    log: str,
    frames: int | None,
    previous: dict[str, Any] | None,
    *,
    stage: dict[str, Any] | None = None,
    reference: dict[str, Any] | None = None,
    profile: ComsolVersionProfile = PROFILE_64,
    evaluate_ref_fn: Callable[..., dict[str, Any]] | None = None,
    read_metrics_fn: Callable[..., list[list[float]]] | None = None,
    series_digest_fn: Callable[..., str] | None = None,
) -> dict[str, Any]:
    """Read the full private worker log when the subprocess returned only its tail."""
    eval_ref = evaluate_reference if evaluate_ref_fn is None else evaluate_ref_fn
    reader = read_metrics if read_metrics_fn is None else read_metrics_fn
    digest_fn = series_digest if series_digest_fn is None else series_digest_fn
    metric_prefix_bytes = profile.metric_marker.encode("ascii")

    def _call_read(stream: Any) -> list[list[float]]:
        if read_metrics_fn is not None:
            return reader(stream, len(checks), frames)
        return reader(stream, len(checks), frames, metric_prefix=metric_prefix_bytes)

    try:
        if progress.is_file():
            with progress.open("rb") as stream:
                rows = _call_read(stream)
        else:
            rows = _call_read(log.encode().splitlines())
        report = assess(checks, rows, previous)
        if stage and stage.get("transient_mode") in ("restart", "replay") and report["passed"]:
            report["series_sha256"] = digest_fn(stage, checks, rows)
        first_new_frame = None
        if reference:
            if not stage or "times" not in stage:
                raise ValueError("Missing transient stage for reference comparison")
            times = reference["times"]
            offset = bisect_left(times, stage["times"][0])
            if times[offset : offset + len(stage["times"])] != stage["times"]:
                raise ValueError("Reference is not on the requested output grid")
            if stage.get("transient_mode") == "replay":
                required = offset + len(stage["times"])
                if "bdf_steps_per_interval" in stage:
                    valid = (
                        type(frames) is int
                        and required <= frames <= len(times)
                        and stage.get("timeline") == times
                    )
                else:
                    valid = frames == required and stage.get("timeline") == times[:required]
                if not valid:
                    raise ValueError("Replay does not cover the requested reference prefix")
                first_new_frame = offset + 2 if offset else None
                offset = 0
        for check, row, item in zip(checks, rows, report["checks"], strict=True):
            if "max_abs_error" not in check:
                continue
            if not reference or check["name"] not in reference["rows"]:
                raise ValueError("Missing continuous reference")
            if item["finite_frames"] != len(row):
                continue
            kwargs: dict[str, Any] = {
                "offset": offset,
                "restart": stage["seed"],
                "max_abs_error": check["max_abs_error"],
                "max_first_new_error": check.get("max_first_new_error"),
            }
            if first_new_frame is not None:
                kwargs["first_new_frame"] = first_new_frame
            comparison = eval_ref(row, reference["rows"][check["name"]], times, **kwargs)
            item["reference"] = comparison
            if not comparison["passed"]:
                item["failures"].extend(comparison["failures"])
                item["passed"] = report["passed"] = False
        return report
    except (OSError, ValueError) as exc:
        raise ComsolError(ERR_RESULT_QUALITY_FAILED, f"Invalid quality readback: {exc}") from exc
