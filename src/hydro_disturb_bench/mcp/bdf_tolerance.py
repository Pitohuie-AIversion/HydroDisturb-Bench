"""Pinned BDF tolerances and Jacobian updates for segregated iterations."""

import math
import re
from typing import Literal, get_args

from ..comsol_java.errors import ModelValidationError

KEY = "bdf_relative_tolerance"
FACTOR = "bdf_segregated_tolerance_factor"
JACOBIAN = "bdf_segregated_jacobian_update"
JacobianUpdate = Literal["minimal", "once", "onfirst", "onevery"]
JACOBIAN_MARKER = "HYDRO_BDF_SUBJTECH="
KEYS = (KEY, FACTOR, JACOBIAN)


def valid_update(value: object) -> bool:
    return type(value) is str and value in get_args(JacobianUpdate)


def valid_factor(value: object) -> bool:
    return type(value) is float and 0 < value < math.inf


def valid(value: object) -> bool:
    return type(value) is float and 0 < value < 1


def verify_plan(job: dict) -> None:
    """Include pending stages and completed checkpoints even without scalar checks."""
    for key, validate, label in (
        (KEY, valid, "BDF relative tolerance"),
        (FACTOR, valid_factor, "BDF segregated tolerance factor"),
        (JACOBIAN, valid_update, "BDF segregated Jacobian update"),
    ):
        pinned = key in job
        if pinned and (not validate(job[key]) or not any("times" in s for s in job["plan"])):
            raise ModelValidationError(f"Invalid {label} in solve plan")
        for index, stage in enumerate(job["plan"]):
            required = pinned and "times" in stage
            records = [stage]
            if index < len(job["checkpoints"]):
                records.append(job["checkpoints"][index])
            for row in records:
                if (key in row) != required or (required and (not validate(row[key]) or row[key] != job[key])):
                    raise ModelValidationError(f"{label} differs from the solve plan")


def segregated(stage: dict, *, apply: bool = False, emit: bool = False, inspect: bool = False) -> str:
    """Resolve the active group anew on every check. Never mutate during inspection."""
    code = ""
    if FACTOR in stage:
        value = stage[FACTOR]
        if not valid_factor(value):
            raise ModelValidationError("Invalid BDF segregated tolerance factor")
        setting = f'hdGroup.set("ntolfact","{value}");' if apply else ""
        compare = "" if inspect and not stage.get("seed") else f" || hdNtol!={value}"
        marker = 'System.out.println("HYDRO_BDF_NTOL="+hdNtol);' if emit else ""
        body = f"""
        if (!hdGroup.hasProperty("ntolfact") || !"tol".equals(hdGroup.getString("segterm")))
            throw new IllegalStateException("Expected tolerance termination");
        {setting}
        double hdNtol=Double.parseDouble(hdGroup.getString("ntolfact"));
        if (!Double.isFinite(hdNtol) || hdNtol<=0{compare})
            throw new IllegalStateException("Unexpected ntolfact");
        {marker}
        """
        code += _group(stage, FACTOR, "tolerance factor", body, apply, inspect)
    if JACOBIAN in stage:
        update = stage[JACOBIAN]
        if not valid_update(update):
            raise ModelValidationError("Invalid BDF segregated Jacobian update")
        setting = f'hdSub.set("subjtech","{update}");' if apply else ""
        compare = "" if inspect and not stage.get("seed") else f' || !"{update}".equals(hdUpdate)'
        marker = f'System.out.println("{JACOBIAN_MARKER}"+hdUpdate);' if emit else ""
        body = f"""
        String hdUpdate=null;
        for (var hdSub:hdSteps) {{
            String hdDamping=hdSub.getString("subdtech");
            if (!"const".equals(hdDamping) && !"bcktrack".equals(hdDamping))
                throw new IllegalStateException("subjtech requires constant damping or backtracking");
            if (!hdSub.hasProperty("subjtech") ||
                    !java.util.Arrays.asList(hdSub.getAllowedPropertyValues("subjtech")).contains("{update}"))
                throw new IllegalStateException("Unsupported subjtech");
            {setting}
            hdUpdate=hdSub.getString("subjtech");
            if (hdUpdate==null || hdUpdate.isBlank(){compare})
                throw new IllegalStateException("Unexpected subjtech");
        }}
        {marker}
        """
        code += _group(stage, JACOBIAN, "Jacobian update", body, apply, inspect)
    return code


