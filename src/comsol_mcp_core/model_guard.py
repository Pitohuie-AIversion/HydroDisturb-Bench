"""Read-only COMSOL checks for the requested solve plan. No mesh build or solver run."""

from __future__ import annotations

import json
import re
from collections.abc import Callable
from pathlib import Path
from typing import Any

from .compatibility import PROFILE_64, ComsolVersionProfile
from .errors import ModelValidationError
from .quality import spatial_dimension

# Uses Java 7 syntax so the same inspection template compiles on COMSOL 5.5, 6.0, and 6.4.
_INSPECT = """
{
    List<String> faults = new ArrayList<String>(), notes = new ArrayList<String>();
    String[] requestedStudies = __PREFIX___STUDIES;
    String targetSolver = __PREFIX___SOLVER;
    String stepKind = __PREFIX___KIND;
    boolean inspectPhysics = __PREFIX___PHYSICS;
    for (int si = 0; si < requestedStudies.length; si++) {
        String s = requestedStudies[si];
        if (!Arrays.asList(model.study().tags()).contains(s)) {
            faults.add("missing_study/" + s);
            continue;
        }
        Study study = model.study(s);
        boolean active = false;
        String[] sfTags = study.feature().tags();
        for (int sfi = 0; sfi < sfTags.length; sfi++) {
            active |= study.feature(sfTags[sfi]).isActive();
        }
        if (!active) faults.add("no_active_study_step/" + s);
    }
    if (!targetSolver.isEmpty()) {
        if (!Arrays.asList(model.sol().tags()).contains(targetSolver)) {
            faults.add("missing_solver/" + targetSolver);
        } else {
            SolverSequence seq = model.sol(targetSolver);
            int vars = 0, steps = 0, active = 0;
            String[] fTags = seq.feature().tags();
            for (int fi = 0; fi < fTags.length; fi++) {
                String t = fTags[fi];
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
                    if (kind.equals("Time") && __PREFIX___FREE) {
                        if (!"implicit".equals(node.getString("odesolvertype")) ||
                            !"bdf".equals(node.getString("timemethod")) ||
                            !"free".equals(node.getString("tstepsbdf")) ||
                            !"tlist".equals(node.getString("tout")) ||
                            !"s".equals(node.getString("tunit"))) faults.add("incompatible_time_solver/" + t);
                        if (__PREFIX___AUTO && (!"off".equals(node.getString("initialstepbdfactive")) ||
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
    String[] compTags = model.component().tags();
    for (int ci = 0; ci < compTags.length; ci++) {
        String tag = compTags[ci];
        ModelNode c = model.component(tag);
        if (c.geom().tags().length == 0) notes.add("no_geometry/" + tag);
        if (c.mesh().tags().length == 0) notes.add("no_mesh/" + tag);
        String[] meshTags = c.mesh().tags();
        for (int mi = 0; mi < meshTags.length; mi++) {
            String m = meshTags[mi];
            meshes++;
            try {
                MeshSequence mesh = c.mesh(m);
                if (mesh.isComplete() && mesh.getNumElem() > 0) validMeshes++;
                else faults.add("incomplete_mesh/" + tag + "/" + m);
            } catch (RuntimeException ex) {
                faults.add("invalid_mesh/" + tag + "/" + m);
            }
        }
        String[] matTags = c.material().tags();
        for (int mai = 0; mai < matTags.length; mai++) {
            if (c.material(matTags[mai]).isActive()) materials++;
        }
        if (inspectPhysics) {
            String[] physTags = c.physics().tags();
            for (int pi = 0; pi < physTags.length; pi++) {
                String p = physTags[pi];
                Physics pf = c.physics(p);
                if (!pf.isActive()) continue;
                physics++;
                int[] dim = pf.selection().dimension();
                if (dim.length == 0 || __PHYS_SEL_EMPTY__)
                    faults.add("empty_physics_selection/" + tag + "/" + p);
                String[] pfTags = pf.feature().tags();
                for (int pfi = 0; pfi < pfTags.length; pfi++) {
                    String b = pfTags[pfi];
                    PhysicsFeature sub = pf.feature(b);
                    if (!sub.isActive()) continue;
                    String type = sub.getType();
                    if ("InitialValues".equals(type) || "Wall".equals(type) || "WallBC".equals(type)) continue;
                    int[] bdim = sub.selection().dimension();
                    if (bdim.length > 0 && bdim[0] == Math.max(0, c.sdim() - 1)) {
                        selections++;
                        if (__SUB_SEL_EMPTY__)
                            faults.add("empty_boundary_selection/" + tag + "/" + p + "/" + b);
                    }
                }
            }
        }
    }
    if (inspectPhysics && physics == 0) notes.add("no_active_component_physics");
    String[][] named = __PREFIX___SELECTIONS;
    for (int ni = 0; ni < named.length; ni++) {
        String[] item = named[ni];
        try {
            if (!Arrays.asList(model.component().tags()).contains(item[0]) ||
                    !Arrays.asList(model.component(item[0]).selection().tags()).contains(item[1])) {
                faults.add("missing_selection/" + item[0] + "/" + item[1]);
                continue;
            }
            SelectionFeature selected = model.component(item[0]).selection(item[1]);
            int[] dim = {Integer.parseInt(item[2])};
            if (!Arrays.equals(dim, selected.dimension()) || __NAMED_SEL_EMPTY__)
                faults.add("invalid_quality_selection/" + item[0] + "/" + item[1]);
        } catch (RuntimeException ex) {
            faults.add("invalid_quality_selection/" + item[0] + "/" + item[1]);
        }
    }
    System.out.println("__LOG_PREFIX___MODEL=" + model.component().tags().length + " " + meshes + " " + validMeshes +
        " " + materials + " " + physics + " " + selections + " " + faults.size() + " " + notes.size());
    for (int fi = 0; fi < Math.min(20, faults.size()); fi++) System.out.println("__LOG_PREFIX___FAULT=" + faults.get(fi));
    for (int wi = 0; wi < Math.min(20, notes.size()); wi++) System.out.println("__LOG_PREFIX___NOTE=" + notes.get(wi));
    System.out.println("__LOG_PREFIX___MODEL_END");
}
"""


