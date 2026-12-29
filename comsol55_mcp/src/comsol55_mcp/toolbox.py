"""High-level, CoW-safe COMSOL 5.5 modeling toolbox wrapping java_bridge."""

from __future__ import annotations

import base64
import contextlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import uuid
from collections.abc import Callable
from pathlib import Path
from typing import Any

from . import java_bridge as _bridge
from .catalog import (
    _try_parse_xml,
    check_interface_preconditions,
    get_api_manifest,
    get_interface_spec,
    raise_for_preconditions,
)
from .errors import (
    ApiUnsupportedError,
    ComsolConnectionError,
    ComsolError,
    InvalidParameterError,
    ModelNotFoundError,
    ModelValidationError,
    SolverFailedError,
    map_error,
)
from .file_transactions import (
    publish_staging_file,
    quarantine_staging_file,
    task_staging_session,
)
from .schemas import (
    BatchSpec,
    CommonFeatureSpec,
    ComsolCatalog,
    CoordSystemSpec,
    CouplingOperatorSpec,
    ExternalInterfaceSpec,
    ExtraDimSpec,
    FunctionSpec,
    GeometryOpSpec,
    InterfacePreconditionReport,
    LowLevelFemSpec,
    MassPropertySpec,
    MaterialSpec,
    MeshSpec,
    ModelMetaSpec,
    MultiphysicsSpec,
    NodeOpSpec,
    NumericalEvalSpec,
    PairSpec,
    ParamGroupSpec,
    PhysicsInterfaceSpec,
    PostprocessSpec,
    ProbeSpec,
    ReducedModelSpec,
    SelectionOpSpec,
    SolverEventSpec,
    SolverSequenceSpec,
    StudySpec,
    ThermodynamicsSpec,
    VariableSpec,
    ViewSpec,
    WorkflowPlan,
    WorkflowResult,
)

_SYSTEM_EXIT_RE = re.compile(r"\bSystem\s*\.\s*exit\s*\(")
_RUN_METHOD_RE = re.compile(r"\bpublic\s+static\s+void\s+run\s*\(\s*Model\b")
_JAVA_NON_CODE = re.compile(
    r'''"(?:\\.|[^"\\])*"|'(?:\\.|[^'\\])*'|//[^\r\n]*|/\*[\s\S]*?\*/'''
)
_JAVA_SOLVE_METHOD = r"(?:run(?:[A-Z]\w*)?|continueRun|continueWithoutModelUpdate)"
_JAVA_SOLVE_CALL = re.compile(
    rf"(?:\.\s*{_JAVA_SOLVE_METHOD}\s*\(|::\s*{_JAVA_SOLVE_METHOD}\b)"
)

_UNSUPPORTED_55_PAIR_PROPS: frozenset[str] = frozenset(
    {
        "extTol",
        "compatibleMeshesTol",
        "contactSearchDist",
        "contactSearchTol",
        "contactSelectionType",
        "elementwise",
        "manualFrame",
        "excludeSource",
        "excludeDestination",
    }
)
_UNSUPPORTED_55_CATEGORIES: frozenset[str] = frozenset(
    {
        "thermodynamics",
        "externalInterface",
        "envmap",
        "colorTable",
        "configuration",
    }
)


def _java_may_run_solver(snippet: str) -> bool:
    """Recognize direct Java run/continue calls and method references for admission and locking."""
    return bool(_JAVA_SOLVE_CALL.search(_JAVA_NON_CODE.sub(" ", snippet)))


_RAW_WIRE_LIST_KEYS: tuple[str, ...] = (
    "model",
    "functions",
    "geometry",
    "extra_dims",
    "selections",
    "coord_systems",
    "variables",
    "couplings",
    "pairs",
    "common",
    "probes",
    "mass_properties",
    "views",
    "thermodynamics",
    "materials",
    "physics",
    "multiphysics",
    "mesh",
    "study",
    "solver_sequences",
    "batch",
    "solver_events",
    "reduced_models",
    "external_interfaces",
    "low_level_fem",
    "node_ops",
)


_VALID_RAW_WIRE_TOP_KEYS: frozenset[str] = frozenset(
    {*_RAW_WIRE_LIST_KEYS, "parameters", "postprocess", "comp_tag", "geom_tag"}
)
_PARAM_GROUP_SPEC_KEYS: frozenset[str] = frozenset(ParamGroupSpec.model_fields.keys())


def _resolve_lock_dir(output_model: Path | str | None, lock_dir: Path | str | None) -> Path:
    if lock_dir is not None:
        return Path(lock_dir)
    if output_model is not None:
        return Path(output_model).resolve().parent / ".locks"
    base = Path(os.environ.get("COMSOL55_MCP_LOCK_DIR", "").strip() or tempfile.gettempdir())
    return base / "comsol55_mcp_locks"


def _dump_comp_scoped(spec: Any) -> dict[str, Any]:
    """Serialize a component/model-scoped spec, preserving explicit comp_tag=None."""
    if hasattr(spec, "model_dump"):
        data = spec.model_dump(exclude_none=True)
        if getattr(spec, "comp_tag", "__absent__") is None:
            data["comp_tag"] = None
        return data
    data = dict(spec)
    if "comp_tag" in data and (data["comp_tag"] is None or data["comp_tag"] == ""):
        data["comp_tag"] = None
    return data


def _is_raw_wire_workflow(plan: dict[str, Any]) -> bool:
    """Detect whether a dict already uses UniversalWorkflowBridge55's flat action format."""
    if not isinstance(plan, dict) or not plan:
        return False

    if not set(plan.keys()).issubset(_VALID_RAW_WIRE_TOP_KEYS):
        return False

    mats = plan.get("materials")
    if isinstance(mats, list) and any(
        isinstance(m, dict)
        and (
            m.get("action") == "create_and_set"
            or "property_groups" in m
            or "action" not in m
        )
        for m in mats
    ):
        return False

    if isinstance(plan.get("mesh"), dict) or (
        isinstance(plan.get("mesh"), list)
        and any(
            isinstance(m, dict)
            and ("create_sequence" in m or "features" in m or "action" not in m)
            for m in plan["mesh"]
        )
    ):
        return False

    if isinstance(plan.get("study"), dict) or (
        isinstance(plan.get("study"), list)
        and any(
            isinstance(s, dict)
            and ("steps" in s or "solver_properties" in s or "action" not in s)
            for s in plan["study"]
        )
    ):
        return False

    if isinstance(plan.get("postprocess"), dict):
        return False

    pval = plan.get("physics")
    if isinstance(pval, list) and any(
        isinstance(item, dict)
        and (
            "features" in item
            or "props" in item
            or "fields" in item
            or "action" not in item
        )
        for item in pval
    ):
        return False

    mpval = plan.get("multiphysics")
    if isinstance(mpval, list) and any(
        isinstance(item, dict) and ("features" in item or "action" not in item)
        for item in mpval
    ):
        return False

    for key in _RAW_WIRE_LIST_KEYS:
        if key in ("materials", "mesh", "study", "physics", "multiphysics"):
            continue
        val = plan.get(key)
        if isinstance(val, list) and any(
            isinstance(item, dict) and "action" not in item for item in val
        ):
            return False

    params = plan.get("parameters")
    if isinstance(params, list):
        if any(
            not isinstance(item, dict)
            or "action" not in item
            or not set(item.keys()).issubset(_PARAM_GROUP_SPEC_KEYS)
            for item in params
        ):
            return False

    pp = plan.get("postprocess")
    if isinstance(pp, list):
        return True
    if isinstance(params, list) and len(params) > 0:
        return True
    if isinstance(params, dict) and isinstance(params.get("actions"), list):
        return True

    for key in _RAW_WIRE_LIST_KEYS:
        val = plan.get(key)
        if isinstance(val, list) and any(isinstance(item, dict) and "action" in item for item in val):
            return True
    return False


def _validate_55_workflow_payload(payload: dict[str, Any]) -> None:
    """Enforce deterministic API_UNSUPPORTED errors for 6.4-only APIs on COMSOL 5.5."""
    if payload.get("thermodynamics"):
        raise ApiUnsupportedError(
            "Model.thermodynamics() / ThermodynamicsFeature is not available in COMSOL 5.5 "
            "(use materials or capeopen)."
        )
    if payload.get("external_interfaces"):
        raise ApiUnsupportedError(
            "Model.externalInterface() / ExternalInterfaceFeature is not available in COMSOL 5.5."
        )

    for op in payload.get("model") or []:
        if not isinstance(op, dict):
            continue
        action = op.get("action")
        if action == "envmap":
            raise ApiUnsupportedError("Model.envmap() is not available in COMSOL 5.5.")
        if action == "set_metadata":
            unsupported_meta = [
                k for k in ("title", "description", "exclude_computed_data") if op.get(k) is not None
            ]
            if unsupported_meta:
                raise ApiUnsupportedError(
                    f"Model metadata field(s) {unsupported_meta} are not available in COMSOL 5.5 "
                    "(use label/author/version/comments instead)."
                )

    for op in payload.get("geometry") or []:
        if not isinstance(op, dict):
            continue
        if op.get("action") == "export":
            props = op.get("properties") if isinstance(op.get("properties"), dict) else {}
            if "type" in props or (op.get("type") is not None and str(op.get("type")).strip()):
                raise ApiUnsupportedError(
                    "GeomExport.setType() is not available in COMSOL 5.5; "
                    "infer export format from output_path extension."
                )

    for op in payload.get("pairs") or []:
        if not isinstance(op, dict):
            continue
        props = op.get("properties") if isinstance(op.get("properties"), dict) else {}
        bad = sorted(k for k in props if k in _UNSUPPORTED_55_PAIR_PROPS)
        if bad:
            raise ApiUnsupportedError(
                f"Pair properties {bad} are not available in COMSOL 5.5."
            )

    for op in payload.get("low_level_fem") or []:
        if not isinstance(op, dict):
            continue
        if op.get("kind") == "ode":
            props = op.get("properties") if isinstance(op.get("properties"), dict) else {}
            if "field" in props:
                raise ApiUnsupportedError("Ode.field() is not available in COMSOL 5.5.")

    for op in payload.get("multiphysics") or []:
        if not isinstance(op, dict):
            continue
        if op.get("action") in ("feature", "modify_feature", "remove_feature") or op.get("features"):
            raise ApiUnsupportedError(
                "Nested multiphysics coupling subfeatures are not available in COMSOL 5.5."
            )

    for op in payload.get("mesh") or []:
        if not isinstance(op, dict):
            continue
        if op.get("action") == "lock_mesh":
            raise ApiUnsupportedError("MeshSequence.lockMesh() is not available in COMSOL 5.5.")

    pp = payload.get("postprocess")
    if isinstance(pp, list):
        for op in pp:
            if not isinstance(op, dict):
                continue
            action = op.get("action")
            if action == "color_table":
                raise ApiUnsupportedError(
                    "Results.colorTable() / ColorTableFeature is not available in COMSOL 5.5."
                )
            if action == "configuration":
                raise ApiUnsupportedError(
                    "Results.configuration() / ConfigurationFeature is not available in COMSOL 5.5."
                )
            if action == "report" and op.get("sub_action") in (
                "export_template",
                "import_template",
            ):
                raise ApiUnsupportedError(
                    "ReportFeature template import/export is not available in COMSOL 5.5."
                )

    for op in payload.get("node_ops") or []:
        if not isinstance(op, dict):
            continue
        cat = str(op.get("category", "")).strip()
        if cat in _UNSUPPORTED_55_CATEGORIES:
            raise ApiUnsupportedError(f"Category '{cat}' is not available in COMSOL 5.5.")
        fpath = op.get("feature_path")
        if cat == "multiphysics" and isinstance(fpath, list) and fpath:
            raise ApiUnsupportedError(
                "Nested multiphysics coupling subfeatures are not available in COMSOL 5.5."
            )
        if cat == "view" and isinstance(fpath, list) and fpath and str(fpath[0]) == "clip":
            raise ApiUnsupportedError("View.clip() is not available in COMSOL 5.5.")
        if cat == "pair":
            props = op.get("properties") if isinstance(op.get("properties"), dict) else {}
            bad = sorted(k for k in props if k in _UNSUPPORTED_55_PAIR_PROPS)
            if bad:
                raise ApiUnsupportedError(
                    f"Pair properties {bad} are not available in COMSOL 5.5."
                )


