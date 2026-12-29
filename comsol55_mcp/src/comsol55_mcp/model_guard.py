"""Read-only COMSOL 5.5 checks for the requested solve plan. No mesh build or solver run."""

from __future__ import annotations

import json
import re
from pathlib import Path

from .errors import ModelValidationError
from .quality import spatial_dimension
from .toolbox import execute_java

# Strict Java 7 source syntax (-1.7) without var, lambdas, or Selection.entities().
_INSPECT = """
{
    List<String> faults = new ArrayList<String>(), notes = new ArrayList<String>();
    String[] requestedStudies = C55_STUDIES;
    String targetSolver = C55_SOLVER;
    String stepKind = C55_KIND;
    boolean inspectPhysics = C55_PHYSICS;
    for (int si = 0; si < requestedStudies.length; si++) {
        String s = requestedStudies[si];
        if (!Arrays.asList(model.study().tags()).contains(s)) {
            faults.add("missing_study/" + s);
            continue;
        }
        Study study = model.study(s);
        boolean active = false;
        String[] sftags = study.feature().tags();
        for (int ti = 0; ti < sftags.length; ti++) {
            active |= study.feature(sftags[ti]).isActive();
        }
        if (!active) faults.add("no_active_study_step/" + s);
    }
    if (!targetSolver.isEmpty()) {
        if (!Arrays.asList(model.sol().tags()).contains(targetSolver)) {
            faults.add("missing_solver/" + targetSolver);
        } else {
            SolverSequence seq = model.sol(targetSolver);
            int vars = 0, steps = 0, active = 0;
            String[] ftags = seq.feature().tags();
            for (int fi = 0; fi < ftags.length; fi++) {
                String t = ftags[fi];
                SolverFeature node = seq.feature(t);
                if (!node.isActive()) continue;
                active++;
                String kind = node.getType();
                if (kind.equals("Variables")) vars++;
                if (stepKind.isEmpty()) continue;
                if (kind.equals("Parametric")) faults.add("segmented_sweep/" + t);
                if (kind.equals("Time") || kind.equals("Stationary")) {
                    steps++;
                    if (!kind.equals(stepKind)) faults.add("unexpected_solver_step/" + t);
                    if (kind.equals("Time") && C55_FREE) {
                        if (!"implicit".equals(node.getString("odesolvertype")) ||
                            !"bdf".equals(node.getString("timemethod")) ||
                            !"free".equals(node.getString("tstepsbdf")) ||
                            !"tlist".equals(node.getString("tout")) ||
                            !"s".equals(node.getString("tunit"))) faults.add("incompatible_time_solver/" + t);
                        if (C55_AUTO && (!"off".equals(node.getString("initialstepbdfactive")) ||
                            !"auto".equals(node.getString("maxstepconstraintbdf"))))
                            faults.add("manual_bdf_limits/" + t);
                    }
                }
            }
            if (active == 0) faults.add("empty_solver/" + targetSolver);
            if (!stepKind.isEmpty() && (vars != 1 || steps != 1)) faults.add("ambiguous_solver_sequence/" + targetSolver);
        }
    }
    int meshes = 0, validMeshes = 0, physics = 0, selections = 0, materials = 0;
    String[] ctags = model.component().tags();
    for (int ci = 0; ci < ctags.length; ci++) {
        String tag = ctags[ci];
        ModelNode c = model.component(tag);
        if (c.geom().tags().length == 0) notes.add("no_geometry/" + tag);
        if (c.mesh().tags().length == 0) notes.add("no_mesh/" + tag);
        String[] mtags = c.mesh().tags();
        for (int mi = 0; mi < mtags.length; mi++) {
            String m = mtags[mi];
            meshes++;
            try {
                MeshSequence mesh = c.mesh(m);
                if (mesh.isComplete() && mesh.getNumElem() > 0) validMeshes++;
                else notes.add("mesh_not_built/" + tag + "/" + m);
            } catch (RuntimeException ex) { notes.add("mesh_unknown/" + tag + "/" + m); }
        }
        materials += c.material().tags().length;
        if (!inspectPhysics) continue;
        if (c.material().tags().length == 0) notes.add("no_component_material/" + tag);
        String[] ptags = c.physics().tags();
        for (int pi = 0; pi < ptags.length; pi++) {
            String pt = ptags[pi];
            com.comsol.model.physics.Physics ph = c.physics(pt);
            if (!ph.isActive()) continue;
            physics++;
            Map<Integer, String> owners = new HashMap<Integer, String>();
            String[] pftags = ph.feature().tags();
            for (int pfi = 0; pfi < pftags.length; pfi++) {
                String ft = pftags[pfi];
                com.comsol.model.physics.PhysicsFeature z = ph.feature(ft);
                if (!z.isActive()) continue;
                String type = z.getType();
                if (!Arrays.asList("InletBoundary", "OutletBoundary", "WallBC").contains(type)) continue;
                String id = tag + "/" + pt + "/" + ft;
                try {
                    int[] entities = readSelectionEntities(z.selection());
                    selections++;
                    if (entities.length == 0) {
                        if (type.equals("WallBC")) notes.add("empty_wall/" + id);
                        else faults.add("empty_boundary/" + id);
                    }
                    for (int ei = 0; ei < entities.length; ei++) {
                        int entity = entities[ei];
                        String other = owners.get(Integer.valueOf(entity));
                        if (other == null) {
                            owners.put(Integer.valueOf(entity), ft);
                        } else if (!other.equals(ft)) {
                            faults.add("overlapping_boundaries/" + id + "/" + other + "/" + entity);
                            break;
                        }
                    }
                } catch (RuntimeException ex) { faults.add("unreadable_boundary/" + id); }
            }
        }
    }
    if (inspectPhysics && physics == 0) notes.add("no_active_component_physics");
    String[][] named = C55_SELECTIONS;
    for (int ni = 0; ni < named.length; ni++) {
        String[] pair = named[ni];
        String id = pair[0] + "/" + pair[1];
        try {
            ModelNode component = model.component(pair[0]);
            SelectionFeature namedSelection = component.selection(pair[1]);
            if (component.geom().tags().length != 1) faults.add("ambiguous_metric_geometry/" + id);
            if (!Arrays.equals(namedSelection.dimension(), new int[]{Integer.parseInt(pair[2])}))
                faults.add("wrong_metric_dimension/" + id + "/" + pair[2]);
            if (readSelectionEntities(namedSelection).length == 0) faults.add("empty_metric_selection/" + id);
        } catch (RuntimeException ex) { faults.add("missing_metric_selection/" + id); }
    }
    System.out.println("COMSOL55_MODEL=" + model.component().tags().length + " " + meshes + " " + validMeshes +
        " " + materials + " " + physics + " " + selections + " " + faults.size() + " " + notes.size());
    for (int fi = 0; fi < Math.min(20, faults.size()); fi++) System.out.println("COMSOL55_FAULT=" + faults.get(fi));
    for (int wi = 0; wi < Math.min(20, notes.size()); wi++) System.out.println("COMSOL55_NOTE=" + notes.get(wi));
    System.out.println("COMSOL55_MODEL_END");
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
        "C55_STUDIES": "{" + studies + "}",
        "C55_SOLVER": solver,
        "C55_KIND": json.dumps(kind),
        "C55_PHYSICS": str(mode == "physics").lower(),
        "C55_FREE": str(free).lower(),
        "C55_AUTO": str(bool(auto)).lower(),
        "C55_SELECTIONS": "{" + ",".join(f'{{{c},{s},"{dim}"}}' for c, s, dim in selections) + "}",
    }
    return re.sub(r"C55_[A-Z]+", lambda m: replacements[m[0]], _INSPECT)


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
    headers = [s.removeprefix("COMSOL55_MODEL=") for s in lines if s.startswith("COMSOL55_MODEL=")]
    faults = [s.removeprefix("COMSOL55_FAULT=") for s in lines if s.startswith("COMSOL55_FAULT=")]
    notes = [s.removeprefix("COMSOL55_NOTE=") for s in lines if s.startswith("COMSOL55_NOTE=")]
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
        or lines.count("COMSOL55_MODEL_END") != 1
    ):
        raise ModelValidationError("Missing or malformed COMSOL 5.5 model check readback")
    counts = dict(zip(keys, map(int, headers[0].split()), strict=True))
    if len(faults) != min(counts["errors"], 20) or len(notes) != min(counts["warnings"], 20):
        raise ModelValidationError("Incomplete COMSOL 5.5 model check readback")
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
