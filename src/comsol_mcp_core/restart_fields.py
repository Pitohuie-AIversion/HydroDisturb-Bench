"""Opt-in readback of the copied seed and the first frame produced by a real restart."""

from __future__ import annotations

import hashlib
import json
import math
import re
import sys

from .compatibility import PROFILE_64, ComsolVersionProfile
from .errors import ModelValidationError

KEY = "restart_probe_fields"
RESULT = "restart_field_diagnostics"
MARKER = "HYDRO_RESTART_FIELDS="
LIMITS = "restart_field_limits"
FAILURES = "restart_field_failures"
PIN = "restart_field_limits_sha256"
_QUANTITIES = ("value", "derivative")
ZERO_PEAK = "max_abs_jump_from_zero"
_NORMS = ("max_abs_jump", "rms_jump", ZERO_PEAK)
_NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_]*(?:\.[A-Za-z_][A-Za-z0-9_]*)+")
_KEYS = ("changed", "seed_max_abs", "start_max_abs", "max_abs_jump", "rms_jump")


def marker(profile: ComsolVersionProfile = PROFILE_64) -> str:
    return f"{profile.log_prefix}_RESTART_FIELDS="


def validate(fields: list[str]) -> None:
    if (
        not isinstance(fields, list)
        or not 1 <= len(fields) <= 8
        or not all(isinstance(f, str) and len(f) <= 128 and _NAME.fullmatch(f) for f in fields)
        or len(set(fields)) != len(fields)
    ):
        raise ValueError(
            "restart_probe_fields requires 1 to 8 distinct qualified ASCII DOF names (max 128 characters)"
        )


def _restart(stage: dict) -> bool:
    return (
        stage.get("seed") is True and "times" in stage and stage.get("transient_mode") == "restart"
    )


def validate_limits(limits: dict, fields: list[str]) -> None:
    if not isinstance(limits, dict) or not limits or not limits.keys() <= set(fields):
        raise ValueError(f"{LIMITS} requires a nonempty subset of {KEY}")
    for spec in limits.values():
        if not isinstance(spec, dict) or not spec or spec.keys() - set(_QUANTITIES):
            raise ValueError(f"{LIMITS} expects value and/or derivative for each field")
        for bounds in spec.values():
            if (
                not isinstance(bounds, dict)
                or not bounds
                or bounds.keys() - set(_NORMS)
                or any(
                    type(v) not in (int, float) or not 0 <= v <= sys.float_info.max
                    for v in bounds.values()
                )
            ):
                raise ValueError(
                    f"{LIMITS} requires finite nonnegative limits from {', '.join(_NORMS)}"
                )


def _pin(fields: list[str], limits: dict) -> str:
    payload = json.dumps([fields, limits], sort_keys=True, allow_nan=False, separators=(",", ":"))
    return hashlib.sha256(payload.encode()).hexdigest()


def configure(plan: list[dict], fields: list[str] | None, limits: dict | None = None) -> dict:
    if fields is None and limits is not None:
        if not isinstance(limits, dict):
            raise ValueError(f"{LIMITS} must be an object")
        fields = list(limits)
    if fields is None:
        return {}
    validate(fields)
    if not any(_restart(stage) for stage in plan):
        raise ValueError("restart_probe_fields requires a seeded transient restart")
    settings = {KEY: fields}
    if limits is not None:
        validate_limits(limits, fields)
        settings[LIMITS] = limits
        pin = _pin(fields, limits)
    for stage in plan:
        if limits is not None:
            stage[PIN] = pin
        if _restart(stage):
            stage.update(settings)
    return settings


