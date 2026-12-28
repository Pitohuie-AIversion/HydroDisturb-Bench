"""Read-only COMSOL checks for the requested solve plan. No mesh build or solver run."""

from __future__ import annotations

import json
import re
from pathlib import Path

from ..comsol_java.errors import ModelValidationError
from ..comsol_toolbox.toolbox import execute_java
from . import bdf_tolerance, fixed_bdf, restart_variables, solver_backend
from .quality import spatial_dimension

_INSPECT = """
{
    List<String> faults=new ArrayList<>(), notes=new ArrayList<>();
    String[] requestedStudies=HD_STUDIES;
    String targetSolver=HD_SOLVER;
    String stepKind=HD_KIND;
    boolean inspectPhysics=HD_PHYSICS;
    HD_DIRECTCHECK
    for (String s:requestedStudies) {
        if (!Arrays.asList(model.study().tags()).contains(s)) {
            faults.add("missing_study/"+s);
            continue;
        }
        var study=model.study(s);
        boolean active=false;
        for (String t:study.feature().tags()) active |= study.feature(t).isActive();
        if (!active) faults.add("no_active_study_step/"+s);
    }
    if (!targetSolver.isEmpty()) {
        if (!Arrays.asList(model.sol().tags()).contains(targetSolver)) {
            faults.add("missing_solver/"+targetSolver);
        } else {
            var seq=model.sol(targetSolver);
            int vars=0, steps=0, active=0;
            for (String t:seq.feature().tags()) {
                var node=seq.feature(t);
                if (!node.isActive()) continue;
                active++;
                String kind=node.getType();
                if (kind.equals("Variables")) {
                    vars++;
                    HD_VARCHECK
                }
                if (stepKind.isEmpty()) continue;
                if (kind.equals("Parametric")) faults.add("segmented_sweep/"+t);
                if (kind.equals("Time") || kind.equals("Stationary")) {
                    steps++;
                    if (!kind.equals(stepKind)) faults.add("unexpected_solver_step/"+t);
                    if (kind.equals(stepKind) && kind.equals("Stationary")) {
                        int groups=0, activeSteps=0;
                        for (String child:node.feature().tags()) {
                            var group=node.feature(child);
                            if (!group.isActive() || !"Segregated".equals(group.getType())) continue;
                            groups++;
                            for (String part:group.feature().tags()) {
                                var sub=group.feature(part);
                                if (sub.isActive() && "SegregatedStep".equals(sub.getType())) activeSteps++;
                            }
                        }
                        if (groups!=1) faults.add("expected_one_active_segregated/"+t+"/"+groups);
                        else if (activeSteps==0) faults.add("no_active_segregated_step/"+t);
                    }
                    if (HD_REPLAYSTOP && kind.equals("Time")) {
                        for (String child:node.feature().tags()) {
                            var feature=node.feature(child);
                            if (feature.isActive() && "StopCondition".equals(feature.getType()))
                                faults.add("replay_stop_condition/"+t+"/"+child);
                        }
                    }
                    if (kind.equals("Time") && HD_FREE) {
                        if (!"implicit".equals(node.getString("odesolvertype")) ||
                            !"bdf".equals(node.getString("timemethod")) ||
                            !HD_MODE.equals(node.getString("tstepsbdf")) ||
                            !"tlist".equals(node.getString("tout")) ||
                            !"s".equals(node.getString("tunit"))) faults.add("incompatible_time_solver/"+t);
                        if (HD_AUTO && (!"off".equals(node.getString("initialstepbdfactive")) ||
                            !"auto".equals(node.getString("maxstepconstraintbdf"))))
                            faults.add("manual_bdf_limits/"+t);
                        HD_FIXEDCHECK
                        HD_TOLCHECK
                    }
                }
            }
            if (active==0) faults.add("empty_solver/"+targetSolver);
            if (!stepKind.isEmpty() && (vars!=1 || steps!=1)) faults.add("ambiguous_solver_sequence/"+targetSolver);
        }
    }
    int meshes=0, validMeshes=0, physics=0, selections=0, materials=0;
    for (String tag:model.component().tags()) {
        var c=model.component(tag);
        if (c.geom().tags().length==0) notes.add("no_geometry/"+tag);
        if (c.mesh().tags().length==0) notes.add("no_mesh/"+tag);
        for (String m:c.mesh().tags()) {
            meshes++;
            try {
                var mesh=c.mesh(m);
                if (mesh.isComplete() && mesh.getNumElem()>0) validMeshes++;
                else notes.add("mesh_not_built/"+tag+"/"+m);
            } catch(RuntimeException ex) {notes.add("mesh_unknown/"+tag+"/"+m);}
        }
        materials+=c.material().tags().length;
        if (!inspectPhysics) continue;
        if (c.material().tags().length==0) notes.add("no_component_material/"+tag);
        for (String pt:c.physics().tags()) {
            var ph=c.physics(pt);
            if (!ph.isActive()) continue;
            physics++;
            if (HD_RESTART && "LaminarFlow".equals(ph.getType())) {
                try {
                    var stabilization=ph.prop("ConsistentStabilization");
                    String dynamic=stabilization.getString("useDynamicSubgridTimescale");
                    if ("1".equals(dynamic) || "on".equals(dynamic) || "true".equals(dynamic))
                        notes.add("dynamic_subgrid_restart_risk/"+tag+"/"+pt);
                } catch (RuntimeException ex) {notes.add("subgrid_setting_unknown/"+tag+"/"+pt);}
            }
            Map<Integer,String> owners=new HashMap<>();
            for (String ft:ph.feature().tags()) {
                var z=ph.feature(ft);
                if (!z.isActive()) continue;
                String type=z.getType();
                if (!Arrays.asList("InletBoundary","OutletBoundary","WallBC").contains(type)) continue;
                String id=tag+"/"+pt+"/"+ft;
                try {
                    int[] entities=z.selection().entities();
                    selections++;
                    if (entities.length==0) {
                        if (type.equals("WallBC")) notes.add("empty_wall/"+id);
                        else faults.add("empty_boundary/"+id);
                    }
                    for (int entity:entities) {
                        String other=owners.putIfAbsent(entity,ft);
                        if (other!=null && !other.equals(ft)) {
                            faults.add("overlapping_boundaries/"+id+"/"+other+"/"+entity);
                            break;
                        }
                    }
                } catch(RuntimeException ex) {faults.add("unreadable_boundary/"+id);}
            }
        }
    }
    if (inspectPhysics && physics==0) notes.add("no_active_component_physics");
    String[][] named=HD_SELECTIONS;
    for (String[] pair:named) {
        String id=pair[0]+"/"+pair[1];
        try {
            var component=model.component(pair[0]);
            var namedSelection=component.selection(pair[1]);
            if (component.geom().tags().length!=1) faults.add("ambiguous_metric_geometry/"+id);
            if (!Arrays.equals(namedSelection.dimension(),new int[]{Integer.parseInt(pair[2])}))
                faults.add("wrong_metric_dimension/"+id+"/"+pair[2]);
            if (namedSelection.entities().length==0) faults.add("empty_metric_selection/"+id);
        } catch(RuntimeException ex) {faults.add("missing_metric_selection/"+id);}
    }
    System.out.println("HYDRO_MODEL="+model.component().tags().length+" "+meshes+" "+validMeshes+
        " "+materials+" "+physics+" "+selections+" "+faults.size()+" "+notes.size());
    for (String f:faults.subList(0,Math.min(20,faults.size()))) System.out.println("HYDRO_FAULT="+f);
    for (String w:notes.subList(0,Math.min(20,notes.size()))) System.out.println("HYDRO_NOTE="+w);
    System.out.println("HYDRO_MODEL_END");
}
"""