def _validate_55_inspect_target(target_dict: dict[str, Any]) -> None:
    cat = str(target_dict.get("category", "")).strip()
    if cat in _UNSUPPORTED_55_CATEGORIES:
        raise ApiUnsupportedError(f"Category '{cat}' is not available in COMSOL 5.5.")
    ftag = str(target_dict.get("feature_tag") or "").strip()
    raw_fpath = target_dict.get("feature_path")
    if isinstance(raw_fpath, list):
        fpath = [str(p).strip() for p in raw_fpath if str(p).strip()]
    elif isinstance(raw_fpath, str):
        fpath = [p.strip() for p in raw_fpath.split("/") if p.strip()]
    else:
        fpath = []
    if cat == "view" and (ftag == "clip" or (fpath and fpath[0] == "clip")):
        raise ApiUnsupportedError("View.clip() is not available in COMSOL 5.5.")
    if cat == "multiphysics" and (ftag or fpath):
        raise ApiUnsupportedError(
            "Nested multiphysics coupling subfeatures are not available in COMSOL 5.5."
        )
    node_path = str(target_dict.get("node_path", "")).strip().strip("/")
    if not node_path:
        return
    parts = [p for p in node_path.split("/") if p]
    if not parts:
        return
    if parts[0] in _UNSUPPORTED_55_CATEGORIES:
        raise ApiUnsupportedError(f"Category '{parts[0]}' is not available in COMSOL 5.5.")
    if len(parts) >= 2 and parts[0].startswith("comp") and parts[1] in _UNSUPPORTED_55_CATEGORIES:
        raise ApiUnsupportedError(f"Category '{parts[1]}' is not available in COMSOL 5.5.")
    if parts[0] in ("result", "results") and len(parts) >= 2 and parts[1] in (
        "colorTable",
        "configuration",
    ):
        raise ApiUnsupportedError(f"Category '{parts[1]}' is not available in COMSOL 5.5.")
    for idx, tok in enumerate(parts):
        if tok == "view" and idx + 2 < len(parts) and parts[idx + 2] == "clip":
            raise ApiUnsupportedError("View.clip() is not available in COMSOL 5.5.")
        if tok == "multiphysics" and idx + 2 < len(parts):
            raise ApiUnsupportedError(
                "Nested multiphysics coupling subfeatures are not available in COMSOL 5.5."
            )


