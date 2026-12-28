"""Require verified segregated tolerance factors in comparisons of synthetic solve logs."""

from unittest.mock import Mock

import pytest
from test_mcp_mesh_convergence import _assess as _mesh
from test_mcp_mesh_convergence import _reject
from test_mcp_mesh_convergence import grid as _grid
from test_mcp_mesh_convergence import sources as _sources
from test_mcp_reference_jobs import submit as _submit
from test_mcp_restart_accuracy import _pair
from test_mcp_time_step_convergence import NAME
from test_mcp_time_step_convergence import level as _level

from hydro_disturb_bench.mcp import job_worker, jobs, mesh_convergence

submit = _submit
level = _level
sources = _sources
grid = _grid
KEY = "bdf_segregated_tolerance_factor"
MARKER = b"HYDRO_BDF_NTOL=0.01\n"


def _reports(level, options, last):
    coarse, repeat, medium = (level(n, **options) for n in (4, 4, 8))
    other, fine = (level(n, **last) for n in (4, 16))
    return [
        jobs.compare_solver_runs(coarse, other, NAME, 0.0),
        jobs.assess_solver_repeatability([coarse, repeat, other], NAME, 0.0),
        jobs.assess_time_step_convergence([coarse, medium, fine], NAME, 0.0),
    ]


@pytest.mark.parametrize(("factor", "rtol"), [(2, None), (0.01, 1e-5)])
def test_matching_factors_are_reported_independently_of_relative_tolerance(level, factor, rtol):
    options = {KEY: factor, "bdf_relative_tolerance": rtol, "checkpoint_every": 2}
    for report in _reports(level, options, options):
        assert report["status"] == "SUCCESS" and report["within_tolerance"], report
        assert report[KEY] == factor and report.get("bdf_relative_tolerance") == rtol
    job_worker.execute_java.assert_not_called()
    jobs.subprocess.Popen.assert_not_called()


@pytest.mark.parametrize("other", [None, 0.02])
def test_equal_pressures_and_relative_tolerances_cannot_mask_a_different_factor(level, other):
    options = {KEY: 0.01, "bdf_relative_tolerance": 1e-5}
    for report in _reports(level, options, {**options, KEY: other}):
        _reject(report)
        assert not {"groups", "left", "right", "worst"}.intersection(report)


def _replace_readback(jid, stage, replacement):
    log = jobs.directory(jid) / f"attempt-1-stage-{stage}.log"
    data = log.read_bytes()
    assert data.count(MARKER) == 1
    log.write_bytes(data.replace(MARKER, replacement))


@pytest.mark.parametrize("replacement", [b"", MARKER * 2, b"HYDRO_BDF_NTOL=0.02\n"])
def test_late_forged_readback_blocks_pair_repeats_and_time_refinement(level, replacement):
    options = {KEY: 0.01, "checkpoint_every": 2}
    coarse, medium, fine, repeat = [level(n, **options) for n in (4, 8, 16, 16)]
    _replace_readback(fine, 2, replacement)
    _reject(jobs.compare_solver_runs(repeat, fine, NAME, 0.0))
    _reject(jobs.assess_solver_repeatability([repeat, fine], NAME, 0.0))
    _reject(jobs.assess_time_step_convergence([coarse, medium, fine], NAME, 0.0))


def test_unrequested_factor_in_saved_log_cannot_be_ignored(level):
    first, second = level(4), level(4)
    log = jobs.directory(second) / "attempt-1-stage-1.log"
    log.write_bytes(MARKER + log.read_bytes())
    _reject(jobs.compare_solver_runs(first, second, NAME, 0.0))


def test_matching_mesh_levels_report_the_factor(grid):
    result = _mesh([grid(i, **{KEY: 0.01}) for i in (1, 2, 3)])
    assert result["status"] == "SUCCESS" and result["within_tolerance"], result
    assert result[KEY] == 0.01
    job_worker.execute_java.assert_not_called()
    jobs.subprocess.Popen.assert_not_called()


@pytest.mark.parametrize("other", [None, 0.02, 0.01])
def test_mesh_rejects_mismatched_or_unverified_factor_before_inspection(grid, monkeypatch, other):
    ids = [grid(i, **{KEY: 0.01}) for i in (1, 2)]
    ids.append(grid(3, **{KEY: other}))
    if other == 0.01:
        _replace_readback(ids[-1], 1, b"HYDRO_BDF_NTOL=0.02\n")
    inspect = Mock(side_effect=AssertionError("Inspected a model before checking the factor"))
    monkeypatch.setattr(mesh_convergence, "inspect_model", inspect)
    _reject(_mesh(ids))
    inspect.assert_not_called()


@pytest.mark.parametrize("reference", [False, True])
def test_restart_accuracy_rechecks_both_sides_of_the_bound_reference(level, reference):
    jid, ref = _pair(level, **{KEY: 0.01})
    report = jobs.assess_restart_accuracy([jid], NAME, 0.0, 0.0)
    assert report["within_tolerance"] and report["runs"][0][KEY] == 0.01
    _replace_readback(ref if reference else jid, 1 if reference else 2, b"")
    rejected = jobs.assess_restart_accuracy([jid], NAME, 0.0, 0.0)
    _reject(rejected)
    assert "runs" not in rejected
