"""Offline mesh comparisons using accepted jobs and synthetic source inspections."""

import base64
import hashlib
import math
from copy import deepcopy
from pathlib import Path

import pytest
from test_fixed_bdf import fixed, table
from test_mcp_reference_jobs import DROP, PRESSURE, TIMES, _solver
from test_mcp_reference_jobs import submit as _submit
from test_mcp_solver_routes import marker
from test_mcp_time_step_convergence import level as _level

from hydro_disturb_bench.mcp import (
    job_worker,
    jobs,
    mesh_convergence,
    reference_run,
    tools_workflow,
)

submit = _submit
level = _level
NAME = DROP["name"]


@pytest.fixture
def sources(tmp_path, monkeypatch):
    """Bind each job to the exact bytes of a separate simulated input model."""
    inspections = {}

    def inspect(path):
        path = Path(path)
        report = deepcopy(inspections[path])
        report.setdefault("sha256", jobs.compute_file_hash(path))
        return report

    monkeypatch.setattr(mesh_convergence, "inspect_model", inspect)

    def make(index, *, mesh=None, model=None, duplicate=None):
        path = tmp_path / f"grid-{index}.mph"
        path.write_bytes(duplicate.read_bytes() if duplicate else str(path).encode("utf8"))
        grid = dict(
            tag="grid",
            sdim=3,
            is_complete=True,
            num_elem=index * 64,
            num_vertex=index * 125,
            features=["cross", "axial"],
        )
        grid.update(mesh or {})
        component = dict(
            tag="duct",
            geometries=[dict(tag="vol", sdim=3, features=["pipe", "fin"])],
            meshes=[grid],
            physics=[dict(tag="spf", type="LaminarFlow", features=[dict(tag="inlet")])],
            materials=[dict(tag="mat1")],
        )
        inspections[path] = dict(
            status="SUCCESS",
            operation="inspect_model",
            model_path=str(path),
            comsol_version="6.4.0.429",
            parameters={"length": "1[m]"},
            components=[component],
            studies=[dict(tag="std1", features=[dict(tag="time", type="Transient")])],
            solvers=[dict(tag="sol1", features=[dict(tag="t1", type="Time")])],
            datasets=[dict(tag="dset1", solution="sol1", type="Solution")],
        )
        inspections[path].update(model or {})
        return path

    return make


@pytest.fixture
def grid(level, sources):
    def make(index, values=PRESSURE, *, mesh=None, model=None, duplicate=None, **options):
        path = sources(index, mesh=mesh, model=model, duplicate=duplicate)
        options.setdefault("dofs", 500 * index)
        return level(4, values, source_model=str(path), **options)

    return make


def _assess(ids, limit=0.0, first=None, fraction=None):
    return jobs.assess_mesh_convergence(ids, NAME, "duct", "grid", limit, first, fraction)


def _reject(result, code="MODEL_VALIDATION_FAILED"):
    assert result["status"] == "ERROR" and result["error_code"] == code, result
    assert not {"comparisons", "levels", "within_tolerance"}.intersection(result)
    job_worker.execute_java.assert_not_called()
    jobs.subprocess.Popen.assert_not_called()


def test_last_two_mesh_changes_must_pass_even_if_final_frame_is_identical(grid):
    ids = [grid(i, [0, 1, mid, 1.5, 2]) for i, mid in enumerate((0.25, 1.0, 1.25, 1.125), 1)]
    before = [jobs.read(jobs.directory(jid)) for jid in ids]
    result = _assess(ids, 0.25, 0.0, 0.125)
    assert result["status"] == "SUCCESS" and result["within_tolerance"], result
    assert result["required_final_pairs"] == 2 and result["last_change_decreased"]
    assert [c["within_tolerance"] for c in result["comparisons"]] == [False, True, True]
    assert [c["max_abs_change"] for c in result["comparisons"]] == [0.75, 0.25, 0.125]
    pair = result["comparisons"][-1]
    assert pair["worst"]["global_frame"] == 3 and pair["worst"]["time_s"] == TIMES[2]
    assert pair["worst"]["signed_change"] == -0.125 and pair["final_signed_change"] == 0
    assert pair["change_fraction_of_peak"] == 0.0625
    for i, (summary, job) in enumerate(zip(result["levels"], before, strict=True), 1):
        assert summary["job_id"] == job["job_id"]
        assert summary["source_sha256"] == job["source_sha256"]
        assert summary["elements"] == i * 64 and summary["vertices"] == i * 125
        assert summary["solver_dofs"] == i * 500
    assert not _assess(ids[:3], 0.25)["within_tolerance"]
    assert not _assess(ids, math.nextafter(0.25, 0.0))["within_tolerance"]
    assert not _assess(ids, 1.0, fraction=math.nextafter(0.125, 0.0))["within_tolerance"]
    assert [jobs.read(jobs.directory(jid)) for jid in ids] == before
    job_worker.execute_java.assert_not_called()
    jobs.subprocess.Popen.assert_not_called()