def _compile_workflow_payload(plan: WorkflowPlan | dict[str, Any]) -> dict[str, Any]:
    """Convert a WorkflowPlan or raw dict into UniversalWorkflowBridge55's JSON payload."""
    if isinstance(plan, dict) and _is_raw_wire_workflow(plan):
        payload = json.loads(json.dumps(plan))
        if isinstance(payload.get("parameters"), list):
            validated_params = [
                ParamGroupSpec.model_validate(item).model_dump(exclude_none=True)
                for item in payload["parameters"]
            ]
            payload["parameters"] = {"actions": validated_params}
        pp = payload.get("postprocess")
        if isinstance(pp, list):
            for item in pp:
                if (
                    isinstance(item, dict)
                    and item.get("action") == "export_data"
                    and str(item.get("type", "")).strip().lower() == "image"
                ):
                    raise ApiUnsupportedError(
                        "Image export is unsupported inside run_workflow; use export_image() instead"
                    )
        _validate_55_workflow_payload(payload)
        return payload

    wf = plan if isinstance(plan, WorkflowPlan) else WorkflowPlan.model_validate(plan)
    payload: dict[str, Any] = {
        "comp_tag": wf.comp_tag,
        "geom_tag": wf.geom_tag,
    }

    if wf.model:
        payload["model"] = [m.model_dump(exclude_none=True) for m in wf.model]

    if wf.parameters:
        if isinstance(wf.parameters, list):
            payload["parameters"] = {
                "actions": [p.model_dump(exclude_none=True) for p in wf.parameters]
            }
        elif "actions" in wf.parameters and isinstance(wf.parameters["actions"], list):
            payload["parameters"] = wf.parameters
        elif "set" in wf.parameters and isinstance(wf.parameters["set"], dict):
            payload["parameters"] = wf.parameters
        else:
            payload["parameters"] = {"set": wf.parameters}

    if wf.functions:
        payload["functions"] = [_dump_comp_scoped(f) for f in wf.functions]

    if wf.geometry:
        payload["geometry"] = [op.model_dump(exclude_none=True) for op in wf.geometry]

    if wf.extra_dims:
        payload["extra_dims"] = [_dump_comp_scoped(x) for x in wf.extra_dims]

    if wf.selections:
        payload["selections"] = [_dump_comp_scoped(s) for s in wf.selections]

    if wf.coord_systems:
        payload["coord_systems"] = [_dump_comp_scoped(cs) for cs in wf.coord_systems]

    if wf.variables:
        payload["variables"] = [_dump_comp_scoped(v) for v in wf.variables]

    if wf.couplings:
        payload["couplings"] = [_dump_comp_scoped(c) for c in wf.couplings]

    if wf.pairs:
        payload["pairs"] = [p.model_dump(exclude_none=True) for p in wf.pairs]

    if wf.common:
        payload["common"] = [_dump_comp_scoped(c) for c in wf.common]

    if wf.probes:
        payload["probes"] = [_dump_comp_scoped(p) for p in wf.probes]

    if wf.mass_properties:
        payload["mass_properties"] = [_dump_comp_scoped(mp) for mp in wf.mass_properties]

    if wf.views:
        payload["views"] = [_dump_comp_scoped(v) for v in wf.views]

    if wf.thermodynamics:
        payload["thermodynamics"] = [t.model_dump(exclude_none=True) for t in wf.thermodynamics]

    if wf.materials:
        mat_actions: list[dict[str, Any]] = []
        for mat in wf.materials:
            if mat.action in ("create", "create_and_set", "modify"):
                create_act: dict[str, Any] = {
                    "action": "modify" if mat.action == "modify" else "create",
                    "comp_tag": mat.comp_tag,
                    "tag": mat.tag,
                    "material_type": mat.material_type,
                    "selection": mat.selection.model_dump(exclude_none=True),
                }
                if mat.label:
                    create_act["label"] = mat.label
                if mat.active is not None:
                    create_act["active"] = mat.active
                if mat.action == "modify" and mat.properties:
                    create_act["property_group"] = mat.property_group
                    create_act["properties"] = mat.properties
                mat_actions.append(create_act)
            if mat.action in ("set_properties", "create_and_set"):
                if mat.properties:
                    mat_actions.append(
                        {
                            "action": "set_properties",
                            "comp_tag": mat.comp_tag,
                            "tag": mat.tag,
                            "property_group": mat.property_group,
                            "properties": mat.properties,
                        }
                    )
                for grp_name, grp_props in mat.property_groups.items():
                    mat_actions.append(
                        {
                            "action": "set_properties",
                            "comp_tag": mat.comp_tag,
                            "tag": mat.tag,
                            "property_group": grp_name,
                            "properties": grp_props,
                        }
                    )
            elif mat.action == "create_property_group":
                mat_actions.append(
                    {
                        "action": "create_property_group",
                        "comp_tag": mat.comp_tag,
                        "tag": mat.tag,
                        "property_group": mat.property_group,
                        "property_group_label": mat.property_group_label or mat.property_group,
                        "properties": mat.properties,
                    }
                )
            elif mat.action == "material_func":
                mat_actions.append(
                    {
                        "action": "material_func",
                        "comp_tag": mat.comp_tag,
                        "tag": mat.tag,
                        "property_group": mat.property_group,
                        "func_tag": mat.func_tag,
                        "func_type": mat.func_type or "Interpolation",
                        "properties": mat.properties,
                    }
                )
            elif mat.action in ("remove", "set_active"):
                act_dict: dict[str, Any] = {
                    "action": mat.action,
                    "comp_tag": mat.comp_tag,
                    "tag": mat.tag,
                }
                if mat.active is not None:
                    act_dict["active"] = mat.active
                mat_actions.append(act_dict)
        payload["materials"] = mat_actions

    if wf.physics:
        phys_actions: list[dict[str, Any]] = []
        for phys in wf.physics:
            if phys.action == "create":
                create_phys: dict[str, Any] = {
                    "action": "create",
                    "comp_tag": phys.comp_tag,
                    "tag": phys.tag,
                    "physics_id": phys.physics_id,
                    "geom_tag": phys.geom_tag,
                }
                if phys.selection is not None:
                    create_phys["selection"] = phys.selection.model_dump(exclude_none=True)
                if phys.properties:
                    create_phys["properties"] = phys.properties
                if phys.props:
                    create_phys["props"] = phys.props
                if phys.fields:
                    create_phys["fields"] = phys.fields
                if phys.active is not None:
                    create_phys["active"] = phys.active
                if not phys.check_preconditions:
                    create_phys["check_preconditions"] = False
                phys_actions.append(create_phys)

                for feat in phys.features:
                    feat_act: dict[str, Any] = {
                        "action": feat.action,
                        "comp_tag": phys.comp_tag,
                        "physics_tag": phys.tag,
                        "tag": feat.tag,
                    }
                    if feat.feature_type:
                        feat_act["feature_type"] = feat.feature_type
                    if feat.parent_tag is not None:
                        feat_act["parent_tag"] = feat.parent_tag
                    if feat.feature_path:
                        feat_act["feature_path"] = list(feat.feature_path)
                    if feat.entity_dim is not None:
                        feat_act["entity_dim"] = feat.entity_dim
                    if feat.selection is not None:
                        feat_act["selection"] = feat.selection.model_dump(exclude_none=True)
                    if feat.extra_selections:
                        feat_act["extra_selections"] = {
                            k: v.model_dump(exclude_none=True)
                            for k, v in feat.extra_selections.items()
                        }
                    if feat.properties:
                        feat_act["properties"] = feat.properties
                    if feat.active is not None:
                        feat_act["active"] = feat.active
                    phys_actions.append(feat_act)
            elif phys.action == "prop":
                if phys.props:
                    for ptag, pvals in phys.props.items():
                        phys_actions.append(
                            {
                                "action": "prop",
                                "comp_tag": phys.comp_tag,
                                "physics_tag": phys.tag,
                                "tag": ptag,
                                "properties": pvals,
                            }
                        )
                else:
                    phys_actions.append(
                        {
                            "action": "prop",
                            "comp_tag": phys.comp_tag,
                            "physics_tag": phys.tag,
                            "tag": phys.tag,
                            "properties": phys.properties,
                        }
                    )
            elif phys.action == "field":
                if phys.fields:
                    for ftag, fvals in phys.fields.items():
                        phys_actions.append(
                            {
                                "action": "field",
                                "comp_tag": phys.comp_tag,
                                "physics_tag": phys.tag,
                                "tag": ftag,
                                "properties": fvals,
                            }
                        )
                else:
                    phys_actions.append(
                        {
                            "action": "field",
                            "comp_tag": phys.comp_tag,
                            "physics_tag": phys.tag,
                            "tag": phys.tag,
                            "properties": phys.properties,
                        }
                    )
            elif phys.action in ("remove", "set_active"):
                p_act: dict[str, Any] = {
                    "action": phys.action,
                    "comp_tag": phys.comp_tag,
                    "tag": phys.tag,
                }
                if phys.active is not None:
                    p_act["active"] = phys.active
                phys_actions.append(p_act)
        payload["physics"] = phys_actions

    if wf.multiphysics:
        mp_actions: list[dict[str, Any]] = []
        for mp in wf.multiphysics:
            if mp.action in ("create", "multiphysics"):
                mp_act: dict[str, Any] = {
                    "action": mp.action,
                    "comp_tag": mp.comp_tag,
                    "tag": mp.tag,
                    "coupling_id": mp.coupling_id,
                    "geom_tag": mp.geom_tag,
                }
                if mp.selection is not None:
                    mp_act["selection"] = mp.selection.model_dump(exclude_none=True)
                if mp.properties:
                    mp_act["properties"] = mp.properties
                if mp.active is not None:
                    mp_act["active"] = mp.active
                if not mp.check_preconditions:
                    mp_act["check_preconditions"] = False
                mp_actions.append(mp_act)

                for feat in mp.features:
                    f_act = feat.model_dump(exclude_none=True)
                    f_act["action"] = feat.action
                    f_act["comp_tag"] = mp.comp_tag
                    f_act["multiphysics_tag"] = mp.tag
                    if not f_act.get("parent_tag") and mp.parent_tag is not None:
                        f_act["parent_tag"] = mp.parent_tag
                    if not f_act.get("feature_path") and mp.feature_path:
                        f_act["feature_path"] = list(mp.feature_path)
                    if mp.geom_tag is not None and not f_act.get("geom_tag"):
                        f_act["geom_tag"] = mp.geom_tag
                    mp_actions.append(f_act)
            elif mp.action in ("feature", "modify_feature", "remove_feature", "set_active") and mp.features:
                for feat in mp.features:
                    f_act = feat.model_dump(exclude_none=True)
                    if "action" not in feat.model_fields_set:
                        f_act["action"] = mp.action
                    f_act["comp_tag"] = mp.comp_tag
                    f_act["multiphysics_tag"] = mp.tag
                    if not f_act.get("parent_tag") and mp.parent_tag is not None:
                        f_act["parent_tag"] = mp.parent_tag
                    if not f_act.get("feature_path") and mp.feature_path:
                        f_act["feature_path"] = list(mp.feature_path)
                    if mp.geom_tag is not None and not f_act.get("geom_tag"):
                        f_act["geom_tag"] = mp.geom_tag
                    mp_actions.append(f_act)
            else:
                mp_act = {
                    "action": mp.action,
                    "comp_tag": mp.comp_tag,
                    "tag": mp.tag,
                }
                if mp.parent_tag is not None:
                    mp_act["parent_tag"] = mp.parent_tag
                if mp.feature_path:
                    mp_act["feature_path"] = list(mp.feature_path)
                if mp.geom_tag is not None:
                    mp_act["geom_tag"] = mp.geom_tag
                if mp.selection is not None:
                    mp_act["selection"] = mp.selection.model_dump(exclude_none=True)
                if mp.properties:
                    mp_act["properties"] = mp.properties
                if mp.active is not None:
                    mp_act["active"] = mp.active
                mp_actions.append(mp_act)
        payload["multiphysics"] = mp_actions

    if wf.mesh is not None:
        meshes = wf.mesh if isinstance(wf.mesh, list) else [wf.mesh]
        mesh_actions: list[dict[str, Any]] = []
        for m in meshes:
            if m.action != "sequence":
                m_act: dict[str, Any] = {
                    "action": m.action,
                    "comp_tag": m.comp_tag,
                    "mesh_tag": m.tag,
                    "tag": m.tag,
                }
                if m.auto_mesh_size is not None:
                    m_act["auto_mesh_size"] = m.auto_mesh_size
                if m.output_path is not None:
                    m_act["output_path"] = m.output_path
                if m.feature_tag is not None:
                    m_act["feature_tag"] = m.feature_tag
                mesh_actions.append(m_act)
                continue

            if m.create_sequence:
                mesh_actions.append(
                    {
                        "action": "create_sequence",
                        "comp_tag": m.comp_tag,
                        "tag": m.tag,
                        "geom_tag": m.geom_tag,
                    }
                )
            for mf in m.features:
                mf_act: dict[str, Any] = {
                    "action": mf.action,
                    "comp_tag": m.comp_tag,
                    "mesh_tag": m.tag,
                    "geom_tag": m.geom_tag,
                    "tag": mf.tag,
                }
                if mf.type:
                    mf_act["type"] = mf.type
                if mf.parent_tag is not None:
                    mf_act["parent_tag"] = mf.parent_tag
                if mf.feature_path:
                    mf_act["feature_path"] = list(mf.feature_path)
                if mf.entity_dim is not None:
                    mf_act["entity_dim"] = mf.entity_dim
                if mf.selection is not None:
                    mf_act["selection"] = mf.selection.model_dump(exclude_none=True)
                if mf.properties:
                    mf_act["properties"] = mf.properties
                if mf.active is not None:
                    mf_act["active"] = mf.active
                mesh_actions.append(mf_act)
            if m.run:
                mesh_actions.append(
                    {
                        "action": "run",
                        "comp_tag": m.comp_tag,
                        "mesh_tag": m.tag,
                    }
                )
        payload["mesh"] = mesh_actions

    if wf.study is not None:
        studies = wf.study if isinstance(wf.study, list) else [wf.study]
        study_actions: list[dict[str, Any]] = []
        for st in studies:
            if st.action in ("remove", "clear_solution"):
                study_actions.append({"action": st.action, "study_tag": st.tag, "tag": st.tag})
                continue
            if st.steps:
                study_actions.append(
                    {
                        "action": "create",
                        "tag": st.tag,
                        "steps": [step.model_dump(exclude_none=True) for step in st.steps],
                        "gen_plots": st.gen_plots,
                    }
                )
            if any(
                val is not None and val != {}
                for val in (st.sol_tag, st.tlist, st.rtol, st.maxstep, st.solver_properties)
            ):
                cfg_act: dict[str, Any] = {
                    "action": "configure_solver",
                    "study_tag": st.tag,
                }
                if st.sol_tag is not None:
                    cfg_act["sol_tag"] = st.sol_tag
                if st.tlist is not None:
                    cfg_act["tlist"] = st.tlist
                if st.rtol is not None:
                    cfg_act["rtol"] = st.rtol
                if st.maxstep is not None:
                    cfg_act["maxstep"] = st.maxstep
                if st.solver_properties:
                    cfg_act["properties"] = st.solver_properties
                study_actions.append(cfg_act)
            if st.run:
                study_actions.append({"action": st.action, "study_tag": st.tag})
        payload["study"] = study_actions

    if wf.solver_sequences:
        payload["solver_sequences"] = [
            s.model_dump(exclude_none=True) for s in wf.solver_sequences
        ]

    if wf.batch:
        payload["batch"] = [b.model_dump(exclude_none=True) for b in wf.batch]

    if wf.solver_events:
        payload["solver_events"] = [e.model_dump(exclude_none=True) for e in wf.solver_events]

    if wf.reduced_models:
        payload["reduced_models"] = [r.model_dump(exclude_none=True) for r in wf.reduced_models]

    if wf.external_interfaces:
        payload["external_interfaces"] = [
            e.model_dump(exclude_none=True) for e in wf.external_interfaces
        ]

    if wf.low_level_fem:
        payload["low_level_fem"] = [f.model_dump(exclude_none=True) for f in wf.low_level_fem]

    if wf.postprocess is not None:
        pp_actions: list[dict[str, Any]] = []
        for ds in wf.postprocess.datasets:
            ds_copy = dict(ds)
            sub_act = ds_copy.pop("action", ds_copy.get("sub_action"))
            ds_act = {"action": "dataset", **ds_copy}
            if sub_act:
                ds_act["sub_action"] = sub_act
            pp_actions.append(ds_act)
        for num in wf.postprocess.numerical:
            pp_actions.append(
                {
                    "action": "numerical",
                    **num.model_dump(exclude_none=True),
                }
            )
        for tbl in wf.postprocess.tables:
            td = tbl.model_dump(exclude_none=True) if hasattr(tbl, "model_dump") else dict(tbl)
            sub_act = td.pop("action", td.get("sub_action", "create"))
            pp_actions.append({"action": "table", "sub_action": sub_act, **td})
        for eg in wf.postprocess.evaluation_groups:
            ed = eg.model_dump(exclude_none=True) if hasattr(eg, "model_dump") else dict(eg)
            sub_act = ed.pop("action", ed.get("sub_action", "create"))
            pp_actions.append({"action": "evaluation_group", "sub_action": sub_act, **ed})
        for pg in wf.postprocess.plot_groups:
            pg_copy = dict(pg)
            sub_act = pg_copy.pop("action", pg_copy.get("sub_action"))
            pg_act = {"action": "plot_group", **pg_copy}
            if sub_act:
                pg_act["sub_action"] = sub_act
            pp_actions.append(pg_act)
        for exp in wf.postprocess.export_data:
            pp_actions.append({"action": "export_data", **exp})
        for rpt in wf.postprocess.reports:
            rd = rpt.model_dump(exclude_none=True) if hasattr(rpt, "model_dump") else dict(rpt)
            sub_act = rd.pop("action", rd.get("sub_action", "create"))
            pp_actions.append({"action": "report", "sub_action": sub_act, **rd})
        for ct in wf.postprocess.color_tables:
            cd = ct.model_dump(exclude_none=True) if hasattr(ct, "model_dump") else dict(ct)
            sub_act = cd.pop("action", cd.get("sub_action", "create"))
            pp_actions.append({"action": "color_table", "sub_action": sub_act, **cd})
        for rp in wf.postprocess.result_params:
            rpd = rp.model_dump(exclude_none=True) if hasattr(rp, "model_dump") else dict(rp)
            sub_act = rpd.pop("action", rpd.get("sub_action", "set"))
            pp_actions.append({"action": "result_param", "sub_action": sub_act, **rpd})
        for cfg in wf.postprocess.configurations:
            cfd = cfg.model_dump(exclude_none=True) if hasattr(cfg, "model_dump") else dict(cfg)
            sub_act = cfd.pop("action", cfd.get("sub_action", "create"))
            pp_actions.append({"action": "configuration", "sub_action": sub_act, **cfd})
        payload["postprocess"] = pp_actions

    if wf.node_ops:
        payload["node_ops"] = [_dump_comp_scoped(n) for n in wf.node_ops]

    _validate_55_workflow_payload(payload)
    return payload


def _extract_export_targets(payload: dict[str, Any]) -> list[dict[str, Any]]:
    """Collect workflow actions that write files so they share the same staging guards."""
    targets: list[dict[str, Any]] = []
    pp = payload.get("postprocess")
    if isinstance(pp, list):
        for item in pp:
            if not isinstance(item, dict):
                continue
            if item.get("action") == "export_data":
                targets.append(item)
            elif (
                item.get("action") == "table"
                and (item.get("sub_action") == "save" or item.get("table_action") == "save")
                and item.get("output_path")
            ):
                targets.append(item)
            elif (
                item.get("action") == "report"
                and item.get("sub_action") in ("run", "generate")
                and item.get("output_path")
            ):
                targets.append(item)
    elif isinstance(pp, dict):
        for item in pp.get("export_data", []):
            if isinstance(item, dict):
                targets.append(item)
    for stage in ("geometry", "mesh", "reduced_models"):
        actions = payload.get(stage)
        if isinstance(actions, list):
            targets.extend(
                item for item in actions if isinstance(item, dict) and item.get("action") == "export"
            )
    return targets


def _infer_plan_geometry_context(payload: dict[str, Any]) -> tuple[int | None, bool]:
    known_sdim: int | None = None
    known_axi = False
    for stage_key in ("model", "geometry"):
        ops = payload.get(stage_key)
        if isinstance(ops, list):
            for op in ops:
                if isinstance(op, dict) and op.get("action") == "create_component":
                    dim = op.get("dim")
                    if isinstance(dim, int):
                        known_sdim = dim
                        known_axi = bool(op.get("axisymmetric", False))
    return known_sdim, known_axi