def failures(stage: dict, record: dict) -> list[dict]:
    """Evaluate limits on the actual shared frame. Missing evidence is never a pass."""
    if LIMITS not in stage:
        return []
    result = []
    try:
        for field in stage[KEY]:
            spec = stage[LIMITS].get(field, {})
            for quantity in _QUANTITIES:
                bounds = spec.get(quantity, {})
                for metric in _NORMS:
                    if metric not in bounds:
                        continue
                    value = record[RESULT]["fields"][field][quantity][metric]
                    if type(value) not in (float, int) or not 0 <= value < math.inf:
                        raise ValueError
                    if value > bounds[metric]:
                        result.append(
                            dict(
                                field=field,
                                quantity=quantity,
                                metric=metric,
                                value=value,
                                limit=bounds[metric],
                            )
                        )
    except (LookupError, TypeError, ValueError, AttributeError) as exc:
        raise ModelValidationError("Missing or invalid restart field measurement") from exc
    return result


def assess(stage: dict, record: dict, quality: dict) -> dict:
    """Use the same hard gate for new measurements and reconstructed rejected trials."""
    violations = failures(stage, record)
    if not violations:
        return quality
    return {**quality, "passed": False, FAILURES: violations, RESULT: record[RESULT]}


def _verify_pin(item: dict, pin: str | None) -> None:
    if LIMITS in item:
        try:
            validate_limits(item[LIMITS], item[KEY])
            if _pin(item[KEY], item[LIMITS]) != pin:
                raise ValueError
        except (KeyError, ValueError, TypeError, ArithmeticError) as exc:
            raise ModelValidationError("Invalid saved restart field limits") from exc


def verify_plan(job: dict) -> None:
    plan = job["plan"]
    pin = None
    if LIMITS in job:
        try:
            validate(job[KEY])
            validate_limits(job[LIMITS], job[KEY])
            pin = _pin(job[KEY], job[LIMITS])
        except (KeyError, ValueError, TypeError, ArithmeticError) as exc:
            raise ModelValidationError("Invalid submitted restart field limits") from exc
    if KEY in job:
        try:
            validate(job[KEY])
        except ValueError as exc:
            raise ModelValidationError("Invalid saved restart probe fields") from exc
        if not any(_restart(stage) for stage in plan):
            raise ModelValidationError("No seeded stage for the requested restart probe")
    for stage in plan:
        enabled = KEY in job and _restart(stage)
        if (KEY in stage) != enabled or (enabled and stage[KEY] != job[KEY]):
            raise ModelValidationError("Restart probe fields differ from the requested plan")
        if (
            (LIMITS in stage) != (enabled and pin is not None)
            or (PIN in stage) != (pin is not None)
            or stage.get(PIN) != pin
            or (LIMITS in stage and stage[LIMITS] != job[LIMITS])
        ):
            raise ModelValidationError("Restart field limits differ from the submitted plan")
        _verify_pin(stage, pin)

    for cp, stage in zip(job["checkpoints"], plan, strict=False):
        enabled = KEY in stage
        if (KEY in cp) != enabled or (RESULT in cp) != enabled or cp.get(KEY) != stage.get(KEY):
            raise ModelValidationError("Saved restart probe differs from the stage")
        if enabled and not isinstance(cp[RESULT], dict):
            raise ModelValidationError("Missing restart field diagnostics")
        _verify_pin(cp, pin)
        if (
            (PIN in cp) != (PIN in stage)
            or FAILURES in cp
            or cp.get(PIN) != pin
            or (LIMITS in cp) != (LIMITS in stage)
            or cp.get(LIMITS) != stage.get(LIMITS)
            or failures(stage, cp)
        ):
            raise ModelValidationError(
                "Accepted checkpoint does not satisfy the submitted field limits"
            )


def _include_zeros(limits: dict | None) -> bool:
    return any(ZERO_PEAK in bounds for spec in (limits or {}).values() for bounds in spec.values())


