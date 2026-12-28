"""Offline COMSOL step diagnostics for bounded BDF restarts."""

from io import StringIO
from unittest.mock import Mock

import pytest

from hydro_disturb_bench.mcp import job_worker, jobs

HEADER = "Step Time Stepsize Res Jac Sol Order Tfail NLfail LinErr LinRes\r\n"
FIRST = "1 1.0001 2.0335e-06 4 4 4 1 2 0 0 0\r\n"
NEXT = "2 1.0001 1e-05 out 5 5 5 2 2 0 0 0\r\n"
END = "HYDRO_CHECKPOINT_TIMES=2 1 2\r\n"


def test_orders_and_final_counters_ignore_interpolation_and_rounded_ties():
    log = (
        HEADER
        + "0 1 - out 1 1 1 0 0 0\r\n"
        + FIRST
        + NEXT
        + " - 1.5 - out\r\n"
        + "3 1.7 0.7 6 6 6 3 3 1 0 0\r\n"
        + "4 2 0.3 7 7 7 1 4 1 0 0\r\n"
        + END
    )
    stats = {}
    assert job_worker._logged_steps(log, restart_diagnostics=stats) == 4
    assert stats == {
        "first_accepted_step_s": 2.0335e-6,
        "first_order_ge_2_step": 2,
        "max_order": 3,
        "time_step_failures": 4,
        "nonlinear_failures": 1,
    }


@pytest.mark.parametrize(
    "log",
    [
        FIRST + NEXT + END,
        HEADER + FIRST + NEXT,
        HEADER + NEXT + END,
        HEADER + FIRST + FIRST + END,
        HEADER + FIRST + NEXT.replace("1e-05", "nan") + END,
        HEADER + FIRST + NEXT.replace("2 2 0", "2 1 0") + END,
        HEADER + FIRST.replace("1 2 0", "1 2 1") + NEXT + END,
        HEADER + FIRST + NEXT.replace("1.0001", "0.5") + END,
        HEADER + FIRST + NEXT.replace("2 2 0", "0 2 0") + END,
    ],
)
def test_no_partial_or_inconsistent_statistics(log):
    stats = {}
    job_worker._logged_steps(log, restart_diagnostics=stats)
    assert not stats


def test_step_table_larger_than_bridge_tail_is_streamed(tmp_path):
    path = tmp_path / "long.log"
    with path.open("w", encoding="utf-8", newline="") as stream:
        stream.write(HEADER)
        for i in range(1, 8193):
            stream.write(f"{i} {i / 8192} 0.00012207 1 1 1 {min(i, 2)} 0 0 0 0\n")
        stream.write("HYDRO_CHECKPOINT_TIMES=2 0 1\n")
    assert path.stat().st_size > 256 * 1024
    assert job_worker._logged_steps(job_worker._solver_tail(path)) is None
    stats = {}
    with path.open(encoding="utf-8") as stream:
        assert job_worker._logged_steps(stream, restart_diagnostics=stats) == 8192
    assert stats["first_order_ge_2_step"] == 2
    assert stats["first_accepted_step_s"] == 0.00012207


def test_step_stream_ignores_markers_inside_a_single_large_message():
    log = StringIO(HEADER + FIRST + "x" * 65536 + END + NEXT + END)
    assert job_worker._logged_steps(log) == 2


def test_oversize_numbered_line_does_not_create_partial_statistics():
    stats = {}
    log = StringIO(HEADER + FIRST + NEXT.rstrip() + " " * 65536 + "\n" + END)
    assert job_worker._logged_steps(log, restart_diagnostics=stats) is None
    assert not stats


@pytest.mark.parametrize("use_file", [True, False])
@pytest.mark.parametrize("mode,bound", [("restart", 4), ("restart", None), ("replay", 4)])
def test_checkpoint_diagnostics_only_on_bounded_restart(tmp_path, monkeypatch, mode, bound, use_file):
    monkeypatch.setenv("HYDROBENCH_JOB_DIR", str(tmp_path / "jobs"))
    monkeypatch.setattr(jobs.subprocess, "Popen", Mock())
    monkeypatch.setattr(jobs, "threading", Mock())
    src = tmp_path / "input.mph"
    src.write_bytes(b"synthetic")
    grids = iter([(2, 0, 1), (3, 0, 2) if mode == "replay" else (2, 1, 2)])

    def fake_run(code, *, source_model, output_model, **kwargs):
        output_model.write_bytes(b"checkpoint")
        count, start, end = next(grids)
        steps = "".join(
            f"{i} {start + i / 4} 0.25 1 1 1 1 0 0 0 0\n" for i in range(1, 4 * (end - start) + 1)
        )
        result = {
            "source_sha256": job_worker.compute_file_hash(source_model),
            "output_sha256": job_worker.compute_file_hash(output_model),
            "log": (
                HEADER + steps + f"HYDRO_SOLVER_ROUTES=1 1 0 0 0 1 {'a' * 64} -\n"
                "HYDRO_SOLVER_BACKEND=cpu direct_nodes=1\n"
                f"HYDRO_CHECKPOINT_TIMES={count} {start} {end}\n"
            ),
        }
        if use_file:
            progress = output_model.with_suffix(".log")
            with progress.open("w", encoding="utf-8", newline="") as stream:
                stream.write(result["log"].replace("HYDRO_SOLVER_ROUTES=", "x" * 300000 + "\nHYDRO_SOLVER_ROUTES="))
            result["log"] = job_worker._solver_tail(progress)
            assert HEADER not in result["log"]
        return result

    monkeypatch.setattr(job_worker, "execute_java", fake_run)
    ticket = jobs.submit_solve(
        str(src),
        str(tmp_path / "out.mph"),
        solver_tag="s1",
        time_points_s=[0.0, 1.0, 2.0],
        checkpoint_every=1,
        transient_mode=mode,
        bdf_steps_per_interval=bound,
    )
    job_worker.main(ticket["job_id"], 1)
    first, second = jobs.list_checkpoints(ticket["job_id"])["checkpoints"]
    assert first["logged_steps"] == 4
    assert second["logged_steps"] == (8 if mode == "replay" else 4)
    assert "bdf_restart_diagnostics" not in first
    if mode == "restart" and bound:
        stats = second["bdf_restart_diagnostics"]
        assert stats["max_order"] == 1
        assert "first_order_ge_2_step" not in stats
    else:
        assert "bdf_restart_diagnostics" not in second
