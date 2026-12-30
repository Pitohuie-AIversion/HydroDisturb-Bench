"""Carry one dynamic fluid time scale across a fixed first-order BDF seam."""

from __future__ import annotations

import hashlib
import math
import re
from copy import deepcopy

from . import restart_fields
from .compatibility import PROFILE_64, ComsolVersionProfile
from .errors import ApiUnsupportedError, ModelValidationError

KEY = "restart_history_field"
PIN = "restart_history_sha256"
FEATURE = "restart_history_feature"
MARKER = "HYDRO_RESTART_HISTORY="
_TAG = r"[A-Za-z][A-Za-z0-9_]{0,127}"
_FIELD = re.compile(rf"({_TAG})\.({_TAG})\.dt2Inv_u")


def marker(profile: ComsolVersionProfile = PROFILE_64) -> str:
    return f"{profile.log_prefix}_RESTART_HISTORY="


def _validate(name: str, stage: dict) -> None:
    if not isinstance(name, str) or len(name) > 128 or not _FIELD.fullmatch(name):
        raise ValueError(f"{KEY} expects a qualified dynamic field such as duct.spf.dt2Inv_u")
    if (
        stage.get("transient_mode") != "restart"
        or stage.get("seed") is not True
        or stage.get("skip_repeated_bdf_init") is not True
        or type(stage.get("bdf_fixed_order")) is not int
        or stage["bdf_fixed_order"] != 1
        or not stage.get("bdf_fixed_step_s")
    ):
        raise ValueError(f"{KEY} requires a real fixed BDF1 restart with skip_repeated_bdf_init")
    start = stage["times"][0]
    window = stage["bdf_fixed_step_s"] / 8
    if (
        not math.isfinite(window)
        or window < math.ulp(float(start))
        or window >= stage["times"][1] - start
    ):
        raise ValueError(f"{KEY} requires a resolvable first step")


def _pin(name: str) -> str:
    return hashlib.sha256(f"dynamic-subgrid-bdf1-v1:{name}".encode("ascii")).hexdigest()


def configure(
    plan: list[dict], name: str | None, probes: list[str] | None, limits: dict | None
) -> dict:
    """Bind a zero-jump check to the same field as the initialization override."""
    if name is None:
        return restart_fields.configure(plan, probes, limits)
    seeded = [s for s in plan if s.get("seed")]
    if not seeded:
        raise ValueError(f"{KEY} requires a checkpoint restart")
    for stage in seeded:
        _validate(name, stage)
    if limits is not None:
        if not isinstance(limits, dict) or not limits:
            raise ValueError("restart_field_limits must be a nonempty object")
        restart_fields.validate(list(limits))
        restart_fields.validate_limits(limits, list(limits))
    bounds = deepcopy(limits or {})
    value = bounds.setdefault(name, {}).setdefault("value", {})
    if value.setdefault("max_abs_jump", 0.0) != 0:
        raise ValueError(f"{KEY} requires an exact zero max_abs_jump on the history field")
    options = restart_fields.configure(plan, probes, bounds)
    for stage in plan:
        stage[PIN] = _pin(name)
        if stage.get("seed"):
            stage[KEY] = name
    return {**options, KEY: name}


def verify_plan(job: dict) -> None:
    enabled = KEY in job
    try:
        if enabled and not any(s.get("seed") for s in job["plan"]):
            raise ValueError
        for i, stage in enumerate(job["plan"]):
            seeded = enabled and stage.get("seed") is True
            if seeded:
                name = job[KEY]
                _validate(name, stage)
                if (
                    name not in stage[restart_fields.KEY]
                    or stage[restart_fields.LIMITS][name]["value"]["max_abs_jump"] != 0
                ):
                    raise ValueError
            cp = job["checkpoints"][i] if i < len(job["checkpoints"]) else None
            for obj in (stage, cp):
                if obj is None:
                    continue
                if (PIN in obj) != enabled or (enabled and obj[PIN] != _pin(job[KEY])):
                    raise ValueError
                if (KEY in obj) != seeded or (seeded and obj[KEY] != job[KEY]):
                    raise ValueError
                if (FEATURE in obj) != (obj is cp and seeded):
                    raise ValueError
                if FEATURE in obj and not re.fullmatch(_TAG, obj[FEATURE]):
                    raise ValueError
    except (AttributeError, LookupError, ArithmeticError, TypeError, ValueError) as exc:
        raise ModelValidationError(
            "Dynamic restart history differs from the submitted plan"
        ) from exc


def readback(
    stage: dict,
    controls: str,
    *,
    profile: ComsolVersionProfile = PROFILE_64,
) -> dict:
    history_marker = marker(profile)
    markers = [line[len(history_marker) :] for line in controls.splitlines() if line.startswith(history_marker)]
    if KEY not in stage and not markers:
        return {}
    if KEY in stage and len(markers) == 1:
        match = re.fullmatch(rf"{re.escape(stage[KEY])} ({_TAG}) restored", markers[0])
        if match:
            return {KEY: stage[KEY], FEATURE: match[1]}
    raise ModelValidationError("Missing, inconsistent or duplicate dynamic restart history marker")