def test_peak_fraction_uses_largest_absolute_fine_value_including_negative_peaks(grid):
    ids = [grid(i, [0, 1, mid, 0.5, 0.25]) for i, mid in enumerate((-2.0, -2.0, -4.0), 1)]
    result = _assess(ids, 2.0, fraction=0.5)
    assert result["within_tolerance"], result
    assert result["comparisons"][-1]["change_fraction_of_peak"] == 0.5
    assert not _assess(ids, 2.0, fraction=0.49)["within_tolerance"]


def test_eight_levels_with_unchanged_vertex_count_and_exact_agreement(grid):
    ids = [grid(i, mesh=dict(num_vertex=250)) for i in range(1, 9)]
    report = _assess(ids, 0.0, 0.0, 0.0)
    assert report["within_tolerance"] and len(report["comparisons"]) == 7
    assert all(pair["change_fraction_of_peak"] == 0.0 for pair in report["comparisons"])
    _reject(jobs.assess_mesh_convergence(ids, NAME, "other", "grid", 0.0))


def test_zero_peak_has_no_ratio_and_requires_identical_values_for_relative_check(grid):
    zero = [0.0] * len(TIMES)
    ids = [grid(1, [0, 0.125, 0, 0, 0]), *(grid(i, zero) for i in range(2, 5))]
    assert _assess(ids[:3], 1.0)["within_tolerance"]
    result = _assess(ids, 1.0, fraction=0.5)
    assert result["within_tolerance"], result
    assert [p["change_fraction_of_peak"] for p in result["comparisons"]] == [None] * 3
    assert [p["within_tolerance"] for p in result["comparisons"]] == [False, True, True]
    assert not _assess(ids[:3], 1.0, fraction=0.5)["within_tolerance"]


def test_seam_duplicate_and_first_new_frame_have_independent_limits(grid):
    ids = [
        grid(1, checkpoint_every=2),
        grid(2, checkpoint_every=2),
        grid(3, [0, 1.03125, 1.25, 1.375, 1.625], checkpoint_every=2, seam=1.5),
    ]
    r = _assess(ids, 0.25, 0.125)
    assert r["within_tolerance"] and r["compared_frames_per_pair"] == 6 and r["unique_times"] == 5
    pair = r["comparisons"][-1]
    assert pair["worst"]["checkpoint_index"] == 2 and pair["worst"]["frame"] == 1
    assert pair["worst"]["global_frame"] == 3 and pair["max_abs_change"] == 0.25
    assert pair["first_new"]["global_frame"] == 4 and pair["max_first_new_change"] == 0.125
    assert not _assess(ids, 0.25, 0.0625)["within_tolerance"]


def test_invalid_queries_do_not_return_partial_assessments(grid):
    ids = [grid(i) for i in (1, 2, 3)]
    args = dict(
        job_ids=ids, metric_name=NAME, component_tag="duct", mesh_tag="grid", max_abs_change=0.0
    )
    bad = [
        dict(job_ids=ids[:2]),
        dict(job_ids=[*ids, ids[0]]),
        dict(job_ids=[f"{i:032x}" for i in range(9)]),
        dict(component_tag=""),
        dict(mesh_tag=" "),
        dict(metric_name="unknown"),
    ]
    for field in ("max_abs_change", "max_first_new_change", "max_change_fraction_of_peak"):
        bad.extend({field: value} for value in (True, -0.01, math.inf, math.nan, "0.1"))
    for change in bad:
        _reject(jobs.assess_mesh_convergence(**{**args, **change}), "INVALID_PARAMETER")


