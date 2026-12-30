"""Assess mesh sensitivity using accepted traces and read-only source inspections."""

from __future__ import annotations

import hashlib
import json
import re
import threading
from collections import OrderedDict
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from . import time_convergence
from .errors import ModelValidationError
from .file_transactions import compute_file_hash


@dataclass(frozen=True)
class Snapshot:
    structure_sha256: str
    sizes: dict[tuple[str, str], tuple]
    solvers: tuple[str, ...]


_cache: OrderedDict[tuple[Path, str], Snapshot] = OrderedDict()
_lock = threading.Lock()


def _snapshot(info: dict) -> Snapshot:
    if info.get("status") != "SUCCESS" or not isinstance(info["components"], list):
        raise ModelValidationError("A successful model inspection is required")
    structure = {k: info[k] for k in ("parameters", "studies", "solvers", "datasets")}
    if not isinstance(info["parameters"], dict) or not all(
        isinstance(info[k], list) for k in ("studies", "solvers", "datasets")
    ):
        raise ModelValidationError("Incomplete source model structure")
    solvers = tuple(solver["tag"] for solver in info["solvers"])
    structure["comsol_version"] = info.get("comsol_version")
    structure["components"] = []
    sizes = {}
    seen = set()
    for comp in info["components"]:
        tag = comp["tag"]
        if any(not isinstance(comp[k], list) for k in ("geometries", "physics", "materials")):
            raise ModelValidationError("Incomplete component inspection")
        if tag in seen or not isinstance(comp["meshes"], list):
            raise ModelValidationError("Ambiguous component or mesh list")
        seen.add(tag)
        meshes = []
        for mesh in comp["meshes"]:
            key = (tag, mesh["tag"])
            if key in sizes:
                raise ModelValidationError("Ambiguous mesh tag")
            sizes[key] = tuple(mesh[k] for k in ("sdim", "is_complete", "num_elem", "num_vertex"))
            meshes.append({k: v for k, v in mesh.items() if k not in ("num_elem", "num_vertex")})
        structure["components"].append(dict(comp, meshes=meshes))
    data = json.dumps(structure, sort_keys=True, separators=(",", ":"), allow_nan=False)
    return Snapshot(hashlib.sha256(data.encode()).hexdigest(), sizes, solvers)


def _remember(path: Path, digest: str, snapshot: Snapshot) -> None:
    if len(snapshot.sizes) > 256 or len(snapshot.solvers) > 256:
        return
    with _lock:
        _cache[path, digest] = snapshot
        _cache.move_to_end((path, digest))
        while len(_cache) > 24:
            _cache.popitem(last=False)


def remember_inspection(path: Path, info: dict) -> None:
    """Reuse a full inspect_model result before any response-size truncation."""
    try:
        digest = info.get("sha256")
        if isinstance(digest, str) and re.fullmatch(r"[A-F0-9]{64}", digest):
            _remember(path.absolute(), digest, _snapshot(info))
    except (
        ModelValidationError,
        ValueError,
        TypeError,
        LookupError,
        AttributeError,
        RecursionError,
        OSError,
    ):
        return


def _read(
    path: Path,
    digest: str,
    *,
    inspect_model_fn: Callable[[Path], dict[str, Any]],
) -> tuple[Snapshot, bool]:
    with _lock:
        snapshot = _cache.get((path, digest))
        if snapshot is not None:
            _cache.move_to_end((path, digest))
            return snapshot, True
    info = inspect_model_fn(path)
    if info.get("sha256") != digest:
        raise ModelValidationError("Mesh inspection does not match the solved source")
    snapshot = _snapshot(info)
    _remember(path, digest, snapshot)
    return snapshot, False