def _preflight_interface_preconditions(
    payload: dict[str, Any],
    *,
    source_model: Path | str | None,
    catalog: ComsolCatalog | None,
    root: Path | None,
) -> None:
    phys_ops = [
        op
        for op in payload.get("physics", [])
        if isinstance(op, dict) and op.get("action", "create") == "create" and op.get("physics_id")
    ]
    mp_ops = [
        op
        for op in payload.get("multiphysics", [])
        if isinstance(op, dict)
        and op.get("action", "create") in ("create", "multiphysics")
        and op.get("coupling_id")
    ]
    if not phys_ops and not mp_ops:
        return

    known_sdim, known_axi = _infer_plan_geometry_context(payload)
    is_blank = source_model is None
    planned_physics_ids = [str(op["physics_id"]) for op in phys_ops]

    if catalog is not None:
        for op in phys_ops:
            if not op.get("check_preconditions", True):
                continue
            geom_tag = op.get("geom_tag")
            if geom_tag is None or (isinstance(geom_tag, str) and not geom_tag.strip()):
                item_sdim: int | None = 0
                item_axi = False
            else:
                item_sdim = known_sdim
                item_axi = known_axi
            check_interface_preconditions(
                str(op["physics_id"]),
                kind="physics",
                catalog=catalog,
                sdim=item_sdim,
                axisymmetric=item_axi,
                check_licenses=True,
                raise_on_blocked=True,
            )

        for mp in mp_ops:
            if not mp.get("check_preconditions", True):
                continue
            check_interface_preconditions(
                str(mp["coupling_id"]),
                kind="multiphysics_coupling",
                catalog=catalog,
                sdim=known_sdim,
                axisymmetric=known_axi,
                active_physics=planned_physics_ids if is_blank else None,
                check_licenses=True,
                raise_on_blocked=True,
            )
        return

    xml_data = _try_parse_xml(root)
    if not xml_data:
        return
    xml_phys = xml_data.get("physics", {})
    for op in phys_ops:
        if not op.get("check_preconditions", True):
            continue
        pid = str(op["physics_id"])
        xentry = xml_phys.get(pid)
        if not xentry:
            continue
        geom_tag = op.get("geom_tag")
        item_sdim = (
            0 if (geom_tag is None or (isinstance(geom_tag, str) and not geom_tag.strip())) else known_sdim
        )
        item_axi = False if item_sdim == 0 else known_axi
        if item_sdim is not None and xentry.get("sdims"):
            from .catalog import _resolve_target_sdim_token
            from .schemas import PreconditionIssue

            target_tok, axi_issue = _resolve_target_sdim_token(item_sdim, item_axi)
            supported_upper = {s.upper() for s in xentry["sdims"]}
            if axi_issue is not None or (target_tok and target_tok not in supported_upper):
                issue = axi_issue or PreconditionIssue(
                    code="SDIM_MISMATCH",
                    message=(
                        f"Interface '{pid}' does not support requested dimension "
                        f"'{target_tok}'; supported: {xentry['sdims']}"
                    ),
                    remediation=f"Use a component with supported spatial dimension: {xentry['sdims']}",
                )
                rep = InterfacePreconditionReport(
                    interface_id=pid,
                    kind="physics",
                    supported_sdims=list(xentry["sdims"]),
                    licensed_sdims=list(xentry["sdims"]),
                    licensed=True,
                    instantiable_locally=False,
                    blocking_reasons=[issue],
                )
                raise_for_preconditions(rep)


def _enrich_and_raise_interface_error(
    exc: ComsolError,
    *,
    catalog: ComsolCatalog | None,
    root: Path | None,
    process_runner: Callable[..., Any] | None,
) -> None:
    facts = exc.preconditions
    if not isinstance(facts, dict) or not facts.get("interface_id"):
        raise exc

    iface_id = str(facts["interface_id"])
    kind = str(facts.get("kind") or "auto")
    raw_sdim = facts.get("actual_sdim")
    actual_sdim = int(raw_sdim) if isinstance(raw_sdim, int) else None
    axi = bool(facts.get("axisymmetric", False))
    existing_phys = facts.get("existing_physics_ids")
    active_physics = (
        [str(p) for p in existing_phys]
        if isinstance(existing_phys, list) and kind == "multiphysics_coupling"
        else None
    )

    try:
        report = check_interface_preconditions(
            iface_id,
            kind=kind,
            catalog=catalog,
            sdim=actual_sdim,
            axisymmetric=axi,
            active_physics=active_physics,
            check_licenses=True,
            raise_on_blocked=False,
            root=root,
            use_runtime=(catalog is None and process_runner is None),
            process_runner=process_runner,
        )
    except ComsolConnectionError:
        try:
            report = check_interface_preconditions(
                iface_id,
                kind=kind,
                catalog=catalog,
                sdim=actual_sdim,
                axisymmetric=axi,
                active_physics=active_physics,
                check_licenses=True,
                raise_on_blocked=False,
                root=root,
                use_runtime=False,
                process_runner=process_runner,
            )
        except ComsolError:
            raise exc
    except ComsolError:
        raise exc

    merged = report.model_dump(mode="json")
    for fact_key in (
        "geom_tag",
        "actual_sdim",
        "axisymmetric",
        "existing_physics_ids",
        "existing_physics_tags",
        "requested_tag",
        "tag_preexisting",
        "native_partial_tag",
        "comsol_error",
    ):
        if fact_key in facts:
            merged[fact_key] = facts[fact_key]

    if facts.get("comsol_error"):
        merged["native_creation_status"] = "rejected"
    if facts.get("native_partial_tag") and facts.get("tag_preexisting") is False:
        merged["warnings"].append(
            f"COMSOL left an incomplete tag '{facts['native_partial_tag']}' after rejecting creation. "
            "Discard this temporary model and retry from a clean source."
        )
    if not merged.get("blocking_reasons"):
        comsol_err = str(facts.get("comsol_error") or exc.message)
        merged["blocking_reasons"] = [
            {
                "code": "CONTEXT_RESTRICTED",
                "message": f"COMSOL rejected interface '{iface_id}' in current model context: {comsol_err}",
                "remediation": (
                    "Check component geometry dimension, axisymmetric flag, singleton uniqueness, "
                    "and required host physics/selections."
                ),
            }
        ]
        merged["instantiable_locally"] = False

    primary_msg = str(merged["blocking_reasons"][0].get("message", ""))
    combined_msg = (
        exc.message
        if (not primary_msg or primary_msg in exc.message)
        else f"{exc.message}; {primary_msg}"
    )
    raise_for_preconditions(merged, message=combined_msg, details=exc.details)


# ---------------------------------------------------------------------------
# Public Toolbox Functions
# ---------------------------------------------------------------------------


def create_model(
    output_path: Path | str,
    *,
    dim: int = 3,
    axisymmetric: bool = False,
    name: str = "Model",
    comp_tag: str = "comp1",
    geom_tag: str = "geom1",
    mesh_tag: str = "mesh1",
    length_unit: str = "m",
    allow_overwrite: bool = False,
    root: Path | None = None,
    timeout_sec: float | None = 120.0,
    process_runner: Callable[..., Any] | None = None,
) -> dict[str, Any]:
    """Create a fresh blank COMSOL 5.5 model (.mph) for dim in (0, 1, 2, 3) via atomic staging."""
    if dim not in (0, 1, 2, 3):
        raise InvalidParameterError(f"Model dimension 'dim' must be 0, 1, 2, or 3; got {dim!r}")
    if axisymmetric and dim not in (1, 2):
        raise InvalidParameterError(
            f"Axisymmetric geometry is only valid for dim=1 or dim=2; got dim={dim!r}"
        )
    return _bridge.create_blank_model(
        output_path,
        dim=dim,
        axisymmetric=axisymmetric,
        name=name,
        comp_tag=comp_tag,
        geom_tag=geom_tag,
        mesh_tag=mesh_tag,
        length_unit=length_unit,
        allow_overwrite=allow_overwrite,
        root=root,
        timeout_sec=timeout_sec,
        process_runner=process_runner,
    )


def run_workflow(
    plan: WorkflowPlan | dict[str, Any],
    *,
    source_model: Path | str | None = None,
    output_model: Path | str | None = None,
    allow_overwrite: bool = False,
    timeout_sec: float | None = 1800.0,
    lock_dir: Path | str | None = None,
    root: Path | None = None,
    process_runner: Callable[..., Any] | None = None,
    check_preconditions: bool = True,
    catalog: ComsolCatalog | None = None,
) -> WorkflowResult:
    """Execute a multi-stage COMSOL 5.5 modeling workflow with CoW, SHA-256, and atomic staging."""
    payload = _compile_workflow_payload(plan)

    if check_preconditions:
        _preflight_interface_preconditions(
            payload,
            source_model=source_model,
            catalog=catalog,
            root=root,
        )

    for stage_key in ("physics", "multiphysics"):
        ops = payload.get(stage_key)
        if isinstance(ops, list):
            for op in ops:
                if isinstance(op, dict):
                    op.pop("check_preconditions", None)

    export_entries = _extract_export_targets(payload)

    src_resolved = Path(source_model).resolve() if source_model is not None else None
    out_resolved = Path(output_model).resolve() if output_model is not None else None
    if (
        src_resolved is not None
        and out_resolved is not None
        and (
            src_resolved == out_resolved
            or (Path(output_model).exists() and src_resolved.samefile(Path(output_model)))
        )
    ):
        raise ModelValidationError(
            "Refusing to overwrite source model: source and output paths alias the same file"
        )
    seen_export_targets: set[Path] = set()

    staged_exports: list[tuple[dict[str, Any], Path, Path, str]] = []
    for entry in export_entries:
        etype = str(entry.get("type", "")).strip()
        if entry.get("action") == "export_data" and etype.lower() == "image":
            raise ApiUnsupportedError(
                "Image export is unsupported inside run_workflow; use export_image() instead"
            )
        raw_out = entry.get("output_path")
        if not raw_out or not str(raw_out).strip():
            raise InvalidParameterError("Workflow export requires a non-empty 'output_path'")
        final_path = Path(str(raw_out))
        if final_path.is_symlink():
            raise ModelValidationError(f"Refusing to write workflow export to symlink: {final_path}")
        final_resolved = final_path.resolve()
        if src_resolved is not None and (
            final_resolved == src_resolved
            or (final_path.exists() and final_path.samefile(src_resolved))
        ):
            raise ModelValidationError(
                f"Refusing to overwrite source model via workflow export: {final_path}"
            )
        if out_resolved is not None and final_resolved == out_resolved:
            raise ModelValidationError(
                f"Refusing to collide workflow export target with output_model: {final_path}"
            )
        if final_resolved in seen_export_targets:
            raise ModelValidationError(
                f"Duplicate export output_path in workflow: {final_path}"
            )
        seen_export_targets.add(final_resolved)
        if final_path.exists() and not allow_overwrite:
            raise FileExistsError(
                f"Export destination already exists and allow_overwrite=False: {final_path}"
            )
        final_path.parent.mkdir(parents=True, exist_ok=True)
        staging_dir = final_path.parent / ".staging"
        staging_dir.mkdir(parents=True, exist_ok=True)
        stage_id = uuid.uuid4().hex[:12]
        staging_path = staging_dir / f"stage_{stage_id}_{final_path.name}"
        entry["output_path"] = str(staging_path.resolve())
        staged_exports.append((entry, staging_path, final_path, stage_id))

    resolved_lock_dir = _resolve_lock_dir(output_model, lock_dir)

    exported_files: list[dict[str, Any]] = []
    with contextlib.ExitStack() as stack:
        for _, staging_path, _, stage_id in staged_exports:
            stack.enter_context(task_staging_session(staging_path, stage_id))
        try:
            raw_res = _bridge.run_workflow_command(
                payload,
                source_model=source_model,
                output_model=output_model,
                staged_exports=tuple((path, dest, sid) for _, path, dest, sid in staged_exports),
                allow_overwrite=allow_overwrite,
                lock_dir=resolved_lock_dir,
                root=root,
                timeout_sec=timeout_sec,
                process_runner=process_runner,
            )
        except ComsolError as exc:
            for _, staging_path, final_path, stage_id in staged_exports:
                quarantine_staging_file(staging_path, final_path, stage_id, reason="failed")
            if check_preconditions and isinstance(exc.preconditions, dict):
                _enrich_and_raise_interface_error(
                    exc,
                    catalog=catalog,
                    root=root,
                    process_runner=process_runner,
                )
            raise
        except Exception:
            for _, staging_path, final_path, stage_id in staged_exports:
                quarantine_staging_file(staging_path, final_path, stage_id, reason="failed")
            raise

        for index, (entry, _, _, _) in enumerate(staged_exports):
            exported_files.append(
                {
                    "tag": entry.get("tag", ""),
                    "type": entry.get("type", entry.get("action", "")),
                    **raw_res["exported_files"][index],
                }
            )

    known_keys = {
        "status",
        "operation",
        "source_model",
        "source_sha256",
        "output_model",
        "output_sha256",
        "launch_mode",
        "elapsed_ms",
        "stage_results",
        "exported_files",
        "numerical_results",
        "solution_stats",
    }
    extra = {k: v for k, v in raw_res.items() if k not in known_keys and k != "log"}

    raw_stages = raw_res.get("stage_results", {})
    raw_numerical = raw_res.get("numerical_results", {})
    if staged_exports and isinstance(raw_stages, dict):
        published = {
            entry["output_path"]: exported_files[index]["output_path"]
            for index, (entry, _, _, _) in enumerate(staged_exports)
        }
        for actions in raw_stages.values():
            if not isinstance(actions, list):
                continue
            for item in actions:
                path = item.get("output_path") if isinstance(item, dict) else None
                if isinstance(path, str) and path in published:
                    item["output_path"] = published[path]

    return WorkflowResult(
        status=str(raw_res.get("status", "SUCCESS")),
        operation=str(raw_res.get("operation", "run_workflow")),
        source_model=raw_res.get("source_model"),
        source_sha256=raw_res.get("source_sha256"),
        output_model=raw_res.get("output_model"),
        output_sha256=raw_res.get("output_sha256"),
        launch_mode=raw_res.get("launch_mode"),
        elapsed_ms=raw_res.get("elapsed_ms"),
        stage_results=raw_stages if isinstance(raw_stages, (dict, list)) else {},
        exported_files=exported_files or list(raw_res.get("exported_files", [])),
        numerical_results=raw_numerical if isinstance(raw_numerical, (dict, list)) else {},
        solution_stats=raw_res.get("solution_stats"),
        extra=extra,
    )


