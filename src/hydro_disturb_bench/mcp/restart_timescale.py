"""Estimate a Variables initialization timescale from a committed transient solution."""

from __future__ import annotations

import json
import math
import re
from pathlib import Path

from ..comsol_java.bridge import compute_file_hash
from ..comsol_java.errors import ModelValidationError
from ..comsol_toolbox.toolbox import execute_java
from . import checkpoint_series, restart_variables

_MARKER = "HYDRO_RESTART_SCALE="
_NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")
_FIELD = re.compile(r"[A-Za-z_][A-Za-z0-9_]*(?:\.[A-Za-z_][A-Za-z0-9_]*)+")


def validate_fields(fields: list[str]) -> None:
    if (
        not isinstance(fields, list)
        or not 1 <= len(fields) <= 3
        or not all(isinstance(f, str) and _FIELD.fullmatch(f) for f in fields)
        or len(set(fields)) != len(fields)
        or len({f.split(".", 1)[0] for f in fields}) != 1
    ):
        raise ValueError("Specify one to three distinct qualified DOF names from one component")


def _snippet(tag: str, fields: list[str]) -> str:
    if not isinstance(tag, str) or not _NAME.fullmatch(tag):
        raise ModelValidationError("Invalid checkpoint solver tag")
    names = ",".join(json.dumps(f) for f in fields)
    return (
        f"""
    var hdSol=model.sol("{tag}");
    String[] hdFields=new String[]{{{names}}};
    """
        + """
    double[] hdTimes=hdSol.getPVals();
    int hdN=hdTimes.length;
    if (hdN<2 || !hdSol.isRealPVals() || !hdSol.isRealU(hdN) || !hdSol.isRealUDot(hdN))
        throw new IllegalArgumentException("Expected real checkpoint times, solution and derivative");
    var hdMap=hdSol.xmeshInfo().dofs();
    String[] hdNames=hdMap.dofNames();
    int[] hdFi=hdMap.nameInds(),hdIx=hdMap.solVectorInds();
    double[] hdU=hdSol.getU(hdN),hdD=hdSol.getUDot(hdN);
    if (hdFi.length!=hdIx.length || hdU.length!=hdD.length)
        throw new IllegalStateException("Inconsistent checkpoint vector lengths");
    var hdSelectedNames=java.util.Arrays.asList(hdFields);
    int[] hdCounts=new int[hdFields.length];
    boolean[] hdSelected=new boolean[hdU.length];
    double hdNorm=0,hdRate=0;
    for (int j=0;j<hdIx.length;j++) {
        int field=hdSelectedNames.indexOf(hdNames[hdFi[j]]);
        if (field<0) continue;
        int k=hdIx[j];
        if (k<0 || k>=hdU.length || hdSelected[k] ||
                !Double.isFinite(hdU[k]) || !Double.isFinite(hdD[k]))
            throw new IllegalStateException("Invalid or duplicate checkpoint DOF");
        hdSelected[k]=true;
        hdCounts[field]++;
        hdNorm=Math.hypot(hdNorm,hdU[k]);
        hdRate=Math.hypot(hdRate,hdD[k]);
    }
    double hdCos=0;
    if (hdNorm>0 && hdRate>0) {
        double correction=0;
        for (int k=0;k<hdU.length;k++) if (hdSelected[k]) {
            double term=(hdU[k]/hdNorm)*(hdD[k]/hdRate)-correction;
            double next=hdCos+term;
            correction=(next-hdCos)-term;
            hdCos=next;
        }
        hdCos=Math.max(-1,Math.min(1,hdCos));
    }
    var hdCountText=new java.util.StringJoiner(",");
    for (int count:hdCounts) hdCountText.add(Integer.toString(count));
    System.out.println("HYDRO_RESTART_SCALE="+hdN+" "+hdTimes[hdN-1]+" "+hdU.length+
        " "+hdCountText+" "+hdNorm+" "+hdRate+" "+hdCos);
    """
    )


def _decode(log: str, cp: dict, fields: list[str]) -> dict:
    try:
        (line,) = [s[len(_MARKER) :] for s in log.splitlines() if s.startswith(_MARKER)]
        frames, last, size, text, u, du, cosine = line.split()
        counts = [int(v) for v in text.split(",")]
        norm, rate, alignment = float(u), float(du), float(cosine)
        if (
            int(frames) != cp["saved_frames"]
            or float(last) != cp["time_s"]
            or ("solver_dofs" in cp and int(size) != cp["solver_dofs"])
            or len(counts) != len(fields)
            or min(counts) < 1
            or sum(counts) > int(size)
            or not 0 <= norm < math.inf
            or not 0 <= rate < math.inf
            or not -1 <= alignment <= 1
            or (not (norm and rate) and alignment != 0)
        ):
            raise ValueError
        ratio = restart_variables.validate(norm / rate) if norm and rate else None
    except (ValueError, AttributeError, TypeError, ArithmeticError, LookupError) as exc:
        raise ModelValidationError(
            "Cannot verify checkpoint fields, time, DOFs or derivative norms"
        ) from exc
    return dict(
        field_names=fields,
        dof_counts=counts,
        vector_length=int(size),
        value_l2=norm,
        derivative_l2=rate,
        alignment=alignment,
        norm_ratio_s=ratio,
        candidate={restart_variables.KEY: ratio} if ratio is not None else None,
    )


def estimate(d: Path, job: dict, index: int, fields: list[str], timeout: float) -> dict:
    """Open only the committed MPH. Never expose individual DOFs or run a solver."""
    cp = job["checkpoints"][index - 1]
    stage = job["plan"][index - 1]
    path = checkpoint_series.accepted_log(d, cp, index, job["attempt"]).with_suffix(".mph")
    if (
        path.is_symlink()
        or not path.is_file()
        or path.resolve().parent != d.resolve()
        or compute_file_hash(path) != cp["sha256"]
    ):
        raise ModelValidationError("Missing or changed checkpoint model")
    result = execute_java(
        java_snippet=_snippet(stage["solver"], fields),
        source_model=path,
        timeout_sec=timeout,
    )
    if result.get("status") != "SUCCESS" or result.get("source_sha256") != cp["sha256"]:
        raise ModelValidationError("Checkpoint digest mismatch during timescale inspection")
    return dict(
        job_id=job["job_id"],
        checkpoint_index=index,
        checkpoint_sha256=cp["sha256"],
        time_s=cp["time_s"],
        solver_tag=stage["solver"],
        **_decode(result.get("log", ""), cp, fields),
    )