def _group(stage: dict, key: str, label: str, body: str, apply: bool, inspect: bool) -> str:
    """Collect the active steps before applying a control. Report failures by property."""
    failure = "setting rejected" if apply else "readback mismatch"
    reject = f'throw new IllegalStateException("BDF segregated {label} {failure}",ex);'
    if inspect:
        reason = "inconsistent" if stage.get("seed") else "unsupported"
        reject = f'faults.add("{reason}_{key}/"+t);'
    return f"""
    try {{
        com.comsol.model.SolverFeature hdGroup=null;
        var hdSteps=new java.util.ArrayList<com.comsol.model.SolverFeature>();
        for (String hdTag:node.feature().tags()) {{
            var hdChild=node.feature(hdTag);
            if (!hdChild.isActive()) continue;
            if ("FullyCoupled".equals(hdChild.getType()))
                throw new IllegalStateException("Active FullyCoupled solver");
            if (!"Segregated".equals(hdChild.getType())) continue;
            if (hdGroup!=null) throw new IllegalStateException("Multiple active Segregated solvers");
            hdGroup=hdChild;
            for (String hdPart:hdGroup.feature().tags()) {{
                var hdSub=hdGroup.feature(hdPart);
                if (hdSub.isActive() && "SegregatedStep".equals(hdSub.getType())) hdSteps.add(hdSub);
            }}
        }}
        if (hdGroup==null || hdSteps.isEmpty())
            throw new IllegalStateException("Expected one active Segregated solver with active steps");
        {body}
    }} catch (RuntimeException ex) {{
        {reject}
    }}
    """


def check(stage: dict) -> str:
    value = stage[KEY]
    if not valid(value):
        raise ModelValidationError("Invalid BDF relative tolerance")
    return f"""
    try {{
        if (!"user".equals(node.getString("control")) || Double.parseDouble(node.getString("rtol"))!={value})
            throw new IllegalStateException("Unexpected Time solver settings");
    }} catch (RuntimeException ex) {{
        throw new IllegalStateException("BDF relative tolerance readback mismatch",ex);
    }}
    """


def settings(stage: dict) -> str:
    if KEY not in stage:
        return ""
    return f"""
    try {{
        node.set("rtol","{stage[KEY]}");
    }} catch (RuntimeException ex) {{
        throw new IllegalStateException("BDF relative tolerance setting rejected",ex);
    }}
    """ + check(stage)


def readback(stage: dict) -> str:
    if KEY not in stage:
        return ""
    return check(stage) + 'System.out.println("HYDRO_BDF_RTOL="+node.getString("rtol"));\n'


def verify_marker(record: dict, controls: str) -> dict:
    """Require an unambiguous, numeric readback of the actual solver setting."""
    found = {}
    for key, validate, prefix, label in (
        (KEY, valid, "HYDRO_BDF_RTOL=", "BDF relative tolerance"),
        (FACTOR, valid_factor, "HYDRO_BDF_NTOL=", "BDF segregated tolerance factor"),
    ):
        values = [s.partition("=")[2] for s in controls.splitlines() if s.startswith(prefix)]
        if not values and key not in record:
            continue
        if (
            not validate(record.get(key)) or len(values) != 1
            or not re.fullmatch(r"(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)(?:[Ee][+-]?[0-9]+)?", values[0])
            or float(values[0]) != record[key]
        ):
            raise ModelValidationError(f"Missing or inconsistent {label} readback")
        found[key] = float(values[0])
    modes = [line.removeprefix(JACOBIAN_MARKER) for line in controls.splitlines() if line.startswith(JACOBIAN_MARKER)]
    if modes or JACOBIAN in record:
        if not valid_update(record.get(JACOBIAN)) or modes != [record[JACOBIAN]]:
            raise ModelValidationError("Missing or inconsistent BDF segregated Jacobian update readback")
        found[JACOBIAN] = modes[0]
    return found