def set_parameters(
    source_model: Path | str | None,
    output_model: Path | str | None,
    parameters: dict[str, Any] | list[ParamGroupSpec | dict[str, Any]],
    *,
    allow_overwrite: bool = False,
    timeout_sec: float | None = 300.0,
    lock_dir: Path | str | None = None,
    root: Path | None = None,
    process_runner: Callable[..., Any] | None = None,
) -> WorkflowResult:
    """Set global parameters or parameter groups on a model copy via CoW workflow execution."""
    if not parameters:
        raise InvalidParameterError("parameters cannot be empty")
    parsed_params: dict[str, Any] | list[ParamGroupSpec]
    if isinstance(parameters, list):
        parsed_params = [
            p if isinstance(p, ParamGroupSpec) else ParamGroupSpec.model_validate(p)
            for p in parameters
        ]
    else:
        parsed_params = parameters
    plan = WorkflowPlan(parameters=parsed_params)
    return run_workflow(
        plan,
        source_model=source_model,
        output_model=output_model,
        allow_overwrite=allow_overwrite,
        timeout_sec=timeout_sec,
        lock_dir=lock_dir,
        root=root,
        process_runner=process_runner,
    )


def apply_geometry(
    source_model: Path | str | None,
    output_model: Path | str | None,
    operations: list[GeometryOpSpec | dict[str, Any]],
    *,
    comp_tag: str = "comp1",
    geom_tag: str = "geom1",
    allow_overwrite: bool = False,
    timeout_sec: float | None = 300.0,
    lock_dir: Path | str | None = None,
    root: Path | None = None,
    process_runner: Callable[..., Any] | None = None,
) -> WorkflowResult:
    """Apply geometry operations and named selections to a model copy."""
    if not operations:
        raise InvalidParameterError("geometry operations list cannot be empty")
    parsed = [
        op if isinstance(op, GeometryOpSpec) else GeometryOpSpec.model_validate(op)
        for op in operations
    ]
    plan = WorkflowPlan(comp_tag=comp_tag, geom_tag=geom_tag, geometry=parsed)
    return run_workflow(
        plan,
        source_model=source_model,
        output_model=output_model,
        allow_overwrite=allow_overwrite,
        timeout_sec=timeout_sec,
        lock_dir=lock_dir,
        root=root,
        process_runner=process_runner,
    )


def apply_material(
    source_model: Path | str | None,
    output_model: Path | str | None,
    material: MaterialSpec | dict[str, Any] | list[MaterialSpec | dict[str, Any]],
    *,
    comp_tag: str | None = "comp1",
    allow_overwrite: bool = False,
    timeout_sec: float | None = 300.0,
    lock_dir: Path | str | None = None,
    root: Path | None = None,
    process_runner: Callable[..., Any] | None = None,
) -> WorkflowResult:
    """Create and configure one or more materials on a model copy."""
    items = material if isinstance(material, list) else [material]
    if not items:
        raise InvalidParameterError("material specification cannot be empty")
    parsed: list[MaterialSpec] = []
    for m in items:
        if isinstance(m, MaterialSpec):
            parsed.append(m)
        elif isinstance(m, dict):
            m_in = (
                {**m, "comp_tag": None}
                if (comp_tag is None or (isinstance(comp_tag, str) and not comp_tag.strip()))
                and "comp_tag" not in m
                else m
            )
            parsed.append(MaterialSpec.model_validate(m_in))
        else:
            parsed.append(MaterialSpec.model_validate(m))
    wf_comp_tag = comp_tag if (isinstance(comp_tag, str) and comp_tag.strip()) else "comp1"
    plan = WorkflowPlan(comp_tag=wf_comp_tag, materials=parsed)
    return run_workflow(
        plan,
        source_model=source_model,
        output_model=output_model,
        allow_overwrite=allow_overwrite,
        timeout_sec=timeout_sec,
        lock_dir=lock_dir,
        root=root,
        process_runner=process_runner,
    )


def apply_physics(
    source_model: Path | str | None,
    output_model: Path | str | None,
    physics_list: list[PhysicsInterfaceSpec | dict[str, Any]],
    multiphysics_list: list[MultiphysicsSpec | dict[str, Any]] | None = None,
    *,
    comp_tag: str = "comp1",
    geom_tag: str = "geom1",
    allow_overwrite: bool = False,
    timeout_sec: float | None = 300.0,
    lock_dir: Path | str | None = None,
    root: Path | None = None,
    process_runner: Callable[..., Any] | None = None,
    check_preconditions: bool = True,
    catalog: ComsolCatalog | None = None,
) -> WorkflowResult:
    """Add physics interfaces, features, and multiphysics couplings to a model copy."""
    if not physics_list and not multiphysics_list:
        raise InvalidParameterError("physics_list and multiphysics_list cannot both be empty")
    parsed_phys = [
        p if isinstance(p, PhysicsInterfaceSpec) else PhysicsInterfaceSpec.model_validate(p)
        for p in physics_list
    ]
    parsed_mp = [
        mp if isinstance(mp, MultiphysicsSpec) else MultiphysicsSpec.model_validate(mp)
        for mp in (multiphysics_list or [])
    ]
    plan = WorkflowPlan(
        comp_tag=comp_tag,
        geom_tag=geom_tag,
        physics=parsed_phys,
        multiphysics=parsed_mp,
    )
    return run_workflow(
        plan,
        source_model=source_model,
        output_model=output_model,
        allow_overwrite=allow_overwrite,
        timeout_sec=timeout_sec,
        lock_dir=lock_dir,
        root=root,
        process_runner=process_runner,
        check_preconditions=check_preconditions,
        catalog=catalog,
    )


def apply_mesh(
    source_model: Path | str | None,
    output_model: Path | str | None,
    mesh_spec: MeshSpec | dict[str, Any],
    *,
    allow_overwrite: bool = False,
    timeout_sec: float | None = 600.0,
    lock_dir: Path | str | None = None,
    root: Path | None = None,
    process_runner: Callable[..., Any] | None = None,
) -> WorkflowResult:
    """Create and optionally build a mesh sequence on a model copy."""
    parsed = mesh_spec if isinstance(mesh_spec, MeshSpec) else MeshSpec.model_validate(mesh_spec)
    plan = WorkflowPlan(comp_tag=parsed.comp_tag, geom_tag=parsed.geom_tag, mesh=parsed)
    return run_workflow(
        plan,
        source_model=source_model,
        output_model=output_model,
        allow_overwrite=allow_overwrite,
        timeout_sec=timeout_sec,
        lock_dir=lock_dir,
        root=root,
        process_runner=process_runner,
    )


def create_and_run_study(
    source_model: Path | str | None,
    output_model: Path | str | None,
    study_spec: StudySpec | dict[str, Any],
    *,
    timeout_sec: float | None = 1800.0,
    lock_dir: Path | str | None = None,
    allow_overwrite: bool = False,
    root: Path | None = None,
    process_runner: Callable[..., Any] | None = None,
) -> WorkflowResult:
    """Create a study, configure solver tolerances/timesteps, and execute it under solver lock."""
    parsed = study_spec if isinstance(study_spec, StudySpec) else StudySpec.model_validate(study_spec)
    plan = WorkflowPlan(study=parsed)
    return run_workflow(
        plan,
        source_model=source_model,
        output_model=output_model,
        allow_overwrite=allow_overwrite,
        timeout_sec=timeout_sec,
        lock_dir=lock_dir,
        root=root,
        process_runner=process_runner,
    )


def _coerce_comp_scoped(items: list[Any] | None, cls: type[Any], comp_tag: str | None) -> list[Any]:
    if not items:
        return []
    global_mode = comp_tag is None or (isinstance(comp_tag, str) and not comp_tag.strip())
    out: list[Any] = []
    for item in items:
        if isinstance(item, cls):
            out.append(item)
        elif isinstance(item, dict):
            item_in = (
                {**item, "comp_tag": None} if (global_mode and "comp_tag" not in item) else item
            )
            out.append(cls.model_validate(item_in))
        else:
            out.append(cls.model_validate(item))
    return out