def _verify_sources(
    levels: list[time_convergence.Level],
    *,
    compute_hash_fn: Callable[[Path], str] = compute_file_hash,
) -> list[tuple[Path, str, int]]:
    sources = []
    seen = set()
    last = 0
    for level in levels:
        job = level.job
        if any(cp.get("quality_binding_version") != 2 for cp in job["checkpoints"]):
            raise ModelValidationError("Mesh comparisons require source-bound checkpoint evidence")
        dofs = job["checkpoints"][0].get("solver_dofs")
        if type(dofs) is not int or dofs <= last or any(
            type(cp.get("solver_dofs")) is not int or cp["solver_dofs"] != dofs
            for cp in job["checkpoints"]
        ):
            raise ModelValidationError(
                "Require constant solver DOFs per job, increasing from coarse to fine"
            )
        last = dofs
        path = Path(job["source_model"])
        digest = job["source_sha256"]
        if (
            digest in seen
            or not path.is_absolute()
            or path.suffix.lower() != ".mph"
            or path.is_symlink()
            or not path.is_file()
            or compute_hash_fn(path) != digest
        ):
            raise ModelValidationError("Mesh comparison needs distinct, unchanged original MPH files")
        seen.add(digest)
        sources.append((path, digest, dofs))
    return sources


def assess(
    levels: list[time_convergence.Level],
    component: str,
    mesh: str,
    limit: float,
    first_limit: float | None,
    peak_limit: float | None,
    *,
    inspect_model_fn: Callable[[Path], dict[str, Any]],
    compute_hash_fn: Callable[[Path], str] = compute_file_hash,
) -> dict:
    key = (component, mesh)
    first = levels[0]
    check = first.job["quality_checks"][first.metric]
    if check.get("component", component) != component:
        raise ModelValidationError("The selected mesh belongs to a different component than the metric")
    result = time_convergence.assess(levels, limit, first_limit, axis="mesh")
    sources = _verify_sources(levels, compute_hash_fn=compute_hash_fn)
    previous_elements = previous_vertices = 0
    expected = None
    for summary, (path, digest, dofs) in zip(result["levels"], sources, strict=True):
        snapshot, reused = _read(path, digest, inspect_model_fn=inspect_model_fn)
        if snapshot.solvers.count(result["solver_tag"]) != 1:
            raise ModelValidationError("Expected one matching solver in each source inspection")
        if key not in snapshot.sizes:
            raise ModelValidationError("Selected component or mesh not found in every source model")
        other = {k: v for k, v in snapshot.sizes.items() if k != key}
        signature = (snapshot.structure_sha256, other)
        if expected is not None and signature != expected:
            raise ModelValidationError("Model inspection differs outside the selected mesh counts")
        expected = signature
        dimension, complete, elements, vertices = snapshot.sizes[key]
        if (
            complete is not True
            or type(dimension) is not int
            or dimension not in (1, 2, 3)
            or type(elements) is not int
            or elements <= previous_elements
            or type(vertices) is not int
            or vertices < max(1, previous_vertices)
        ):
            raise ModelValidationError(
                "Require complete meshes with increasing elements and nondecreasing vertices"
            )
        previous_elements, previous_vertices = elements, vertices
        summary.update(
            source_sha256=digest,
            elements=elements,
            vertices=vertices,
            solver_dofs=dofs,
            inspection_reused=reused,
        )
    del result["source_sha256"]
    for pair in result["comparisons"]:
        if peak_limit is not None:
            fraction = pair["change_fraction_of_peak"]
            passed = pair["max_abs_change"] == 0 or (
                fraction is not None and peak_limit > 0 and fraction <= peak_limit
            )
            pair["peak_limit_met"] = passed
            pair["within_tolerance"] &= passed
    result.update(
        component_tag=component,
        mesh_tag=mesh,
        space_dimension=dimension,
        inspection_structure_sha256=snapshot.structure_sha256,
        max_change_fraction_of_peak=peak_limit,
        within_tolerance=all(p["within_tolerance"] for p in result["comparisons"][-2:]),
        comparison_basis="inspected_structure_and_solver_logs",
        physics_equivalence_verified=False,
        scope="Sampled metric sensitivity only. Confirm the selected mesh is used and geometry, materials, "
        "loads, boundary values and discretization are unchanged. Inspection omits some settings.",
    )
    return result
