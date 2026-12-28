"""Compare configured manual BDF orders independently of the observed startup prefix."""

from itertools import count
from unittest.mock import Mock

import pytest
from test_fixed_bdf import fixed, table
from test_mcp_mesh_convergence import _assess as _mesh
from test_mcp_mesh_convergence import _reject
from test_mcp_mesh_convergence import sources as _sources
from test_mcp_reference_jobs import CHECK, DROP, _solver
from test_mcp_reference_jobs import submit as _submit
from test_mcp_solver_routes import marker
from test_mcp_time_step_convergence import NAME

from hydro_disturb_bench.mcp import job_worker, jobs, mesh_convergence

submit = _submit
sources = _sources
ORDER = "bdf_fixed_order"
TIMES = [0.0, 0.25, 0.5]
VALUES = [0.0, 1.0, 1.25]


@pytest.fixture
def solve(submit, sources, tmp_path):
    numbers = count()

    def make(order, *, dt=0.25, mesh=None, reference=None):
        opts = {}
        if order is not None:
            opts[ORDER] = order
        if mesh:
            opts["source_model"] = str(sources(mesh))
        stride = 1 if reference else 2
        ticket = fixed(
            submit,
            output_model=str(tmp_path / f"fixed-order-{next(numbers)}.mph"),
            time_points_s=TIMES,
            checkpoint_every=stride,
            reference_job_id=reference,
            quality_checks=[CHECK if reference else DROP],
            bdf_fixed_step_s=dt,
            **opts,
        )
        assert ticket.get("state") == "queued", ticket
        parts = [
            (TIMES[i : i + stride + 1], VALUES[i : i + stride + 1]) for i in range(0, 2, stride)
        ]
        simulate = _solver(*parts)
        grids = iter(t for t, _ in parts)

        def run(code, **kwargs):
            result = simulate(code, **kwargs)
            grid = next(grids)
            steps = round((grid[-1] - grid[0]) / dt)
            log = table(grid[0], steps, dt)
            if order == 1:
                log = log.replace("4 3 4 2 0 0", "4 3 4 1 0 0")
            log += marker("d1") + "HYDRO_SOLVER_BACKEND=cpu direct_nodes=1\n"
            log += f"HYDRO_SOLVER_DOFS={500 * (mesh or 1)}\n"
            if order is not None:
                log += f"HYDRO_BDF_FIXED_ORDER={order}\n"
            log += result["log"].split("\n", 2)[2]
            kwargs["output_model"].with_suffix(".log").write_bytes(log.encode("ascii"))
            return dict(result, log=log)

        job_worker.execute_java.side_effect = run
        jid = ticket["job_id"]
        job_worker.main(jid, 1)
        status = jobs.get_job_status(jid)
        assert status["state"] == "succeeded", status.get("error")
        job_worker.execute_java.reset_mock()
        jobs.subprocess.Popen.reset_mock()
        job_worker.execute_java.side_effect = AssertionError("Comparison must not solve")
        return jid

    return make


@pytest.mark.parametrize(("left", "right"), [(1, None), (2, 1), (None, 2), (1, 1)])
def test_short_segments_with_identical_first_order_steps_still_match_the_configuration(
    solve, left, right
):
    ids = [solve(left), solve(right)]
    # Both configurations produce two first-order steps and the same values.
    for jid in ids:
        cp = jobs.read(jobs.directory(jid))["checkpoints"][0]
        assert cp["logged_steps"] == 2 and cp["bdf2_steps"] == 0
    pair = jobs.compare_solver_runs(*ids, NAME, 0.0)
    repeat = jobs.assess_solver_repeatability(ids, NAME, 0.0)
    if (left or 2) != (right or 2):
        for report in (pair, repeat):
            _reject(report)
            assert "order" in report["message"]
        return
    for report in (pair, repeat):
        assert report["within_tolerance"] and report["fixed_order_matched"]
        assert report[ORDER] == (left or 2)
    for run in [pair["left"], pair["right"], *repeat["groups"]["cpu"]["runs"]]:
        assert run[ORDER] == (left or 2)


@pytest.mark.parametrize("orders", [(1, 1, 1), (None, 2, None), (1, 1, 2), (2, 1, None)])
def test_step_refinement_cannot_change_the_method(solve, orders):
    ids = [solve(order, dt=dt) for order, dt in zip(orders, (0.25, 0.125, 0.0625), strict=True)]
    report = jobs.assess_time_step_convergence(ids, NAME, 0.0)
    if 1 in orders and 2 in orders:
        _reject(report)
        return
    assert report["within_tolerance"] and report[ORDER] == (orders[0] or 2)
    assert [level[ORDER] for level in report["levels"]] == [report[ORDER]] * 3
    assert [level["logged_steps"] for level in report["levels"]] == [2, 4, 8]


@pytest.mark.parametrize("orders", [(1, 1, 1), (None, 2, None), (None, 2, 1)])
def test_mesh_comparison_checks_order_before_model_inspections(solve, orders, monkeypatch):
    ids = [solve(order, mesh=i) for i, order in enumerate(orders, 1)]
    inspect = Mock(wraps=mesh_convergence.inspect_model)
    monkeypatch.setattr(mesh_convergence, "inspect_model", inspect)
    report = _mesh(ids)
    if 1 in orders and 2 in orders:
        _reject(report)
        inspect.assert_not_called()
        return
    assert report["within_tolerance"] and report[ORDER] == (orders[0] or 2)
    assert [level[ORDER] for level in report["levels"]] == [report[ORDER]] * 3


def test_restart_accuracy_reports_each_independently_verified_order(solve):
    def pair(order, ref_order):
        return solve(order, dt=0.0625, reference=solve(ref_order, dt=0.0625))

    ids = [pair(1, 1), pair(2, None), pair(None, 2)]
    result = jobs.assess_restart_accuracy(ids, NAME, 0.0, 0.0, 0.0)
    assert result["status"] == "SUCCESS" and result["within_tolerance"], result
    assert [r[ORDER] for r in result["runs"]] == [1, 2, 2]
    first, second, legacy = [r["fixed_step_sampling"] for r in result["runs"]]
    assert first["unsaved_bdf1_steps"] == 0 and first["unsaved_order1_steps"] == 3
    assert second["unsaved_bdf1_steps"] == legacy["unsaved_bdf1_steps"] == 2
    job_worker.execute_java.assert_not_called()
    jobs.subprocess.Popen.assert_not_called()


@pytest.mark.parametrize("damage", ["missing", "different"])
def test_matching_settings_do_not_mask_an_altered_order_marker(solve, damage):
    left, right = solve(1), solve(1)
    ids = [right, solve(1, dt=0.125), solve(1, dt=0.0625)]
    log = jobs.directory(right) / "attempt-1-stage-1.log"
    raw = log.read_bytes()
    original = b"HYDRO_BDF_FIXED_ORDER=1\n"
    assert raw.count(original) == 1
    replacement = b"" if damage == "missing" else b"HYDRO_BDF_FIXED_ORDER=2\n"
    log.write_bytes(raw.replace(original, replacement))
    for report in [
        jobs.compare_solver_runs(left, right, NAME, 0.0),
        jobs.assess_solver_repeatability([left, right], NAME, 0.0),
        jobs.assess_time_step_convergence(ids, NAME, 0.0),
    ]:
        _reject(report)