@pytest.mark.parametrize(
    "change",
    [
        dict(dofs=1000),
        dict(dofs=999),
        dict(bdf_steps_per_interval=8),
        dict(bdf_initial_step_s=1 / 2048),
        dict(checkpoint_every=2),
        dict(solver_backend="cudss"),
        dict(caller="different"),
        dict(time_points_s=[0.0, 0.5, 1.0, 1.75, 2.5]),
        dict(quality_checks=[dict(DROP, unit="kPa")]),
        dict(quality_checks=[dict(DROP, reference_selection="wall")]),
    ],
)
def test_mesh_refinement_cannot_change_controls_or_repeat_solver_size(grid, change):
    _reject(_assess([grid(1), grid(2), grid(3, **change)], 1.0))


@pytest.mark.parametrize(
    "change",
    [
        dict(mesh=dict(num_elem=128)),
        dict(mesh=dict(num_elem=127)),
        dict(mesh=dict(num_vertex=249)),
        dict(mesh=dict(is_complete=False)),
        dict(mesh=dict(sdim=2)),
        dict(mesh=dict(tag="missing")),
        dict(model=dict(sha256="0" * 64)),
        dict(model=dict(components=[])),
        dict(model=dict(parameters={"length": "2[m]"})),
        dict(model=dict(studies=[])),
        dict(model=dict(solvers=[dict(tag="sol1", features=[dict(tag="t1", type="Stationary")])])),
    ],
)
def test_incompatible_inspection_or_nonincreasing_mesh_is_rejected(grid, change):
    _reject(_assess([grid(1), grid(2), grid(3, **change)], 1.0))


def test_distinct_sources_are_required_even_when_the_reported_mesh_size_grows(grid, tmp_path):
    ids = [grid(1), grid(2), grid(3, duplicate=tmp_path / "grid-1.mph")]
    _reject(_assess(ids))


def test_warm_inspections_still_require_the_accepted_source_bytes(grid, monkeypatch):
    ids = [grid(i) for i in (1, 2, 3)]
    paths = [Path(jobs.read(jobs.directory(jid))["source_model"]) for jid in ids]
    calls = []
    inspect = mesh_convergence.inspect_model

    def tracked(path):
        calls.append(path)
        return inspect(path)

    monkeypatch.setattr(tools_workflow._bridge, "inspect_model", tracked)
    monkeypatch.setattr(mesh_convergence, "inspect_model", tracked)
    assert tools_workflow.inspect_model(str(paths[0]))["status"] == "SUCCESS"
    mesh_convergence.remember_inspection(paths[1], {"sha256": jobs.compute_file_hash(paths[1])})
    result = _assess(ids)
    assert "source_sha256" not in result and result["physics_equivalence_verified"] is False
    assert [row["inspection_reused"] for row in result["levels"]] == [True, False, False]
    assert all(row["inspection_reused"] for row in _assess(ids)["levels"])
    paths[1].write_bytes(b"edited after inspection")
    _reject(_assess(ids))
    assert calls == paths


def test_legacy_receipt_without_a_bound_source_cannot_establish_refinement(grid):
    ids = [grid(i) for i in (1, 2, 3)]
    directory = jobs.directory(ids[0])
    job = jobs.read(directory)
    cp = job["checkpoints"][0]
    del cp["quality_binding_version"]
    cp["quality_sha256"] = reference_run.acceptance_digest(job, cp)
    jobs.write(directory, job)
    _reject(_assess(ids))


def test_missing_solver_on_all_inspections_cannot_count_as_a_match(grid):
    _reject(_assess([grid(i, model=dict(solvers=[])) for i in (1, 2, 3)]))


@pytest.mark.parametrize("iterative", [False, True])
def test_comparisons_require_an_active_assignment_but_allow_iterative_cpu(grid, level, iterative):
    raw = b"sol1/t1/fc1\tsol1/t1/i1\titerative\n" if iterative else b""
    count = int(iterative)
    detail = base64.b64encode(raw).decode() if raw else "-"
    routes = (
        f"HYDRO_SOLVER_ROUTES={count} 0 {count} 0 0 0 {hashlib.sha256(raw).hexdigest()} {detail}\n"
    )
    ids = [grid(i, routes=routes) for i in (1, 2, 3)]
    steps = [level(n, routes=routes) for n in (4, 8, 16)]
    repeated = level(4, routes=routes)
    reports = [
        _assess(ids),
        jobs.assess_time_step_convergence(steps, NAME, 0.0),
        jobs.compare_solver_runs(steps[0], repeated, NAME, 0.0),
    ]
    for report in reports:
        if iterative:
            assert report["status"] == "SUCCESS" and report["within_tolerance"], report
        else:
            _reject(report)