def apply_definitions(
    source_model: Path | str | None,
    output_model: Path | str | None,
    *,
    model: list[ModelMetaSpec | dict[str, Any]] | None = None,
    param_groups: list[ParamGroupSpec | dict[str, Any]] | None = None,
    functions: list[FunctionSpec | dict[str, Any]] | None = None,
    variables: list[VariableSpec | dict[str, Any]] | None = None,
    couplings: list[CouplingOperatorSpec | dict[str, Any]] | None = None,
    coord_systems: list[CoordSystemSpec | dict[str, Any]] | None = None,
    selections: list[SelectionOpSpec | dict[str, Any]] | None = None,
    pairs: list[PairSpec | dict[str, Any]] | None = None,
    common: list[CommonFeatureSpec | dict[str, Any]] | None = None,
    probes: list[ProbeSpec | dict[str, Any]] | None = None,
    views: list[ViewSpec | dict[str, Any]] | None = None,
    comp_tag: str | None = "comp1",
    geom_tag: str = "geom1",
    allow_overwrite: bool = False,
    timeout_sec: float | None = 300.0,
    lock_dir: Path | str | None = None,
    root: Path | None = None,
    process_runner: Callable[..., Any] | None = None,
    extra_dims: list[ExtraDimSpec | dict[str, Any]] | None = None,
    mass_properties: list[MassPropertySpec | dict[str, Any]] | None = None,
    thermodynamics: list[ThermodynamicsSpec | dict[str, Any]] | None = None,
) -> WorkflowResult:
    """Apply model metadata, parameter groups, functions, variables, couplings, and definitions via CoW."""
    if not any(
        [
            model,
            param_groups,
            functions,
            variables,
            couplings,
            coord_systems,
            selections,
            pairs,
            common,
            probes,
            views,
            extra_dims,
            mass_properties,
            thermodynamics,
        ]
    ):
        raise InvalidParameterError("At least one definitions section must be non-empty")

    wf_comp_tag = comp_tag if (isinstance(comp_tag, str) and comp_tag.strip()) else "comp1"
    plan = WorkflowPlan(
        comp_tag=wf_comp_tag,
        geom_tag=geom_tag,
        model=[
            m if isinstance(m, ModelMetaSpec) else ModelMetaSpec.model_validate(m)
            for m in (model or [])
        ],
        parameters=[
            p if isinstance(p, ParamGroupSpec) else ParamGroupSpec.model_validate(p)
            for p in (param_groups or [])
        ]
        if param_groups
        else {},
        functions=_coerce_comp_scoped(functions, FunctionSpec, comp_tag),
        extra_dims=_coerce_comp_scoped(extra_dims, ExtraDimSpec, comp_tag),
        selections=_coerce_comp_scoped(selections, SelectionOpSpec, comp_tag),
        coord_systems=_coerce_comp_scoped(coord_systems, CoordSystemSpec, comp_tag),
        variables=_coerce_comp_scoped(variables, VariableSpec, comp_tag),
        couplings=_coerce_comp_scoped(couplings, CouplingOperatorSpec, comp_tag),
        pairs=[
            p if isinstance(p, PairSpec) else PairSpec.model_validate(p)
            for p in (pairs or [])
        ],
        common=_coerce_comp_scoped(common, CommonFeatureSpec, comp_tag),
        probes=_coerce_comp_scoped(probes, ProbeSpec, comp_tag),
        mass_properties=_coerce_comp_scoped(mass_properties, MassPropertySpec, comp_tag),
        views=_coerce_comp_scoped(views, ViewSpec, comp_tag),
        thermodynamics=[
            t if isinstance(t, ThermodynamicsSpec) else ThermodynamicsSpec.model_validate(t)
            for t in (thermodynamics or [])
        ],
    )
    return run_workflow(
        plan,
        source_model=source_model,
        output_model=output_model,
        allow_overwrite=allow_overwrite,
        timeout_sec=timeout_sec,
        lock_dir=lock_dir,
        root=root,
        process_runner=process_runner,
    )


def apply_advanced_apis(
    source_model: Path | str | None,
    output_model: Path | str | None,
    *,
    extra_dims: list[ExtraDimSpec | dict[str, Any]] | None = None,
    mass_properties: list[MassPropertySpec | dict[str, Any]] | None = None,
    thermodynamics: list[ThermodynamicsSpec | dict[str, Any]] | None = None,
    reduced_models: list[ReducedModelSpec | dict[str, Any]] | None = None,
    external_interfaces: list[ExternalInterfaceSpec | dict[str, Any]] | None = None,
    low_level_fem: list[LowLevelFemSpec | dict[str, Any]] | None = None,
    comp_tag: str | None = "comp1",
    geom_tag: str = "geom1",
    allow_overwrite: bool = False,
    timeout_sec: float | None = 300.0,
    lock_dir: Path | str | None = None,
    root: Path | None = None,
    process_runner: Callable[..., Any] | None = None,
) -> WorkflowResult:
    """Apply extended COMSOL 5.5 Model APIs (extra dims, mass properties, ROMs, low-level FEM) via CoW."""
    if not any(
        [
            extra_dims,
            mass_properties,
            thermodynamics,
            reduced_models,
            external_interfaces,
            low_level_fem,
        ]
    ):
        raise InvalidParameterError("At least one advanced API section must be non-empty")

    wf_comp_tag = comp_tag if (isinstance(comp_tag, str) and comp_tag.strip()) else "comp1"
    plan = WorkflowPlan(
        comp_tag=wf_comp_tag,
        geom_tag=geom_tag,
        extra_dims=_coerce_comp_scoped(extra_dims, ExtraDimSpec, comp_tag),
        mass_properties=_coerce_comp_scoped(mass_properties, MassPropertySpec, comp_tag),
        thermodynamics=[
            t if isinstance(t, ThermodynamicsSpec) else ThermodynamicsSpec.model_validate(t)
            for t in (thermodynamics or [])
        ],
        reduced_models=[
            r if isinstance(r, ReducedModelSpec) else ReducedModelSpec.model_validate(r)
            for r in (reduced_models or [])
        ],
        external_interfaces=[
            e if isinstance(e, ExternalInterfaceSpec) else ExternalInterfaceSpec.model_validate(e)
            for e in (external_interfaces or [])
        ],
        low_level_fem=[
            f if isinstance(f, LowLevelFemSpec) else LowLevelFemSpec.model_validate(f)
            for f in (low_level_fem or [])
        ],
    )
    return run_workflow(
        plan,
        source_model=source_model,
        output_model=output_model,
        allow_overwrite=allow_overwrite,
        timeout_sec=timeout_sec,
        lock_dir=lock_dir,
        root=root,
        process_runner=process_runner,
    )


def apply_coord_systems(
    source_model: Path | str | None,
    output_model: Path | str | None,
    coord_systems: list[CoordSystemSpec | dict[str, Any]],
    *,
    comp_tag: str | None = "comp1",
    geom_tag: str = "geom1",
    allow_overwrite: bool = False,
    timeout_sec: float | None = 300.0,
    lock_dir: Path | str | None = None,
    root: Path | None = None,
    process_runner: Callable[..., Any] | None = None,
) -> WorkflowResult:
    """Create or update coordinate systems via CoW."""
    if not coord_systems:
        raise InvalidParameterError("coord_systems list cannot be empty")
    return apply_definitions(
        source_model,
        output_model,
        coord_systems=coord_systems,
        comp_tag=comp_tag,
        geom_tag=geom_tag,
        allow_overwrite=allow_overwrite,
        timeout_sec=timeout_sec,
        lock_dir=lock_dir,
        root=root,
        process_runner=process_runner,
    )


def manage_study_solver(
    source_model: Path | str | None,
    output_model: Path | str | None,
    *,
    study: StudySpec | dict[str, Any] | list[StudySpec | dict[str, Any]] | None = None,
    solver_sequences: list[SolverSequenceSpec | dict[str, Any]] | None = None,
    batch: list[BatchSpec | dict[str, Any]] | None = None,
    solver_events: list[SolverEventSpec | dict[str, Any]] | None = None,
    allow_overwrite: bool = False,
    timeout_sec: float | None = 1800.0,
    lock_dir: Path | str | None = None,
    root: Path | None = None,
    process_runner: Callable[..., Any] | None = None,
) -> WorkflowResult:
    """Manage studies, solver sequences, batch/parametric sweeps, and solver events under solver lock."""
    if not any([study, solver_sequences, batch, solver_events]):
        raise InvalidParameterError(
            "At least one of study, solver_sequences, batch, or solver_events must be provided"
        )

    parsed_study: StudySpec | list[StudySpec] | None = None
    if study is not None:
        if isinstance(study, list):
            parsed_study = [
                s if isinstance(s, StudySpec) else StudySpec.model_validate(s) for s in study
            ]
        else:
            parsed_study = study if isinstance(study, StudySpec) else StudySpec.model_validate(study)

    plan = WorkflowPlan(
        study=parsed_study,
        solver_sequences=[
            s if isinstance(s, SolverSequenceSpec) else SolverSequenceSpec.model_validate(s)
            for s in (solver_sequences or [])
        ],
        batch=[
            b if isinstance(b, BatchSpec) else BatchSpec.model_validate(b)
            for b in (batch or [])
        ],
        solver_events=[
            e if isinstance(e, SolverEventSpec) else SolverEventSpec.model_validate(e)
            for e in (solver_events or [])
        ],
    )
    payload = _compile_workflow_payload(plan)
    resolved_lock_dir = _resolve_lock_dir(output_model, lock_dir)

    if _bridge._workflow_needs_solver_lock(payload):
        return run_workflow(
            plan,
            source_model=source_model,
            output_model=output_model,
            allow_overwrite=allow_overwrite,
            timeout_sec=timeout_sec,
            lock_dir=resolved_lock_dir,
            root=root,
            process_runner=process_runner,
        )

    with _bridge.comsol_solver_lock(lock_dir=resolved_lock_dir):
        return run_workflow(
            plan,
            source_model=source_model,
            output_model=output_model,
            allow_overwrite=allow_overwrite,
            timeout_sec=timeout_sec,
            lock_dir=resolved_lock_dir,
            root=root,
            process_runner=process_runner,
        )


def apply_postprocess(
    source_model: Path | str | None,
    output_model: Path | str | None,
    postprocess: PostprocessSpec | dict[str, Any],
    *,
    allow_overwrite: bool = False,
    timeout_sec: float | None = 300.0,
    lock_dir: Path | str | None = None,
    root: Path | None = None,
    process_runner: Callable[..., Any] | None = None,
) -> WorkflowResult:
    """Apply datasets, numerical evaluations, tables, evaluation groups, plots, and data exports."""
    parsed = (
        postprocess
        if isinstance(postprocess, PostprocessSpec)
        else PostprocessSpec.model_validate(postprocess)
    )
    plan = WorkflowPlan(postprocess=parsed)
    return run_workflow(
        plan,
        source_model=source_model,
        output_model=output_model,
        allow_overwrite=allow_overwrite,
        timeout_sec=timeout_sec,
        lock_dir=lock_dir,
        root=root,
        process_runner=process_runner,
    )


def manage_nodes(
    source_model: Path | str | None,
    output_model: Path | str | None,
    node_ops: list[NodeOpSpec | dict[str, Any]],
    *,
    comp_tag: str = "comp1",
    allow_overwrite: bool = False,
    timeout_sec: float | None = 300.0,
    lock_dir: Path | str | None = None,
    root: Path | None = None,
    process_runner: Callable[..., Any] | None = None,
) -> WorkflowResult:
    """Perform generic lifecycle node CRUD (remove, set_active, set_label, duplicate, modify_properties)."""
    if not node_ops:
        raise InvalidParameterError("node_ops list cannot be empty")
    parsed = [
        n if isinstance(n, NodeOpSpec) else NodeOpSpec.model_validate(n)
        for n in node_ops
    ]
    plan = WorkflowPlan(comp_tag=comp_tag, node_ops=parsed)
    return run_workflow(
        plan,
        source_model=source_model,
        output_model=output_model,
        allow_overwrite=allow_overwrite,
        timeout_sec=timeout_sec,
        lock_dir=lock_dir,
        root=root,
        process_runner=process_runner,
    )


def inspect_interface(
    interface_id: str,
    *,
    kind: str = "auto",
    sdim: int | None = None,
    axisymmetric: bool = False,
    active_physics: list[str] | None = None,
    check_licenses: bool = True,
    use_runtime: bool = True,
    catalog: ComsolCatalog | None = None,
    root: Path | None = None,
    timeout_sec: float | None = 120.0,
    process_runner: Callable[..., Any] | None = None,
) -> dict[str, Any]:
    """Inspect a physics or multiphysics coupling interface and its preconditions."""
    return get_interface_spec(
        interface_id,
        kind=kind,
        catalog=catalog,
        sdim=sdim,
        axisymmetric=axisymmetric,
        active_physics=active_physics,
        check_licenses=check_licenses,
        use_runtime=use_runtime,
        root=root,
        timeout_sec=timeout_sec,
        process_runner=process_runner,
    )