def _tag(value: str) -> str:
    if not re.fullmatch(r"[A-Za-z][A-Za-z0-9_]*", value):
        raise ValueError("Invalid COMSOL tag in model check")
    return json.dumps(value)


def snippet(
    plan: list[dict[str, Any]],
    mode: str,
    checks: list[dict[str, Any]],
    *,
    profile: ComsolVersionProfile = PROFILE_64,
) -> str:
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
    jm = profile.java_marker_prefix
    if profile.version in ("5.5", "6.0"):
        phys_empty = "readSelectionEntities(pf.selection()).length == 0"
        sub_empty = "readSelectionEntities(sub.selection()).length == 0"
        named_empty = "readSelectionEntities(selected).length == 0"
    else:
        phys_empty = "pf.selection().entities().length == 0"
        sub_empty = "sub.selection().entities().length == 0"
        named_empty = "selected.entities().length == 0"
    replacements = {
        f"{jm}_STUDIES": "{" + studies + "}",
        f"{jm}_SOLVER": solver,
        f"{jm}_KIND": json.dumps(kind),
        f"{jm}_PHYSICS": str(mode == "physics").lower(),
        f"{jm}_FREE": str(free).lower(),
        f"{jm}_AUTO": str(bool(auto)).lower(),
        f"{jm}_SELECTIONS": "{" + ",".join(f'{{{c},{s},"{dim}"}}' for c, s, dim in selections) + "}",
    }
    code = (
        _INSPECT.replace("__PREFIX__", jm)
        .replace("__LOG_PREFIX__", profile.log_prefix)
        .replace("__PHYS_SEL_EMPTY__", phys_empty)
        .replace("__SUB_SEL_EMPTY__", sub_empty)
        .replace("__NAMED_SEL_EMPTY__", named_empty)
    )
    return re.sub(rf"{re.escape(jm)}_[A-Z]+", lambda m: replacements[m[0]], code)


def inspect(
    report: dict[str, Any],
    source: Path,
    digest: str,
    plan: list[dict[str, Any]],
    mode: str,
    checks: list[dict[str, Any]],
    timeout: float | None,
    *,
    profile: ComsolVersionProfile = PROFILE_64,
    execute_java_fn: Callable[..., dict[str, Any]] | None = None,
) -> None:
    """Run only after resource admission. Check the same bytes the worker will load."""
    if mode == "off":
        return
    if not report["ready"]:
        report["model"] = {"mode": mode, "outcome": "not_checked"}
        return
    if execute_java_fn is None:
        from .toolbox import execute_java as execute_java_fn

    result = execute_java_fn(
        snippet(plan, mode, checks, profile=profile),
        source_model=source,
        standalone=True,
        timeout_sec=timeout if timeout is not None else 120,
    )
    if result.get("source_sha256") != digest:
        raise ModelValidationError("Source changed during model inspection")
    lines = result.get("log", "").splitlines()
    lp = profile.log_prefix
    headers = [s.removeprefix(f"{lp}_MODEL=") for s in lines if s.startswith(f"{lp}_MODEL=")]
    faults = [s.removeprefix(f"{lp}_FAULT=") for s in lines if s.startswith(f"{lp}_FAULT=")]
    notes = [s.removeprefix(f"{lp}_NOTE=") for s in lines if s.startswith(f"{lp}_NOTE=")]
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
        or lines.count(f"{lp}_MODEL_END") != 1
    ):
        raise ModelValidationError(
            f"Missing or malformed COMSOL {profile.version} model check readback"
        )
    counts = dict(zip(keys, map(int, headers[0].split()), strict=True))
    if len(faults) != min(counts["errors"], 20) or len(notes) != min(counts["warnings"], 20):
        raise ModelValidationError(f"Incomplete COMSOL {profile.version} model check readback")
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