def snippet(stage: dict, *, profile: ComsolVersionProfile = PROFILE_64) -> str:
    """Override only the duplicate frame, then restore the original unlocked definition."""
    if profile.version != "6.4":
        raise ApiUnsupportedError(
            f"restart_history Java codegen requires COMSOL 6.4 (got {profile.version})"
        )
    name = stage[KEY]
    _validate(name, stage)
    component, physics, _ = name.split(".")
    return (
        _RUN.replace("@COMP@", component)
        .replace("@PHYS@", physics)
        .replace("@START@", repr(float(stage["times"][0])))
        .replace("@WINDOW@", repr(float(stage["bdf_fixed_step_s"] / 8)))
        .replace("HYDRO_RESTART_HISTORY=", marker(profile))
    )


_RUN = """
    {
    if (!"off".equals(node.getString("consistent")) ||
        !"1".equals(node.getString("bdforder")) || !"manual".equals(node.getString("tstepsbdf")))
        throw new IllegalStateException("Expected a fixed BDF1 restart without repeated initialization");
    var rhActive=new java.util.ArrayList<String>();
    for (String k:sol.feature().tags()) if(sol.feature(k).isActive()) rhActive.add(k);
    if (rhActive.size()!=3 || !"StudyStep".equals(sol.feature(rhActive.get(0)).getType()) ||
        !variables.equals(rhActive.get(1)) || !step.equals(rhActive.get(2)))
        throw new IllegalArgumentException("History transfer requires StudyStep, Variables and Time");
    sol.run(rhActive.get(0));
    var rhFlow=model.component("@COMP@").physics("@PHYS@");
    if (!"1".equals(rhFlow.prop("ConsistentStabilization").getString("useDynamicSubgridTimescale")))
        throw new IllegalArgumentException("Dynamic subgrid time scale is disabled");
    String rhHistoryName="@COMP@.@PHYS@.dt2Inv_u";
    String rhUpdate="@PHYS@.dt2InvExpr_u";
    java.util.function.Function<com.comsol.model.physics.FeatureInfo,String> rhExpression=info -> {
        String found=null;
        for (String[] row:info.getInfoTable("Expression","all","recursive")) {
            int idx=java.util.Arrays.asList(row).indexOf(rhUpdate);
            if (idx<0) continue;
            if (found!=null || idx+1>=row.length || row[idx+1]==null)
                throw new IllegalArgumentException("Ambiguous dynamic subgrid expression");
            found=row[idx+1];
        }
        return found;
    };
    String rhOwner=null, rhOriginal=null;
    for (String k:rhFlow.feature().tags()) {
        var f=rhFlow.feature(k);
        if (!f.isActive() || !java.util.Arrays.asList(f.featureInfo().tags()).contains("info")) continue;
        String expression=rhExpression.apply(f.featureInfo("info"));
        if (expression==null) continue;
        if (rhOwner!=null || !k.matches("[A-Za-z][A-Za-z0-9_]{0,127}"))
            throw new IllegalArgumentException("Expected one fluid history expression");
        rhOwner=k;
        rhOriginal=expression;
    }
    if (rhOwner==null || !rhOriginal.contains("@PHYS@.dt2Inv_u") || !rhOriginal.contains("timestep"))
        throw new IllegalArgumentException("Missing dynamic subgrid expression");
    var rhInfo=rhFlow.feature(rhOwner).featureInfo("info");
    if (rhInfo.isLocked(rhUpdate))
        throw new IllegalArgumentException("Refusing to replace a user-defined history update");
    String rhOverride="if(abs(t-(@START@[s]))<@WINDOW@[s],withsol('"+seed+"',"+
        rhHistoryName+",setind(t,-1)),"+rhOriginal+")";
    try {
        rhInfo.set(rhUpdate,new String[]{rhOverride});
        if (!rhInfo.isLocked(rhUpdate) || !rhOverride.equals(rhExpression.apply(rhInfo)))
            throw new IllegalStateException("History update was not installed");
        sol.runAll();
        if (!rhInfo.isLocked(rhUpdate) || !rhOverride.equals(rhExpression.apply(rhInfo)))
            throw new IllegalStateException("History update changed during solve");
    } finally {
        rhInfo.removeLock(rhUpdate);
    }
    if (rhInfo.isLocked(rhUpdate) || !rhOriginal.equals(rhExpression.apply(rhInfo)) || sol.isEmpty())
        throw new IllegalStateException("Failed to restore the original history expression");
    System.out.println("HYDRO_RESTART_HISTORY="+rhHistoryName+" "+rhOwner+" restored");
    }
    """
