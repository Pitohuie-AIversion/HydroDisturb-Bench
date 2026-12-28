"""Extract stage-local scalars in the solver JVM without persisting evaluation nodes."""

from __future__ import annotations

import base64
from bisect import bisect_left
from pathlib import Path

from ..comsol_java.errors import ComsolError
from .quality import assess, spatial_dimension
from .reference_error import evaluate_reference
from .reference_run import read_metrics, series_digest
from .safety import ERR_RESULT_QUALITY_FAILED


def _encoded(value: str) -> str:
    payload = base64.b64encode(value.encode()).decode()
    return f'new String(Base64.getDecoder().decode("{payload}"),StandardCharsets.UTF_8)'


def evaluation_code(checks: list[dict], *, study: bool = False) -> str:
    """Bind a temporary Solution dataset to the target solver, never to the default dataset."""
    definitions = []
    for item in checks:
        fields = ("method", "expression", "unit", "component", "selection", "reference_selection")
        fields_java = [_encoded(item.get(k, "")) for k in fields]
        fields_java.append(f'"{spatial_dimension(item["method"])}"')
        definitions.append("{" + ",".join(fields_java) + "}")
    sequence = "String hdSolver=sol.tag();"
    if study:
        sequence = """
        String hdSolver=null;
        for (String key:study.getSolverSequences("All")) {
            if (!model.sol(key).isAttached() || model.sol(key).isEmpty()) continue;
            if (hdSolver!=null) throw new IllegalStateException("Ambiguous study results, specify solver_tag");
            hdSolver=key;
        }
        if (hdSolver==null) throw new IllegalStateException("Missing attached study result");
        """
    return (
        """
    {
    """
        + sequence
        + """
    String[][] hdCriteria={"""
        + ",".join(definitions)
        + """};
    String hdData=model.result().dataset().uniquetag("hdQuality");
    model.result().dataset().create(hdData,"Solution");
    try {
        var ds=model.result().dataset(hdData);
        ds.set("solution",hdSolver);
        if (!hdSolver.equals(ds.getString("solution")))
            throw new IllegalStateException("Quality dataset is not bound to the requested solver");
        for (int i=0;i<hdCriteria.length;i++) {
            String[] spec=hdCriteria[i];
            if (!spec[3].isEmpty()) {
                String[] geoms=model.component(spec[3]).geom().tags();
                if (!spec[3].equals(ds.getString("comp"))) ds.set("comp",spec[3]);
                if (geoms.length!=1 || !spec[3].equals(ds.getString("comp")) ||
                        !geoms[0].equals(ds.getString("geom")) ||
                        !hdSolver.equals(ds.getString("solution")))
                    throw new IllegalStateException("Ambiguous quality dataset geometry at check "+i);
            }
            double[] values=null;
            for (int side=0;side<(spec[5].isEmpty()?1:2);side++) {
                String id=model.result().numerical().uniquetag("hdMetric");
                model.result().numerical().create(id,spec[0]);
                try {
                    var a=model.result().numerical(id);
                    a.set("data",hdData);
                    if (!spec[3].isEmpty()) {
                        String tag=spec[4+side];
                        var selected=model.component(spec[3]).selection(tag);
                        int[] dims={Integer.parseInt(spec[6])};
                        if (!Arrays.equals(dims,selected.dimension()) || selected.entities().length==0)
                            throw new IllegalArgumentException("Invalid quality selection "+tag);
                        a.selection().named(tag);
                        if (!tag.equals(a.selection().named()) ||
                                !Arrays.equals(a.selection().dimension(),dims) ||
                                !Arrays.equals(a.selection().entities(),selected.entities()))
                            throw new IllegalStateException("Quality selection readback mismatch "+tag);
                    }
                    a.set("expr",new String[]{spec[1]});
                    if (!spec[2].isEmpty()) a.set("unit",new String[]{spec[2]});
                    double[][] data=a.getReal();
                    if (a.isComplex() || data.length!=1 || data[0].length==0)
                        throw new IllegalStateException("Quality check needs one real scalar per frame");
                    if (!spec[2].isEmpty() && !spec[2].equals(a.getStringArray("unit")[0]))
                        throw new IllegalStateException("Quality unit readback mismatch at check "+i);
                    if (side==0) values=data[0].clone();
                    else {
                        if (values.length!=data[0].length)
                            throw new IllegalStateException("Quality selections have different frame counts");
                        for (int j=0;j<values.length;j++) values[j]-=data[0][j];
                    }
                } finally { model.result().numerical().remove(id); }
            }
            // Bounded lines keep the Java bridge and the job log independent of total frame count.
            for (int j=0;j<values.length;j+=256) {
                int n=Math.min(256,values.length-j);
                var chunk=java.nio.ByteBuffer.allocate(n*8);
                for (int k=0;k<n;k++) chunk.putDouble(values[j+k]);
                System.out.println("HYDRO_METRIC="+i+" "+j+" "+values.length+" "+
                    Base64.getEncoder().encodeToString(chunk.array()));
            }
        }
    } finally { model.result().dataset().remove(hdData); }
    }
    """
    )


def check_result(
    checks: list[dict],
    progress: Path,
    log: str,
    frames: int | None,
    previous: dict | None,
    *,
    stage: dict | None = None,
    reference: dict | None = None,
) -> dict:
    """Read the full private worker log when the subprocess returned only its tail."""
    try:
        if progress.is_file():
            with progress.open("rb") as stream:
                rows = read_metrics(stream, len(checks), frames)
        else:
            rows = read_metrics(log.encode().splitlines(), len(checks), frames)
        report = assess(checks, rows, previous)
        if stage and stage.get("transient_mode") in ("restart", "replay") and report["passed"]:
            report["series_sha256"] = series_digest(stage, checks, rows)
        first_new_frame = None
        if reference:
            if not stage or "times" not in stage:
                raise ValueError("Missing transient stage for reference comparison")
            times = reference["times"]
            offset = bisect_left(times, stage["times"][0])
            if times[offset : offset + len(stage["times"])] != stage["times"]:
                raise ValueError("Reference is not on the requested output grid")
            if stage.get("transient_mode") == "replay":
                # Free BDF may cross a target before the stop condition fires.
                # Verify every frame actually saved, including any beyond the target.
                required = offset + len(stage["times"])
                if "bdf_steps_per_interval" in stage:
                    valid = (
                        type(frames) is int and required <= frames <= len(times)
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
                continue  # Preserve the explicit nonfinite frame failure.
            comparison = evaluate_reference(
                row,
                reference["rows"][check["name"]],
                times,
                offset=offset,
                restart=stage["seed"],
                first_new_frame=first_new_frame,
                max_abs_error=check["max_abs_error"],
                max_first_new_error=check.get("max_first_new_error"),
            )
            item["reference"] = comparison
            if not comparison["passed"]:
                item["failures"].extend(comparison["failures"])
                item["passed"] = report["passed"] = False
        return report
    except (OSError, ValueError) as exc:
        raise ComsolError(ERR_RESULT_QUALITY_FAILED, f"Invalid quality readback: {exc}") from exc
