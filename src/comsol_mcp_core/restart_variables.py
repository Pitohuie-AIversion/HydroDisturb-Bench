"""Trial-local initialization of the Variables timestep, independent of BDF steps."""

from __future__ import annotations

import math
import re

from . import fixed_bdf
from .compatibility import PROFILE_64, ComsolVersionProfile
from .errors import ApiUnsupportedError, ModelValidationError

KEY = "restart_variables_timestep_s"
INTERVAL_FACTOR = "restart_variables_interval_factor"
INTERVAL_FACTORS = "restart_variables_interval_factors"
MARKER = "HYDRO_RESTART_VARIABLES_DT="
MODEL_CHECK = """
    try {
        if (!node.hasProperty("initparametersmethod") || !node.hasProperty("clist") ||
                !node.hasProperty("cname") ||
                !Arrays.asList(node.getAllowedPropertyValues("initparametersmethod")).contains("manual"))
            faults.add("unsupported_restart_variables/"+t);
    } catch (RuntimeException ex) {
        faults.add("unknown_restart_variables/"+t);
    }
"""


def marker(profile: ComsolVersionProfile = PROFILE_64) -> str:
    return f"{profile.log_prefix}_RESTART_VARIABLES_DT="


def _require_64(profile: ComsolVersionProfile) -> None:
    if profile.version != "6.4":
        raise ApiUnsupportedError(
            f"restart_variables Java codegen requires COMSOL 6.4 (got {profile.version})"
        )


def validate(value: object) -> float:
    if type(value) not in (float, int) or not 0 < value < math.inf:
        raise ValueError(f"{KEY} must be finite and positive")
    try:
        return float(value)
    except OverflowError as exc:
        raise ValueError(f"{KEY} is too large") from exc


# Capture before seed selection changes Variables.control. Keep manually authored
# expressions and their ordering, updating only the two stage time constants.
CAPTURE = """
    String hdInitMode=vars.hasProperty("initparametersmethod") ? vars.getString("initparametersmethod") : null;
    boolean hdManual="manual".equals(hdInitMode);
    var hdConstants=new java.util.LinkedHashMap<String,String>();
    if (hdManual) {
        String[] names=vars.getStringArray("cname"), values=vars.getStringArray("clist");
        if (names.length!=values.length)
            throw new IllegalArgumentException("Unpaired manual Variables constants");
        for (int k=0;k<names.length;k++) {
            if (names[k]==null || names[k].isBlank() || values[k]==null || hdConstants.containsKey(names[k]))
                throw new IllegalArgumentException("Invalid or duplicate manual Variables constant");
            hdConstants.put(names[k],values[k]);
        }
    }
    hdConstants.putIfAbsent("t","");
    hdConstants.putIfAbsent("timestep","");
    String[] hdConstantNames=hdConstants.keySet().toArray(new String[0]);
    int hdTimeIndex=java.util.Arrays.asList(hdConstantNames).indexOf("t");
    int hdDtIndex=java.util.Arrays.asList(hdConstantNames).indexOf("timestep");
    Runnable hdVerifyConstants=()->{
        if (!hdManual) return;
        String[] values=vars.getStringArray("clist");
        if (!hdInitMode.equals(vars.getString("initparametersmethod")) ||
                !java.util.Arrays.equals(hdConstantNames,vars.getStringArray("cname")) ||
                values.length!=hdConstantNames.length)
            throw new IllegalStateException("Manual Variables initialization schema changed");
        for (int k=0;k<values.length;k++)
            if (k!=hdTimeIndex && k!=hdDtIndex && !hdConstants.get(hdConstantNames[k]).equals(values[k]))
                throw new IllegalStateException("Manual Variables initialization constant changed");
    };
"""


def capture_code(*, profile: ComsolVersionProfile = PROFILE_64) -> str:
    _require_64(profile)
    return CAPTURE


def model_check_code(*, profile: ComsolVersionProfile = PROFILE_64) -> str:
    _require_64(profile)
    return MODEL_CHECK


def baseline(start: float, initial: float, *, profile: ComsolVersionProfile = PROFILE_64) -> str:
    _require_64(profile)
    return f"""
    vars.set("control","user");
    if (hdManual) {{
        vars.set("initparametersmethod",hdInitMode);
        String[] hdStageValues=hdConstants.values().toArray(new String[0]);
        hdStageValues[hdTimeIndex]="{start}";
        hdStageValues[hdDtIndex]="{initial}";
        vars.set("cname",hdConstantNames);
        vars.set("clist",hdStageValues);
        hdVerifyConstants.run();
    }} else {{
        vars.set("cname",new String[]{{"t","timestep"}});
        vars.set("clist",new String[]{{"{start}","{initial}"}});
    }}
    """