def snippet(
    fields: list[str],
    seam_tolerance: float,
    limits: dict | None = None,
    *,
    profile: ComsolVersionProfile = PROFILE_64,
) -> str:
    validate(fields)
    names = ",".join(json.dumps(f) for f in fields)
    fields_marker = marker(profile)
    return (
        """
    {
        java.util.List<String> hdFields=java.util.Arrays.asList("""
        + names
        + """);
        com.comsol.model.SolverSequence hdSeedSol=model.sol(seed);
        com.comsol.model.XmeshInfoDofs hdSeedMap=hdSeedSol.xmeshInfo().dofs();
        com.comsol.model.XmeshInfoDofs hdRestartMap=sol.xmeshInfo().dofs();
        String[] hdNames=hdRestartMap.dofNames();
        int[] hdFi=hdRestartMap.nameInds(), hdIx=hdRestartMap.solVectorInds();
        if (hdFi.length!=hdIx.length || !java.util.Arrays.equals(hdNames,hdSeedMap.dofNames()) ||
            !java.util.Arrays.equals(hdFi,hdSeedMap.nameInds()) ||
            !java.util.Arrays.equals(hdIx,hdSeedMap.solVectorInds()))
            throw new IllegalStateException("Restart probe requires identical DOF mappings");
        double[] hdTimes=hdSeedSol.getPVals(), hdStarts=sol.getPVals();
        int hdEnd=hdTimes.length;
        double hdSeamTolerance="""
        + repr(float(seam_tolerance))
        + """;
        if (hdEnd==0 || hdStarts.length==0 ||
            !(Math.abs(hdTimes[hdEnd-1]-hdStarts[0])<=hdSeamTolerance) || !hdSeedSol.isRealPVals() ||
            !sol.isRealPVals() || !hdSeedSol.isRealU(hdEnd) || !sol.isRealU(1) ||
            !hdSeedSol.isRealUDot(hdEnd) || !sol.isRealUDot(1))
            throw new IllegalStateException("Expected a shared time with real restart fields and derivatives");
        int hdSize=hdIx.length;
        final boolean hdCheckZeros="""
        + ("true" if _include_zeros(limits) else "false")
        + """;
        boolean[] hdUsed=new boolean[hdSize];
        int[] hdSelection=new int[hdSize], hdCount=new int[hdFields.size()];
        java.util.Arrays.fill(hdSelection,-1);
        for (int j=0;j<hdSize;j++) {
            int k=hdIx[j];
            if(k<0 || k>=hdSize || hdUsed[k]) throw new IllegalStateException("Unexpected solution index");
            hdUsed[k]=true;
            int field=hdFields.indexOf(hdNames[hdFi[j]]);
            hdSelection[k]=field;
            if(field>=0)hdCount[field]++;
        }
        StringBuilder[] hdParts=new StringBuilder[hdFields.size()];
        for (int f=0;f<hdFields.size();f++) {
            if(hdCount[f]==0) throw new IllegalStateException("Missing restart field "+hdFields.get(f));
            hdParts[f]=new StringBuilder(" ").append(hdFields.get(f)).append(" ").append(hdCount[f]);
        }
        for (int quantity=0;quantity<2;quantity++){
            double[] before=quantity==0?hdSeedSol.getU(hdEnd):hdSeedSol.getUDot(hdEnd);
            double[] after=quantity==0?sol.getU(1):sol.getUDot(1);
            if(before.length!=hdSize || after.length!=hdSize)
                throw new IllegalStateException("Restart probe vector length mismatch");
            double[][] stats=new double[hdFields.size()][4];
            int[] changed=new int[hdFields.size()];
            int[] seedZeros=new int[hdFields.size()];
            double[] zeroPeak=new double[hdFields.size()];
            for (int k=0;k<hdSize;k++) {
                int f=hdSelection[k];
                if(f<0) continue;
                double delta=Math.abs(after[k]-before[k]);
                if(Double.isNaN(delta) || Double.isInfinite(delta)) throw new IllegalStateException("Invalid restart field");
                if(delta>0) changed[f]++;
                if(hdCheckZeros && before[k]==0.0){
                    seedZeros[f]++;
                    zeroPeak[f]=Math.max(zeroPeak[f],delta);
                }
                double[] row=stats[f];
                row[0]=Math.max(row[0],Math.abs(before[k]));
                row[1]=Math.max(row[1],Math.abs(after[k]));
                row[2]=Math.max(row[2],delta);
                row[3]=Math.hypot(row[3],delta);
            }
            for(int f=0;f<hdFields.size();f++){
                hdParts[f].append(" ").append(changed[f]);
                stats[f][3]/=Math.sqrt(hdCount[f]);
                for(double v:stats[f]) hdParts[f].append(" ").append(v);
                if(hdCheckZeros) hdParts[f].append(" ").append(seedZeros[f]).append(" ").append(zeroPeak[f]);
            }
        }
        StringBuilder report=new StringBuilder("""
        + json.dumps(fields_marker)
        + """).append(hdSize);
        for(StringBuilder part:hdParts) report.append(part);
        System.out.println(report);
    }
    """
    )


