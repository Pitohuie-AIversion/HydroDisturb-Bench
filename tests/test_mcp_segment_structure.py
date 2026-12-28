"""Offline checks for solver subnodes required by the segmented job worker."""

import pytest

from hydro_disturb_bench.mcp import jobs, model_guard


@pytest.mark.parametrize("mode", ["structure", "physics"])
@pytest.mark.parametrize(
    ("options", "fault"),
    [
        ({"stationary_batches": [4]}, "expected_one_active_segregated/s1/0"),
        ({"stationary_batches": [4, 4]}, "expected_one_active_segregated/s1/2"),
        ({"stationary_batches": [6, 6]}, "no_active_segregated_step/s1"),
        (
            {"transient_mode": "replay", "time_points_s": [0, 1, 2], "checkpoint_every": 1},
            "replay_stop_condition/t1/stop1",
        ),
    ],
)
def test_segment_structure_fault_prevents_launch(tmp_path, monkeypatch, mode, options, fault):
    source = tmp_path / "input.mph"
    source.write_bytes(b"offline fixture")
    monkeypatch.setenv("HYDROBENCH_JOB_DIR", str(tmp_path / "jobs"))
    monkeypatch.setattr(jobs, "launch", lambda *args: pytest.fail("unexpected worker launch"))

    def probe(code, *, source_model, standalone, timeout_sec):
        assert source_model == source.resolve() and standalone
        assert ".run(" not in code and ".runAll(" not in code
        if "stationary_batches" in options:
            assert 'String stepKind="Stationary";' in code
            assert 'kind.equals(stepKind) && kind.equals("Stationary")' in code
            assert '!group.isActive() || !"Segregated".equals(group.getType())' in code
            assert 'sub.isActive() && "SegregatedStep".equals(sub.getType())' in code
            assert 'else if (activeSteps==0) faults.add("no_active_segregated_step/' in code
            assert 'if (groups!=1) faults.add("expected_one_active_segregated/' in code
        else:
            assert 'if (true && kind.equals("Time"))' in code
            assert 'feature.isActive() && "StopCondition".equals(feature.getType())' in code
            assert 'faults.add("replay_stop_condition/' in code
        return {
            "source_sha256": jobs.compute_file_hash(source_model),
            "log": f"HYDRO_MODEL=1 1 1 1 1 0 1 0\nHYDRO_FAULT={fault}\nHYDRO_MODEL_END\n",
        }

    monkeypatch.setattr(model_guard, "execute_java", probe)
    request = dict(
        source_model=str(source),
        output_model=str(tmp_path / "out.mph"),
        solver_tag="sol1",
        model_check=mode,
        **options,
    )
    preview = jobs.submit_solve(**request, preflight_only=True)
    assert preview["status"] == "SUCCESS"
    assert preview["preflight"]["ready"] is False
    assert preview["preflight"]["blockers"] == [fault]
    assert jobs.submit_solve(**request)["error_code"] == "MODEL_VALIDATION_FAILED"
    assert not jobs.root().exists()


@pytest.mark.parametrize(
    ("mode", "fixed", "remaining", "needs_stop"),
    [
        ("replay", False, 2, True),
        ("replay", False, 1, False),
        ("replay", True, 2, False),
        ("restart", False, 2, False),
    ],
)
def test_only_unfinished_free_replay_prefixes_need_a_stop(mode, fixed, remaining, needs_stop):
    # A prepended study does not turn the full-length solve into a partial prefix.
    stages = [
        dict(solver="sol1", times=[i, i + 1], transient_mode=mode, seed=mode == "restart" and i > 0)
        for i in range(2)
    ]
    if fixed:
        for stage in stages:
            stage["bdf_fixed_step_s"] = 0.5
    for plan in (stages[-remaining:], [{"study": "std1"}, *stages[:remaining]]):
        code = model_guard.snippet(plan, "structure", [])
        assert f'if ({str(needs_stop).lower()} && kind.equals("Time"))' in code


def test_plain_solver_does_not_require_segregated_groups():
    code = model_guard.snippet([{"solver": "sol1"}], "structure", [])
    assert 'String stepKind="";' in code
    assert 'if (stepKind.isEmpty()) continue;' in code