def _tag(value: str) -> str:
    if not re.fullmatch(r"[A-Za-z][A-Za-z0-9_]*", value):
        raise ValueError("Invalid COMSOL tag in model check")
    return json.dumps(value)


def snippet(plan: list[dict], mode: str, checks: list[dict], *, require_direct: bool = False) -> str:
    final = plan[-1]
    studies = ",".join(_tag(s["study"]) for s in plan if "study" in s)
    solver = _tag(final["solver"]) if "solver" in final else '""'
    kind = "Time" if "times" in final else "Stationary" if "iterations" in final else ""
    first = next((s for s in plan if "times" in s), {})
    fixed = "bdf_fixed_step_s" in first
    manual_variables = any(
        restart_variables.KEY in choice for stage in plan for choice in stage.get("restart_choices", [])
    )
    # Free replay adds its own stop only to non-final prefixes. A resume may
    # have just the full-length solve left, even in a multi-stage job.
    replay_stop = not fixed and any(s.get("transient_mode") == "replay" for s in plan[:-1])
    auto = (fixed or "max_step_s" in first) and (not first.get("seed") or first.get("require_auto_steps"))
    free = fixed or "max_step_s" in first or first.get("transient_mode") == "replay" or any(
        k in first for k in bdf_tolerance.KEYS
    )
    tolerance = ""
    if bdf_tolerance.KEY in first:
        tolerance = 'if (!node.hasProperty("rtol")) faults.add("missing_bdf_rtol/"+t);'
        if first.get("seed"):
            tolerance += (
                "try {" + bdf_tolerance.check(first)
                + '} catch (RuntimeException ex) {faults.add("bdf_rtol_mismatch/"+t);}'
            )
    selections = sorted(
        {
            (_tag(item["component"]), _tag(item[field]), str(spatial_dimension(item["method"])))
            for item in checks
            for field in ("selection", "reference_selection")
            if field in item
        }
    )
    replacements = {
        "HD_STUDIES": "{" + studies + "}",
        "HD_SOLVER": solver,
        "HD_KIND": json.dumps(kind),
        "HD_PHYSICS": str(mode == "physics").lower(),
        "HD_DIRECTCHECK": (
            solver_backend.MODEL_CHECK if require_direct or final.get("solver_backend") == "cudss" else ""
        ),
        "HD_FREE": str(free).lower(),
        "HD_VARCHECK": restart_variables.MODEL_CHECK if manual_variables else "",
        "HD_TOLCHECK": tolerance + bdf_tolerance.segregated(first, inspect=True),
        "HD_REPLAYSTOP": str(replay_stop).lower(),
        "HD_MODE": json.dumps("manual" if fixed and first.get("seed") else "free"),
        "HD_AUTO": str(bool(auto)).lower(),
        "HD_RESTART": str(any(s.get("seed") and "times" in s for s in plan)).lower(),
        "HD_FIXEDCHECK": (
            "try {" + fixed_bdf.settings(first, check_only=True)
            + '} catch (RuntimeException ex) {faults.add("fixed_bdf_mismatch/"+t);}'
            if fixed and first.get("seed") else ""
        ),
        "HD_SELECTIONS": "{" + ",".join(f'{{{c},{s},"{dim}"}}' for c, s, dim in selections) + "}",
    }
    return re.sub(r"HD_[A-Z]+", lambda m: replacements[m[0]], _INSPECT)


