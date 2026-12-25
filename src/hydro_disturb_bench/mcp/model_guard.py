"""Read-only COMSOL checks for the requested solve plan. No mesh build or solver run."""

from __future__ import annotations

import json
import re
from pathlib import Path

from ..comsol_java.errors import ModelValidationError
from ..comsol_toolbox.toolbox import execute_java
from .quality import spatial_dimension

_INSPECT = """
{
    List<String> faults=new ArrayList<>(), notes=new ArrayList<>();
    String[] requestedStudies=HD_STUDIES;
    String targetSolver=HD_SOLVER;
    String stepKind=HD_KIND;
    boolean inspectPhysics=HD_PHYSICS;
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
                if (kind.equals("Variables")) vars++;
                if (stepKind.isEmpty()) continue;
                if (kind.equals("Parametric")) faults.add("segmented_sweep/"+t);
                if (kind.equals("Time") || kind.equals("Stationary")) {
                    steps++;
                    if (!kind.equals(stepKind)) faults.add("unexpected_solver_step/"+t);
                    if (kind.equals("Time") && HD_FREE) {
                        if (!"implicit".equals(node.getString("odesolvertype")) ||
                            !"bdf".equals(node.getString("timemethod")) ||
                            !"free".equals(node.getString("tstepsbdf")) ||
                            !"tlist".equals(node.getString("tout")) ||
                            !"s".equals(node.getString("tunit"))) faults.add("incompatible_time_solver/"+t);
                        if (HD_AUTO && (!"off".equals(node.getString("initialstepbdfactive")) ||
                            !"auto".equals(node.getString("maxstepconstraintbdf"))))
                            faults.add("manual_bdf_limits/"+t);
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


def snippet(plan: list[dict], mode: str, checks: list[dict]) -> str:
    final = plan[-1]
    studies = ",".join(_tag(s["study"]) for s in plan if "study" in s)
    solver = _tag(final["solver"]) if "solver" in final else '""'
    kind = "Time" if "times" in final else "Stationary" if "iterations" in final else ""
    first = next((s for s in plan if "times" in s), {})
    auto = "max_step_s" in first and (not first.get("seed") or first.get("require_auto_steps"))
    free = "max_step_s" in first or first.get("transient_mode") == "replay"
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
        "HD_FREE": str(free).lower(),
        "HD_AUTO": str(bool(auto)).lower(),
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
) -> None:
    """Run only after resource admission. Check the same bytes the worker will load."""
    if mode == "off":
        return
    if not report["ready"]:
        report["model"] = {"mode": mode, "outcome": "not_checked"}
        return
    result = execute_java(
        snippet(plan, mode, checks),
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
