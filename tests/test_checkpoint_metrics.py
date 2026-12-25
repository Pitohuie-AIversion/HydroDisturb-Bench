"""Checkpoint summaries and COMSOL progress parsing using synthetic data."""

import pytest

from hydro_disturb_bench.mcp import job_worker, jobs

HEADER = "Step Time Stepsize Res Jac Sol Order Tfail NLfail LinErr LinRes\r\n"
ONE = "  1  3.125e-05 3.125e-05 2 2 2 1 0 0 4e-15 3e-15\r\n"
TWO = "  2  0.032 0.03196875 out 4 3 4 2 0 0 1e-14 1e-15\r\n"
END = "HYDRO_CHECKPOINT_TIMES=3 0.0 0.03125\r\n"


def test_adaptive_internal_steps_are_not_saved_frames():
    text = (
        HEADER + " - 0 - out\r\n" + ONE + "Memory: 943/1012\n"
        " - 0.015625 - out\r\n - 0.03125 - out\r\n" + TWO + "时间步进已完成。\r\n" + END
    )
    assert job_worker._logged_steps(text) == 2
    assert (
        job_worker._checkpoint_times({"times": [0, 0.015625, 0.03125]}, text)["saved_frames"] == 3
    )


@pytest.mark.parametrize(
    "text",
    [
        "",
        HEADER + END,
        HEADER + ONE,
        ONE + TWO + END,
        HEADER + TWO + END,
        HEADER + ONE + HEADER + ONE + END,
        HEADER.replace("NLfail", "unknown") + ONE + END,
        HEADER + ONE + TWO.replace("0.032", "nan") + END,
        HEADER + ONE + TWO.replace("0.03196875", "0") + END,
        HEADER + ONE + "2 0.032 0.03 out 4 3\n" + END,
        HEADER + ONE + TWO.replace("4 3 4", "4 - 4") + END,
    ],
)
def test_ambiguous_logs_omit_diagnostics(text):
    assert job_worker._logged_steps(text) is None


def measured(index, peak):
    return dict(
        index=index,
        peak_working_set_scope="windows_java_process",
        peak_working_set_bytes=peak,
    )


@pytest.mark.parametrize("peaks,expected", [([30, 20], 1), ([20, 30], 2), ([30, 30], 1)])
def test_summary_returns_largest_committed_peak_not_sum_or_last(tmp_path, peaks, expected):
    job = {
        "state": "succeeded",
        "plan": [{"times": [0, 1]}, {"times": [1, 2], "seed": True}],
        "checkpoints": [measured(i, p) for i, p in enumerate(peaks, 1)],
    }
    status = jobs.summary(tmp_path, job, detail=False)
    assert status["checkpoint_memory"] == {
        "peak_working_set_bytes": 30,
        "peak_working_set_scope": "windows_java_process",
        "peak_stage_index": expected,
        "measured_stages": 2,
        "all_stages_measured": True,
    }
    assert status["latest_checkpoint"]["peak_working_set_bytes"] == peaks[-1]


@pytest.mark.parametrize(
    "other",
    [
        [],
        [{}],
        [measured(2, 0)],
        [measured(2, True)],
        [dict(measured(2, 99), peak_working_set_scope="other")],
    ],
)
def test_partial_measurements_never_claim_full_coverage(other):
    job = {"plan": [{}, {}], "checkpoints": [measured(1, 40), *other]}
    report = jobs._checkpoint_memory(job)
    assert report["peak_working_set_bytes"] == 40
    assert report["measured_stages"] == 1 and not report["all_stages_measured"]
    job["checkpoints"] = other
    assert jobs._checkpoint_memory(job) is None


def test_listing_and_status_use_the_same_metrics(tmp_path, monkeypatch):
    monkeypatch.setenv("HYDROBENCH_JOB_DIR", str(tmp_path))
    directory = tmp_path / ("a" * 32)
    directory.mkdir()
    jobs.write(
        directory,
        dict(
            job_id=directory.name,
            state="succeeded",
            phase="done",
            output_model="result.mph",
            progress_file="progress.log",
            plan=[{}, {}],
            checkpoints=[measured(1, 40), measured(2, 30)],
        ),
    )
    listed = jobs.list_jobs()["jobs"][0]["checkpoint_memory"]
    assert listed == jobs.get_job_status(directory.name)["checkpoint_memory"]
    assert listed["peak_stage_index"] == 1 and listed["all_stages_measured"]