def test_only_selected_mesh_counts_may_change(grid, monkeypatch):
    ids = [grid(i) for i in (1, 2, 3)]
    inspect = mesh_convergence.inspect_model

    def second_mesh(path):
        info = inspect(path)
        meshes = info["components"][0]["meshes"]
        meshes.append(dict(meshes[0], tag="another"))
        return info

    monkeypatch.setattr(mesh_convergence, "inspect_model", second_mesh)
    _reject(_assess(ids))


@pytest.mark.parametrize(
    "damage", ["missing_source", "altered_source", "receipt", "dofs", "metric", "state"]
)
def test_all_levels_must_retain_their_accepted_evidence(grid, damage):
    ids = [grid(i) for i in (1, 2, 3, 4)]
    directory = jobs.directory(ids[0])
    job = jobs.read(directory)
    source = Path(job["source_model"])
    if damage == "missing_source":
        source.unlink()
    elif damage == "altered_source":
        source.write_bytes(b"changed after acceptance")
    elif damage == "receipt":
        del job["checkpoints"][0]["quality_sha256"]
    elif damage == "state":
        job["state"] = "failed"
    else:
        path = directory / "attempt-1-stage-1.log"
        marker = b"HYDRO_METRIC=" if damage == "metric" else b"HYDRO_SOLVER_DOFS="
        assert marker in path.read_bytes()
        path.write_bytes(path.read_bytes().replace(marker, b"MISSING="))
    jobs.write(directory, job)
    _reject(_assess(ids, 1.0))


@pytest.mark.parametrize("changed_order", [False, True])
def test_fixed_replay_mesh_assessment_counts_old_prefixes_and_rechecks_step_tables(
    submit, sources, tmp_path, changed_order
):
    def make(i):
        ticket = fixed(
            submit,
            source_model=str(sources(i)),
            output_model=str(tmp_path / f"fixed-{i}.mph"),
            transient_mode="replay",
        )
        prefix = PRESSURE.copy()
        if i == 3:
            prefix[1] -= 0.25
        simulate = _solver((TIMES[:3], PRESSURE[:3]), (TIMES, prefix))
        steps = iter([10, 20])

        def solve(code, **kwargs):
            result = simulate(code, **kwargs)
            n = next(steps)
            log = table(0, n, 0.125) + marker("d1")
            if changed_order and i == 2 and n == 20:
                log = log.replace("4 3 4 1", "4 3 4 2")
            log += f"HYDRO_SOLVER_BACKEND=cpu direct_nodes=1\nHYDRO_SOLVER_DOFS={500 * i}\n"
            log += result["log"].split("\n", 2)[2]
            kwargs["output_model"].with_suffix(".log").write_bytes(log.encode("ascii"))
            return dict(result, log=log)

        job_worker.execute_java.side_effect = solve
        job_worker.main(ticket["job_id"], 1)
        assert jobs.get_job_status(ticket["job_id"])["state"] == "succeeded"
        job_worker.execute_java.reset_mock()
        jobs.subprocess.Popen.reset_mock()
        return ticket["job_id"]

    ids = [make(i) for i in (1, 2, 3)]
    r = _assess(ids, 0.25, 0.0)
    if changed_order:
        _reject(r)
        assert "startup order" in r["message"]
        return
    assert (
        r["within_tolerance"] and r["step_control"] == "fixed" and r["transient_mode"] == "replay"
    )
    assert (
        r["compared_frames_per_pair"] == 8 and [x["logged_steps"] for x in r["levels"]] == [30] * 3
    )
    peak = r["comparisons"][-1]["worst"]
    assert (
        peak["checkpoint_index"] == 2
        and peak["global_frame"] == 2
        and peak["signed_change"] == -0.25
    )
    path = jobs.directory(ids[1]) / "attempt-1-stage-2.log"
    path.write_bytes(path.read_bytes().replace(b"Step Time Stepsize", b"Missing"))
    _reject(_assess(ids, 0.25))