def _stats(tokens: list[str], count: int) -> dict:
    changed = int(tokens[0])
    seed, start, peak, rms = map(float, tokens[1:5])
    if not all(0 <= value < math.inf for value in (seed, start, peak, rms)):
        raise ValueError
    tolerance = max(math.ulp(peak), math.ulp(rms)) * (count + 4)
    if (
        not 0 <= changed <= count
        or (changed == 0) != (peak == 0)
        or (changed == 0) != (rms == 0)
        or peak > seed + start
        or abs(seed - start) > peak + tolerance
        or rms + tolerance < peak / math.sqrt(count)
        or rms > peak * math.sqrt(changed / count) + tolerance
    ):
        raise ValueError
    result = dict(zip(_KEYS, (changed, seed, start, peak, rms), strict=True))
    if len(tokens) == 7:
        zeros, zero_peak = int(tokens[5]), float(tokens[6])
        if (
            not 0 <= zeros <= count
            or (zeros == count) != (seed == 0)
            or not 0 <= zero_peak <= min(peak, start)
            or (zeros == 0 and zero_peak != 0)
            or (zeros == count and zero_peak != peak)
            or (zero_peak == 0 and changed > count - zeros)
            or (zero_peak > 0 and changed == 1 and zero_peak != peak)
        ):
            raise ValueError
        result.update(seed_zero_dofs=zeros, max_abs_jump_from_zero=zero_peak)
    return result


def readback(
    stage: dict,
    controls: str,
    dofs: int | None,
    *,
    profile: ComsolVersionProfile = PROFILE_64,
) -> dict:
    fields_marker = marker(profile)
    lines = [s[len(fields_marker) :] for s in controls.splitlines() if s.startswith(fields_marker)]
    if not lines and KEY not in stage:
        return {}
    try:
        (line,) = lines
        names = stage[KEY]
        validate(names)
        parts = line.split()
        size = int(parts[0])
        width = 7 if _include_zeros(stage.get(LIMITS)) else 5
        stride = 2 + 2 * width
        if len(parts) != 1 + len(names) * stride or (dofs is not None and size != dofs):
            raise ValueError
        data = {}
        for index, field in enumerate(names):
            pos = 1 + index * stride
            n = int(parts[pos + 1])
            if parts[pos] != field or not 0 < n <= size:
                raise ValueError
            split = pos + 2 + width
            data[field] = dict(
                dofs=n,
                value=_stats(parts[pos + 2 : split], n),
                derivative=_stats(parts[split : split + width], n),
            )
        if sum(r["dofs"] for r in data.values()) > size:
            raise ValueError
    except (ValueError, KeyError, TypeError, IndexError, ArithmeticError, AttributeError) as exc:
        raise ModelValidationError("Invalid or missing restart field readback") from exc
    return {RESULT: dict(vector_length=size, fields=data)}


def verify_saved(
    cp: dict,
    controls: str,
    dofs: int | None,
    *,
    profile: ComsolVersionProfile = PROFILE_64,
) -> None:
    measured = readback(cp, controls, dofs, profile=profile)
    if json.dumps(measured.get(RESULT), sort_keys=True) != json.dumps(
        cp.get(RESULT), sort_keys=True
    ):
        raise ModelValidationError("Restart field diagnostics differ from the accepted solver log")
    if failures(cp, measured):
        raise ModelValidationError("Recorded restart field limits exceeded")