def check_preconditions(
    interface_id: str,
    *,
    kind: str = "auto",
    sdim: int | None = None,
    axisymmetric: bool = False,
    active_physics: list[str] | None = None,
    check_licenses: bool = True,
    raise_on_blocked: bool = False,
    use_runtime: bool = True,
    catalog: ComsolCatalog | None = None,
    root: Path | None = None,
    timeout_sec: float | None = 120.0,
    process_runner: Callable[..., Any] | None = None,
) -> InterfacePreconditionReport:
    """Evaluate structured preconditions for a physics or coupling interface."""
    return check_interface_preconditions(
        interface_id,
        kind=kind,
        catalog=catalog,
        sdim=sdim,
        axisymmetric=axisymmetric,
        active_physics=active_physics,
        check_licenses=check_licenses,
        raise_on_blocked=raise_on_blocked,
        use_runtime=use_runtime,
        root=root,
        timeout_sec=timeout_sec,
        process_runner=process_runner,
    )


def evaluate_results(
    model_path: Path | str,
    evaluations: list[NumericalEvalSpec | dict[str, Any]] | dict[str, Any],
    *,
    timeout_sec: float | None = 300.0,
    root: Path | None = None,
    process_runner: Callable[..., Any] | None = None,
) -> dict[str, Any]:
    """Evaluate derived numerical values on a solved model without mutating it."""
    if isinstance(evaluations, dict):
        eval_spec = evaluations
    else:
        parsed = [
            ev if isinstance(ev, NumericalEvalSpec) else NumericalEvalSpec.model_validate(ev)
            for ev in evaluations
        ]
        eval_spec = {"evaluations": [ev.model_dump(exclude_none=True) for ev in parsed]}
    return _bridge.eval_expressions_command(
        model_path,
        eval_spec,
        root=root,
        timeout_sec=timeout_sec,
        process_runner=process_runner,
    )


def inspect_node(
    model_path: Path | str,
    target: str | dict[str, Any],
    *,
    timeout_sec: float | None = 120.0,
    root: Path | None = None,
    process_runner: Callable[..., Any] | None = None,
) -> dict[str, Any]:
    """Read-only inspection of a model node's properties, allowed values, and selections."""
    target_dict = {"node_path": target} if isinstance(target, str) else dict(target)
    _validate_55_inspect_target(target_dict)
    return _bridge.inspect_node_command(
        model_path,
        target_dict,
        root=root,
        timeout_sec=timeout_sec,
        process_runner=process_runner,
    )


def export_to_java(
    model_path: Path | str,
    output_java_path: Path | str,
    *,
    allow_overwrite: bool = False,
    timeout_sec: float | None = 120.0,
    root: Path | None = None,
    process_runner: Callable[..., Any] | None = None,
) -> dict[str, Any]:
    """Export a COMSOL 5.5 .mph model into readable Java API source (.java)."""
    return _bridge.export_to_java_command(
        model_path,
        output_java_path,
        allow_overwrite=allow_overwrite,
        root=root,
        timeout_sec=timeout_sec,
        process_runner=process_runner,
    )


def export_image(
    model_path: Path | str,
    output_image_path: Path | str,
    plot_tag: str,
    *,
    width: int = 1200,
    height: int = 800,
    solnum: int | None = None,
    allow_overwrite: bool = False,
    timeout_sec: float | None = 180.0,
    root: Path | None = None,
    process_runner: Callable[..., Any] | None = None,
) -> dict[str, Any]:
    """Render a PlotGroup to an offscreen PNG image using isolated software graphics."""
    return _bridge.export_image_command(
        model_path,
        output_image_path,
        plot_tag,
        width=width,
        height=height,
        solnum=solnum,
        allow_overwrite=allow_overwrite,
        root=root,
        timeout_sec=timeout_sec,
        process_runner=process_runner,
    )


def _render_dynamic_executor_java(java_snippet: str, *, is_graphics: bool) -> str:
    """Generate Java 7 (-1.7) DynamicSnippetExecutor.java wrapping user snippet (no JNA)."""
    snippet_has_run = bool(_RUN_METHOD_RE.search(java_snippet))
    if snippet_has_run:
        run_member = java_snippet
    else:
        indented = "\n".join(f"        {line}" for line in java_snippet.splitlines())
        run_member = (
            "    public static void run(Model model) throws Exception {\n"
            f"{indented}\n"
            "    }"
        )

    if is_graphics:
        standalone_init = """
                String prefsDir = System.getProperty("cs.prefsdir");
                if (!"sw".equals(System.getProperty("cs.3drend"))
                        || prefsDir == null || !new File(prefsDir).isDirectory()) {
                    throw new IllegalStateException("Graphics execution requires -Dcs.3drend=sw and isolated -Dcs.prefsdir");
                }
                ModelUtil.initStandalone(true);
                ModelUtil.showProgress((String) null);
                ModelUtil.setPreference("graphics.rendering.3drend", "sw");
                ModelUtil.setPreference("graphics.image.softwareimageexport", "on");
                String actualRenderer = ModelUtil.getPreference("graphics.rendering.3drend");
                if (!"sw".equals(actualRenderer)) {
                    throw new IllegalStateException("Software renderer readback failed: " + actualRenderer);
                }
                System.out.println("COMSOL_GRAPHICS_RENDERER_READBACK=" + actualRenderer);
                System.out.println("COMSOL_GRAPHICS_PREFSDIR_READBACK="
                    + Base64.getEncoder().encodeToString(prefsDir.getBytes(StandardCharsets.UTF_8)));
"""
    else:
        standalone_init = """
                ModelUtil.initStandalone(false);
                ModelUtil.showProgress((String) null);
"""

    return f"""import java.io.*;
import java.nio.charset.StandardCharsets;
import java.util.*;
import com.comsol.model.*;
import com.comsol.model.physics.*;
import com.comsol.model.util.*;

public class DynamicSnippetExecutor {{

    protected static boolean hasTag(String[] tags, String target) {{
        if (tags == null || target == null) return false;
        return Arrays.asList(tags).contains(target);
    }}

    protected static int[] readSelectionEntities(Object selObj) {{
        if (selObj == null) return new int[0];
        if (selObj instanceof Selection) {{
            Selection sel = (Selection) selObj;
            try {{
                int[] input = sel.inputEntities();
                if (input != null) return input;
            }} catch (Throwable ignored) {{}}
            try {{
                int dim = sel.inputDimension();
                if (dim >= 0) {{
                    int[] ents = sel.entities(dim);
                    if (ents != null) return ents;
                }}
            }} catch (Throwable ignored) {{}}
            try {{
                int[] dims = sel.dimension();
                if (dims != null && dims.length > 0) {{
                    int[] ents = sel.entities(dims[0]);
                    if (ents != null) return ents;
                }}
            }} catch (Throwable ignored) {{}}
            return new int[0];
        }}
        try {{
            return (int[]) selObj.getClass().getMethod("inputEntities").invoke(selObj);
        }} catch (Throwable ignored) {{}}
        try {{
            return (int[]) selObj.getClass().getMethod("entities").invoke(selObj);
        }} catch (Throwable ignored) {{}}
        return new int[0];
    }}

{run_member}

    private static String decodeB64(String v) {{
        return new String(Base64.getDecoder().decode(v), StandardCharsets.UTF_8);
    }}

    private static String jsonEscape(String s) {{
        if (s == null) return "null";
        StringBuilder sb = new StringBuilder("\\"");
        for (int i = 0; i < s.length(); i++) {{
            char c = s.charAt(i);
            if (c == '\\\\') sb.append("\\\\\\\\");
            else if (c == '"') sb.append("\\\\\\"");
            else if (c == '\\n') sb.append("\\\\n");
            else if (c == '\\r') sb.append("\\\\r");
            else if (c == '\\t') sb.append("\\\\t");
            else if (c < 32) sb.append(String.format("\\\\u%04x", (int) c));
            else sb.append(c);
        }}
        sb.append("\\"");
        return sb.toString();
    }}

    public static void main(String[] args) {{
        boolean standalone = args.length >= 3 && !"batch".equals(args[2]) && "c3RhbmRhbG9uZQ==".equals(args[2]);
        try {{
            if (standalone) {{
                System.setOut(new PrintStream(System.out, true, "UTF-8"));
                System.setErr(new PrintStream(System.err, true, "UTF-8"));
            }}
            String srcPath = standalone ? decodeB64(args[0]) : args[0];
            String outPath = standalone ? decodeB64(args[1]) : args[1];
            if (standalone) {{
                {standalone_init}
            }}
            Model model;
            if ("-".equals(srcPath)) {{
                model = ModelUtil.create("Model");
            }} else {{
                model = ModelUtil.loadCopy("Model", srcPath);
            }}
            run(model);
            if (!"-".equals(outPath)) {{
                model.save(outPath);
            }}
            System.out.println("<<<JSON_START>>>{{\\"status\\":\\"SUCCESS\\",\\"operation\\":\\"execute_java\\",\\"model_tag\\":" + jsonEscape(model.tag()) + "}}<<<JSON_END>>>");
            if (standalone) {{
                ModelUtil.clear();
                System.exit(0);
            }}
        }} catch (Throwable t) {{
            StringWriter sw = new StringWriter();
            t.printStackTrace(new PrintWriter(sw));
            System.out.println("<<<JSON_START>>>{{\\"status\\":\\"ERROR\\",\\"error_code\\":\\"SOLVER_FAILED\\",\\"message\\":" + jsonEscape(String.valueOf(t.getMessage())) + ",\\"details\\":" + jsonEscape(sw.toString()) + "}}<<<JSON_END>>>");
            if (standalone) {{
                System.exit(1);
            }}
        }}
    }}
}}
"""


def _build_standalone_java_cmd(
    root: Path,
    work: Path,
    src_arg: str,
    out_arg: str,
    *,
    is_graphics: bool,
) -> tuple[list[str], Path | None, dict[str, str], dict[str, str]]:
    encoded = [
        base64.b64encode(val.encode("utf-8")).decode("ascii")
        for val in (src_arg, out_arg, "standalone", str(root.absolute()))
    ]
    return _bridge.build_standalone_java_cmd(
        root,
        work,
        "DynamicSnippetExecutor",
        encoded,
        is_graphics=is_graphics,
    )