def inspect(
    report: dict,
    source: Path,
    digest: str,
    plan: list[dict],
    mode: str,
    checks: list[dict],
    timeout: float | None,
    *,
    require_direct: bool = False,
) -> None:
    """Run only after resource admission. Check the same bytes the worker will load."""
    if mode == "off":
        return
    if not report["ready"]:
        report["model"] = {"mode": mode, "outcome": "not_checked"}
        return
    result = execute_java(
        snippet(plan, mode, checks, require_direct=require_direct),
        source_model=source,
        standalone=True,
        timeout_sec=timeout if timeout is not None else 120,
    )
    if result.get("source_sha256") != digest:
        raise ModelValidationError("Source changed during model inspection")
    lines = result.get("log", "").splitlines()
    headers = [s.removeprefix("HYDRO_MODEL=") for s in lines if s.startswith("HYDRO_MODEL=")]
    faults = [s.removeprefix("HYDRO_FAULT=") for s in lines if s.startswith("HYDRO_FAULT=")]
    notes = [s.removeprefix("HYDRO_NOTE=") for s in lines if s.startswith("HYDRO_NOTE=")]
    keys = (
        "components",
        "meshes",
        "built_meshes",
        "materials",
        "active_physics",
        "boundary_selections",
        "errors",
        "warnings",
    )
    if (
        len(headers) != 1
        or not re.fullmatch(r"[0-9]+( [0-9]+){7}", headers[0])
        or lines.count("HYDRO_MODEL_END") != 1
    ):
        raise ModelValidationError("Missing or malformed COMSOL model check readback")
    counts = dict(zip(keys, map(int, headers[0].split()), strict=True))
    if len(faults) != min(counts["errors"], 20) or len(notes) != min(counts["warnings"], 20):
        raise ModelValidationError("Incomplete COMSOL model check readback")
    if mode != "physics":
        del counts["active_physics"], counts["boundary_selections"]
    if require_direct or plan[-1].get("solver_backend") == "cudss":
        routes = solver_backend.route_report(result.get("log", ""))
        report["solver_backend_routes"] = routes
        direct = [s for s in lines if s.startswith("HYDRO_DIRECT=")]
        if direct not in (["HYDRO_DIRECT=true"], ["HYDRO_DIRECT=false"]):
            raise ModelValidationError("Missing or ambiguous Direct solver check")
        if routes["unresolved"] or not routes["direct"] or direct == ["HYDRO_DIRECT=false"]:
            reason = "unresolved_linear_solver" if routes["unresolved"] else "no_selected_direct_solver"
            report["solver_backend_reason"] = reason
            if report["solver_backend"] == "auto":
                report["solver_backend_selected"] = "cpu"
                notes.append("solver_backend_auto_fallback:" + reason)
                counts["warnings"] += 1
            else:
                report["solver_backend_selected"] = None
                faults.append(reason)
                counts["errors"] += 1
        elif routes["iterative"] and plan[-1].get("solver_backend") == "cudss":
            notes.append("mixed_linear_solvers:cudss_direct_only")
            counts["warnings"] += 1
    report["model"] = dict(
        mode=mode,
        outcome="rejected" if faults else "checked",
        source_sha256=digest,
        counts=counts,
        errors=faults,
        warnings=notes,
    )
    report["blockers"].extend(faults)
    report["warnings"].extend(notes)
    if faults:
        report["ready"] = False