def resolve(option: dict, times: list[float], *, index: int, count: int) -> dict:
    """Resolve a single multiplier or one per pending restart into physical seconds."""
    if not {INTERVAL_FACTOR, INTERVAL_FACTORS}.intersection(option):
        return option
    if KEY in option or (INTERVAL_FACTOR in option and INTERVAL_FACTORS in option):
        raise ValueError(f"Choose only one of {KEY}, {INTERVAL_FACTOR}, {INTERVAL_FACTORS}")
    resolved = option.copy()
    if INTERVAL_FACTORS in resolved:
        factors = resolved.pop(INTERVAL_FACTORS)
        if not isinstance(factors, list) or len(factors) != count:
            raise ValueError(f"{INTERVAL_FACTORS} requires one factor per pending restart ({count})")
        factor = factors[index]
    else:
        factor = resolved.pop(INTERVAL_FACTOR)
    try:
        scale = validate(factor)
        resolved[KEY] = validate(scale * (times[1] - times[0]))
    except (ValueError, OverflowError) as exc:
        raise ValueError(
            f"{INTERVAL_FACTOR} and the resulting time in seconds must be finite and positive"
        ) from exc
    return resolved


def setup(stage: dict, *, profile: ComsolVersionProfile = PROFILE_64) -> str:
    _require_64(profile)
    if KEY not in stage:
        return ""
    if (
        not stage.get("seed")
        or stage.get("transient_mode") != "restart"
        or not stage.get("restart_choices")
        or ("max_step_s" in stage) == ("bdf_fixed_step_s" in stage)
    ):
        raise ModelValidationError(
            "Variables timestep override requires a bounded or fixed restart trial"
        )
    return f"""
    String hdPriorInitMode=vars.getString("initparametersmethod");
    String[] hdBaseConstants=vars.getStringArray("clist");
    vars.set("initparametersmethod","manual");
    if (hdManual) {{
        String[] hdTrialValues=hdBaseConstants.clone();
        hdTrialValues[hdDtIndex]="{validate(stage[KEY])}";
        vars.set("clist",hdTrialValues);
        hdVerifyConstants.run();
    }} else {{
        vars.set("clist",new String[]{{"{stage["times"][0]}","{validate(stage[KEY])}"}});
    }}
    """


def readback(
    stage: dict,
    initial: float,
    *,
    after: bool,
    profile: ComsolVersionProfile = PROFILE_64,
) -> str:
    _require_64(profile)
    if KEY not in stage:
        return ""
    constraint = "expr" if "bdf_restart_refinement" in stage else "const"
    check = f"""
    {{
        String[] names=vars.getStringArray("cname"), values=vars.getStringArray("clist");
        if (!"manual".equals(vars.getString("initparametersmethod")) ||
                !java.util.Arrays.equals(names,hdConstantNames) || values.length!=hdConstantNames.length)
            throw new IllegalStateException("Restart Variables initialization readback mismatch");
        for (int k=0;k<2;k++) {{
            int index=k==0 ? hdTimeIndex : hdDtIndex;
            String value=values[index].trim();
            if (value.endsWith("[s]")) value=value.substring(0,value.length()-3).trim();
            double expected=k==0 ? {float(stage["times"][0])} : {validate(stage[KEY])};
            if (Double.parseDouble(value)!=expected)
                throw new IllegalStateException("Restart Variables initialization readback mismatch");
            values[index]=value;
        }}
    """
    if "bdf_fixed_step_s" in stage:
        check += fixed_bdf.settings(stage, check_only=True)
    else:
        check += f"""
        if (!"on".equals(node.getString("initialstepbdfactive")) ||
                Double.parseDouble(node.getString("initialstepbdf"))!={initial} ||
                Double.parseDouble(node.getString("maxstepbdf"))!={stage["max_step_s"]} ||
                !"{constraint}".equals(node.getString("maxstepconstraintbdf")))
            throw new IllegalStateException("Restart Variables override changed the BDF step controls");
    """
    if after:
        dt_marker = marker(profile)
        check += f"""
        vars.set("clist",hdBaseConstants);
        if (!java.util.Arrays.equals(hdBaseConstants,vars.getStringArray("clist")))
            throw new IllegalStateException("Restart Variables initialization restore failed");
        vars.set("initparametersmethod",hdPriorInitMode);
        if (!hdPriorInitMode.equals(vars.getString("initparametersmethod")) ||
                !java.util.Arrays.equals(hdConstantNames,vars.getStringArray("cname")) ||
                (hdManual && !java.util.Arrays.equals(hdBaseConstants,vars.getStringArray("clist"))))
            throw new IllegalStateException("Restart Variables initialization restore failed");
        System.out.println("{dt_marker}"+values[hdDtIndex]);
        """
    return check + "\n    }\n"


def verify_marker(
    record: dict,
    controls: str,
    *,
    profile: ComsolVersionProfile = PROFILE_64,
) -> dict:
    dt_marker = marker(profile)
    values = [line[len(dt_marker) :] for line in controls.splitlines() if line.startswith(dt_marker)]
    if not values and KEY not in record:
        return {}
    if (
        type(record.get(KEY)) is not float
        or not 0 < record[KEY] < math.inf
        or len(values) != 1
        or not re.fullmatch(r"(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)(?:[Ee][+-]?[0-9]+)?", values[0])
        or float(values[0]) != record[KEY]
    ):
        raise ModelValidationError("Missing or inconsistent restart Variables timestep readback")
    return {KEY: float(values[0])}