def execute_java(
    java_snippet: str,
    *,
    source_model: Path | str | None = None,
    output_model: Path | str | None = None,
    is_graphics: bool = False,
    standalone: bool = False,
    allow_overwrite: bool = False,
    timeout_sec: float | None = 300.0,
    lock_dir: Path | str | None = None,
    root: Path | None = None,
    process_runner: Callable[..., Any] | None = None,
    compile_process_runner: Callable[..., Any] | None = None,
) -> dict[str, Any]:
    """Compile and run a Java 7 COMSOL 5.5 snippet in an isolated JVM with CoW + staging safety."""
    if not isinstance(java_snippet, str) or not java_snippet.strip():
        raise InvalidParameterError("java_snippet cannot be empty")
    if _SYSTEM_EXIT_RE.search(java_snippet) or "System.exit" in java_snippet:
        raise InvalidParameterError(
            "java_snippet must not call System.exit (comsolbatch/standalone manages JVM lifecycle)"
        )

    src_path: Path | None = Path(source_model) if source_model is not None else None
    out_path: Path | None = Path(output_model) if output_model is not None else None

    hash_before: str | None = None
    if src_path is not None:
        if not src_path.is_file():
            raise ModelNotFoundError(f"Source model file does not exist: {src_path}")
        hash_before = _bridge.compute_file_hash(src_path)

    if out_path is not None:
        if out_path.is_symlink():
            raise ModelValidationError(f"Refusing to write to symbolic link: {out_path}")
        if out_path.suffix.lower() != ".mph":
            raise ModelValidationError(
                f"Output model must have .mph extension: got {out_path.suffix!r}"
            )
        if src_path is not None and (
            src_path.resolve() == out_path.resolve()
            or (out_path.exists() and src_path.samefile(out_path))
        ):
            raise ModelValidationError(
                "Refusing to overwrite source model: source and output paths are identical"
            )
        if out_path.exists() and not allow_overwrite:
            raise FileExistsError(
                f"Destination output file already exists and overwrite is forbidden: {out_path}"
            )

    root = root or _bridge.find_comsol55_root()
    arch = "win64" if sys.platform == "win32" else "glnxa64"
    java_exe = root / "java" / arch / "jre" / "bin" / ("java.exe" if sys.platform == "win32" else "java")
    comsolbatch = _bridge.get_comsol_bin_dir(root) / (
        "comsolbatch.exe" if sys.platform == "win32" else "comsolbatch"
    )
    launch_reason = (
        None if (is_graphics or standalone) else _bridge._standalone_preference(root, process_runner)
    )
    use_standalone = bool(is_graphics or standalone or launch_reason)
    if not use_standalone and not comsolbatch.is_file():
        raise ComsolConnectionError(f"comsolbatch executable not found at {comsolbatch}")
    if use_standalone and not java_exe.is_file():
        raise ComsolConnectionError(f"Bundled COMSOL 5.5 java not found at {java_exe}")

    run_process = subprocess.run if process_runner is None else process_runner
    compile_runner = compile_process_runner if compile_process_runner is not None else process_runner
    needs_lock = out_path is not None or _java_may_run_solver(java_snippet) or is_graphics
    resolved_lock_dir = _resolve_lock_dir(out_path, lock_dir)

    staging_path: Path | None = None
    stage_id: str | None = None
    if out_path is not None:
        out_path.parent.mkdir(parents=True, exist_ok=True)
        staging_dir = out_path.parent / ".staging"
        staging_dir.mkdir(parents=True, exist_ok=True)
        stage_id = uuid.uuid4().hex[:12]
        staging_path = staging_dir / f"stage_{stage_id}_{out_path.name}"

    configured_root = root
    with (
        _bridge.launcher_root(configured_root) as root,
        _bridge._java_workdir("c55_execjava_") as work,
    ):
        if root != configured_root:
            java_exe = root / java_exe.relative_to(configured_root)
            comsolbatch = root / comsolbatch.relative_to(configured_root)
        java_file = work / "DynamicSnippetExecutor.java"
        java_file.write_text(
            _render_dynamic_executor_java(java_snippet, is_graphics=is_graphics),
            encoding="utf-8",
        )
        try:
            _bridge.compile_java_sources(
                root,
                [java_file],
                work,
                required_classes=[work / "DynamicSnippetExecutor.class"],
                process_runner=compile_runner,
                timeout_sec=timeout_sec,
            )
        except subprocess.TimeoutExpired as exc:
            raise ComsolConnectionError(
                f"[TIMEOUT_EXCEEDED] Java compilation timed out after {timeout_sec}s",
                details=str(exc),
            ) from exc
        except ComsolConnectionError as exc:
            raise InvalidParameterError(
                "DynamicSnippetExecutor.java compilation failed",
                details=exc.message,
            ) from exc

        src_arg = str(src_path.resolve()) if src_path is not None else "-"
        out_arg = str(staging_path.resolve()) if staging_path is not None else "-"

        isolated_preferences: Path | None = None
        preference_seed_hashes: dict[str, str] = {}
        standalone_run_env: dict[str, str] | None = None
        if use_standalone:
            exec_cmd, isolated_preferences, preference_seed_hashes, standalone_run_env = (
                _build_standalone_java_cmd(
                    root,
                    work,
                    src_arg,
                    out_arg,
                    is_graphics=is_graphics,
                )
            )
            launch_mode = "standalone_java_api"
        else:
            batch_src_arg = _bridge.to_safe_path(src_path.resolve()) if src_path is not None else "-"
            batch_out_arg = (
                _bridge.to_safe_path(staging_path.resolve()) if staging_path is not None else "-"
            )
            exec_cmd = [
                str(comsolbatch),
                "-nosave",
                "-classpathadd",
                _bridge.to_safe_path(work),
                *_bridge.extra_comsolbatch_args(),
                "-inputfile",
                str(work / "DynamicSnippetExecutor.class"),
                batch_src_arg,
                batch_out_arg,
                "batch",
            ]
            launch_mode = "comsolbatch"

        with contextlib.ExitStack() as stack:
            if staging_path is not None and stage_id is not None:
                stack.enter_context(task_staging_session(staging_path, stage_id))
            if needs_lock:
                stack.enter_context(_bridge.comsol_solver_lock(lock_dir=resolved_lock_dir))

            run_kwargs: dict[str, Any] = {
                "cwd": str(work),
                "capture_output": True,
                "text": True,
                "encoding": "utf-8",
                "errors": "replace",
                "check": False,
            }
            if timeout_sec is not None:
                run_kwargs["timeout"] = timeout_sec

            try:
                if use_standalone:
                    if standalone_run_env is not None:
                        run_kwargs["env"] = standalone_run_env
                    proc = run_process(exec_cmd, **run_kwargs)
                else:
                    with _bridge._native_temp_options() as opts:
                        proc = run_process(exec_cmd, **run_kwargs, **opts)
            except subprocess.TimeoutExpired as exc:
                if staging_path is not None and out_path is not None and stage_id is not None:
                    quarantine_staging_file(staging_path, out_path, stage_id, reason="failed")
                raise SolverFailedError(
                    f"[TIMEOUT_EXCEEDED] execute_java timed out after {timeout_sec}s",
                    details=str(exc),
                ) from exc
            except Exception:
                if staging_path is not None and out_path is not None and stage_id is not None:
                    quarantine_staging_file(staging_path, out_path, stage_id, reason="failed")
                raise

            def _extract_json(stdout_text: str) -> dict[str, Any] | None:
                start_tag = "<<<JSON_START>>>"
                end_tag = "<<<JSON_END>>>"
                if start_tag in stdout_text and end_tag in stdout_text:
                    raw_json = stdout_text.split(start_tag, 1)[1].split(end_tag, 1)[0].strip()
                    try:
                        parsed = json.loads(raw_json)
                        if isinstance(parsed, dict):
                            return parsed
                    except json.JSONDecodeError as exc:
                        if staging_path is not None and out_path is not None and stage_id is not None:
                            quarantine_staging_file(staging_path, out_path, stage_id, reason="failed")
                        raise ComsolConnectionError(
                            f"Failed to decode JSON from DynamicSnippetExecutor: {exc}"
                        ) from exc
                return None

            stdout = proc.stdout or ""
            data = _extract_json(stdout)
            startup_failure = (
                None if use_standalone else _bridge._batch_startup_failure(proc, data)
            )
            if startup_failure is not None and not _bridge._native_required() and java_exe.is_file():
                fallback_cmd, _, _, fallback_env = _build_standalone_java_cmd(
                    root,
                    work,
                    src_arg,
                    out_arg,
                    is_graphics=False,
                )
                try:
                    fb_kwargs = {**run_kwargs, "env": fallback_env}
                    proc = run_process(fallback_cmd, **fb_kwargs)
                    launch_mode = "standalone_java_api"
                    stdout = proc.stdout or ""
                    data = _extract_json(stdout)
                except subprocess.TimeoutExpired as exc:
                    if staging_path is not None and out_path is not None and stage_id is not None:
                        quarantine_staging_file(staging_path, out_path, stage_id, reason="failed")
                    raise SolverFailedError(
                        f"[TIMEOUT_EXCEEDED] execute_java timed out after {timeout_sec}s",
                        details=str(exc),
                    ) from exc

            if src_path is not None and hash_before is not None:
                hash_after = _bridge.compute_file_hash(src_path)
                if hash_after != hash_before:
                    if staging_path is not None and out_path is not None and stage_id is not None:
                        quarantine_staging_file(staging_path, out_path, stage_id, reason="failed")
                    raise ModelValidationError(
                        f"Safety violation: source model modified during execute_java "
                        f"({hash_before} -> {hash_after})"
                    )

            if data and data.get("status") != "SUCCESS":
                if staging_path is not None and out_path is not None and stage_id is not None:
                    quarantine_staging_file(staging_path, out_path, stage_id, reason="failed")
                raise map_error(
                    str(data.get("error_code", "SOLVER_FAILED")),
                    str(data.get("message", "execute_java failed")),
                    str(data.get("details", "")),
                )

            if proc.returncode != 0 or not data or data.get("status") != "SUCCESS":
                if staging_path is not None and out_path is not None and stage_id is not None:
                    quarantine_staging_file(staging_path, out_path, stage_id, reason="failed")
                raise SolverFailedError(
                    f"DynamicSnippetExecutor failed with exit code {proc.returncode}",
                    details=f"STDOUT:\n{stdout}\nSTDERR:\n{proc.stderr}",
                )

            if is_graphics:
                renderer_values = re.findall(
                    r"^COMSOL_GRAPHICS_RENDERER_READBACK=([^\r\n]+)\r?$", stdout, re.MULTILINE
                )
                if renderer_values != ["sw"]:
                    if staging_path is not None and out_path is not None and stage_id is not None:
                        quarantine_staging_file(staging_path, out_path, stage_id, reason="failed")
                    raise ComsolConnectionError(
                        "Isolated graphics snippet execution lacks verified software-renderer readback"
                    )
                pref_dirs = re.findall(
                    r"^COMSOL_GRAPHICS_PREFSDIR_READBACK=([^\r\n]+)\r?$", stdout, re.MULTILINE
                )
                try:
                    actual_dir = base64.b64decode(pref_dirs[0], validate=True).decode("utf-8")
                except (IndexError, ValueError, UnicodeDecodeError) as exc:
                    if staging_path is not None and out_path is not None and stage_id is not None:
                        quarantine_staging_file(staging_path, out_path, stage_id, reason="failed")
                    raise ComsolConnectionError(
                        "Isolated graphics snippet execution lacks preference-directory readback"
                    ) from exc
                if len(pref_dirs) != 1 or actual_dir != str(isolated_preferences):
                    if staging_path is not None and out_path is not None and stage_id is not None:
                        quarantine_staging_file(staging_path, out_path, stage_id, reason="failed")
                    raise ComsolConnectionError(
                        "Isolated graphics preference directory mismatch"
                    )
                data["graphics_renderer"] = {
                    "source": "ModelUtil.getPreference",
                    "preference": "graphics.rendering.3drend",
                    "value": renderer_values[0],
                    "scope": "export_process_only",
                    "preferences_directory": actual_dir,
                    "seed_preferences_sha256": preference_seed_hashes,
                }

            if staging_path is not None and out_path is not None and stage_id is not None:
                try:
                    publish_staging_file(
                        staging_path=staging_path,
                        output_path=out_path,
                        stage_id=stage_id,
                        allow_overwrite=allow_overwrite,
                    )
                except Exception:
                    quarantine_staging_file(staging_path, out_path, stage_id, reason="failed")
                    raise
                data["output_model"] = str(out_path.resolve())
                data["output_sha256"] = _bridge.compute_file_hash(out_path)
            else:
                data["output_model"] = None
                data["output_sha256"] = None

            if src_path is not None and hash_before is not None:
                data["source_model"] = str(src_path.resolve())
                data["source_sha256"] = hash_before

            data["launch_mode"] = launch_mode
            data["log"] = stdout
            _bridge.record_launcher_root(data, configured_root, root)
            return data


__all__ = [
    "_RAW_WIRE_LIST_KEYS",
    "_is_raw_wire_workflow",
    "_java_may_run_solver",
    "_render_dynamic_executor_java",
    "_validate_55_inspect_target",
    "_validate_55_workflow_payload",
    "apply_advanced_apis",
    "apply_coord_systems",
    "apply_definitions",
    "apply_geometry",
    "apply_material",
    "apply_mesh",
    "apply_physics",
    "apply_postprocess",
    "check_preconditions",
    "create_and_run_study",
    "create_model",
    "evaluate_results",
    "execute_java",
    "export_image",
    "export_to_java",
    "get_api_manifest",
    "inspect_interface",
    "inspect_node",
    "manage_nodes",
    "manage_study_solver",
    "run_workflow",
    "set_parameters",
    "shutil",
]
