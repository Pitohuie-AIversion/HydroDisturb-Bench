"""Synthetic edge cases for the CFD-02 screening code. No solver or fixture data."""

import csv
import json

import numpy as np
import pytest

from hydro_disturb_bench import santos_checks as sc


def write_probes(path, n=3, start=0, scale=1.0, rates=(95, 100, 5, 1), mutate=None):
    with path.open("w", encoding="utf-8-sig", newline="") as stream:
        writer = csv.writer(stream)
        writer.writerow(sc.COLUMNS)
        for i in range(n):
            for j, name in enumerate(sc.POINTS):
                u = scale * (0.6 + 0.125 * (-1) ** i)
                row = [start + i * sc.DT, name, u, 0.8, 0, 53, 0.00375, 0.45, *rates]
                if mutate:
                    mutate(i, j, row)
                if row:
                    writer.writerow(row)
    return path


def test_warmup_independent_turbulence_and_reverse(tmp_path):
    path = write_probes(tmp_path / "warm.csv", n=601)
    out = tmp_path / "warm.json"
    assert sc.main(["warmup", str(path), "--out", str(out)]) == 0
    result = json.loads(out.read_text())
    assert result["training_certified"] is False
    report = result["base"]
    assert report["max_mass_imbalance_fraction"] == 0
    assert report["max_reverse_fraction_total_inflow"] == 0.05
    assert report["max_wall_yplus"] == 1
    assert report["wake"]["stable"]
    stats = report["probe_stats"]["P1"]
    speed = np.hypot(0.6 + 0.125 / 601, 0.8)
    assert stats["model_intensity_fraction"] == pytest.approx(0.05 / speed)
    assert stats["velocity_rms_fluctuation_m_s"][0] == pytest.approx(0.125, abs=1e-6)
    with pytest.raises(SystemExit, match="2"):
        sc.main(["warmup", str(path), "--out", str(out)])  # no overwrite


@pytest.mark.parametrize("kind", ["mean", "amplitude"])
def test_an_unstable_probe_stops_capture(tmp_path, kind):
    def shift(i, j, row):
        if j == 5 and i > 600:
            row[2] += 0.025 if kind == "mean" else 0.01 * (-1) ** i

    path = write_probes(tmp_path / "warm.csv", n=801, mutate=shift)
    report, _, _ = sc.screen_probes(path, "warmup")
    assert not report["wake"]["stable"]
    assert report["issues"] == ["extend_warmup_10_s"]
    assert sc.main(["warmup", str(path)]) == 1


def test_exact_mass_threshold_and_high_yplus(tmp_path):
    path = write_probes(tmp_path / "warm.csv", n=601, rates=(95, 99, 5, 1.001))
    report, _, _ = sc.screen_probes(path, "warmup")
    assert report["max_mass_imbalance_fraction"] == 0.01
    assert set(report["issues"]) == {"mass_imbalance_ge_1_percent", "wall_yplus_gt_1"}


def test_warmup_separates_wall_from_wake(tmp_path):
    path = write_probes(tmp_path / "warm.csv", n=601, rates=(95, 100, 5, 4.5))
    out = tmp_path / "report.json"
    assert sc.main(["warmup", str(path), "--out", str(out)]) == 1
    report = json.loads(out.read_text())
    assert report["wake_stable"] and report["mass_ok"] and not report["wall_ok"]
    assert report["issues"] == ["wall_yplus_gt_1"]


@pytest.mark.parametrize(
    "column, bad",
    [
        (None, None),
        (0, 0),
        (1, "P3"),
        (1, "P7"),
        (3, float("nan")),
        (6, -0.1),
        (7, 0),
        (8, 101),
        (10, -1),
        (11, 2),
    ],
)
def test_bad_csv_rows(tmp_path, column, bad):
    def corrupt(i, j, row):
        if i == 1 and j == 0:
            if column is None:
                row.clear()
            else:
                row[column] = bad

    path = write_probes(tmp_path / "trial.csv", mutate=corrupt)
    with pytest.raises(ValueError):
        sc.read_probes(path)


def test_short_or_reset_time_and_no_false_approval(tmp_path):
    path = write_probes(tmp_path / "short.csv")
    assert sc.main(["smoke", str(path)]) == 0
    for stage in ("warmup", "capture"):
        with pytest.raises(ValueError):
            sc.screen_probes(path, stage)
    path = write_probes(tmp_path / "kept.csv", n=1201)
    with pytest.raises(ValueError):
        sc.screen_probes(path, "capture")
    out = tmp_path / "report.json"
    args = ["capture", str(path), "--offset", "40"]
    assert sc.main([*args, "--out", str(out)]) == 0
    report = json.loads(out.read_text())
    assert report["base"]["absolute_time_range_s"] == [40, 100]
    assert report["status"] == "partial"
    assert set(report["missing"]) == {"HDF5", "half", "mesh", "expanded"}
    with pytest.raises(SystemExit, match="2"):
        sc.main([*args, "--mesh", str(path)])


def test_comparison_rms_zero_reference_and_time_match(tmp_path):
    path = write_probes(tmp_path / "kept.csv", n=1201, start=30)
    fine = write_probes(tmp_path / "fine.csv", n=1201, start=30, scale=1.06)
    half = write_probes(tmp_path / "half.csv", n=1201, start=40)
    out = tmp_path / "report.json"
    assert sc.main(["capture", str(path), "--mesh", str(fine), "--out", str(out)]) == 1
    report = json.loads(out.read_text())
    changes = report["comparisons"]["mesh"]["statistics"]["changes"]["P4"]
    assert changes["velocity_rms_fluctuation_m_s"]["relative_to_base"][0] == pytest.approx(0.06)
    assert changes["velocity_mean_m_s"]["relative_to_base"][2] is None
    assert changes["velocity_mean_m_s"]["absolute"][2] == 0
    with pytest.raises(SystemExit, match="2"):
        sc.main(["capture", str(path), "--half", str(half)])


def test_lag_counts_and_masked_rmse():
    flow = np.zeros((1201, 4, 1, 1, 3), dtype=np.float32)
    flow[..., 0] = np.nan  # excluded solid
    flow[..., 2] = (
        np.arange(len(flow))[:, None, None, None] * np.array([1, 2, 3, 4])[None, :, None, None]
    )
    fluid = np.array([[[False, True, True]]])
    wake = np.array([[[False, False, True]]])
    report = sc.persistence(flow, fluid, wake)
    assert report["identical_adjacent_pairs"] == 0
    scores = report["persistence"]
    assert [s["pairs"] for s in scores] == [1200, 1181, 1141, 1101]
    for score in scores:
        expected = score["lag_s"] * 20 * np.arange(1, 5)
        np.testing.assert_allclose(score["wake"], expected)
        np.testing.assert_allclose(score["all"], expected / np.sqrt(2))


def write_h5(path, t, values, n):
    h5py = pytest.importorskip("h5py")
    x, y = (np.arange(n) + 0.5) * 6.4 / n - 1.2, (np.arange(n) + 0.5) * 6.4 / n - 3.2
    z = (np.arange(64) + 0.5) * 0.05
    g = sum(
        np.exp(
            -(
                (x**2 + (y[:, None] - i * 0.344) ** 2 + (z[:, None, None] - 0.172) ** 2)
                / (2 * 0.172**2)
            )
        )
        for i in range(-4, 5)
    )
    with h5py.File(path, "w") as f:
        f["x"], f["y"], f["z"], f["t"] = x, y, z, t
        f["fluid_mask"] = (g < np.exp(-2)).astype("u1")
        f["probes"] = values.astype("f4")
        main = f.create_dataset(
            "flow",
            shape=(len(t), 4, 64, n, n),
            chunks=(1, 4, 8, n, n),
            dtype="f4",
            compression="gzip",
            fillvalue=0,
        )
        main.attrs.update(channels="u,v,w,p", axes="T,C,Z,Y,X")
        main[0] = 1
        for key in ("k", "omega"):
            f.create_dataset(key, shape=(len(t), 64, n, n), dtype="f4", fillvalue=0.1)


@pytest.mark.parametrize("n", [64, 128])
def test_h5_native_shape_repeated_frames_and_errors(tmp_path, n):
    h5py = pytest.importorskip("h5py")
    probes = write_probes(tmp_path / "p.csv")
    t, values, _ = sc.read_probes(probes)
    path = tmp_path / "roi.h5"
    write_h5(path, t, values, n)
    report = sc.audit_h5(path, t, values)
    assert report["identical_adjacent_pairs"] == 1
    np.testing.assert_allclose(report["persistence"][0]["wake"], np.full(4, np.sqrt(0.5)))
    with h5py.File(path, "r+") as f:
        f["fluid_mask"][:] = 1 - f["fluid_mask"][:]
    with pytest.raises(ValueError, match="polarity"):
        sc.audit_h5(path, t, values)
    with h5py.File(path, "r+") as f:
        f["fluid_mask"][:] = 1 - f["fluid_mask"][:]
        f["omega"][1, 0, 0, 0] = np.nan
    with pytest.raises(ValueError, match="omega"):
        sc.audit_h5(path, t, values)
    with h5py.File(path, "r+") as f:
        f["x"][0] += 0.05
    with pytest.raises(ValueError, match="axis"):
        sc.audit_h5(path, t, values)


def test_comparison_at_shared_time_uses_only_common_fluid(tmp_path):
    h5py = pytest.importorskip("h5py")
    t, values, _ = sc.read_probes(write_probes(tmp_path / "trial.csv", n=2))
    fields = []
    for n in (128, 64):
        path = tmp_path / f"sample{n}.h5"
        write_h5(path, t, values, n)
        with h5py.File(path, "r+") as f:
            f.attrs["sources"] = json.dumps([{"sha256": "a" * 64, "first_frame": 0, "count": 2}])
            x = f["x"][:]
            velocity = np.broadcast_to(x, f["flow"].shape[2:]).copy()
            if n == 64:
                velocity *= 2
            velocity[f["fluid_mask"][:] == 0] = 0
            f["flow"][0, 0] = velocity
        fields.append(sc.audit_h5(path, t, values))
    report = sc.compare_grids(fields)
    assert report["same_native_sources"]
    assert report["t_s"] == 0
    assert report["wake_gradient_rmse_per_s"]["x"] == pytest.approx([1, 0, 0], abs=1e-6)
    for profile in report["coarse_minus_restricted_fine"]:
        np.testing.assert_allclose(profile["mean_delta_u_m_s"], profile["x_m"], atol=1e-6)
    with h5py.File(path, "r+") as f:
        f.attrs["sources"] = "[]"
    with pytest.raises(ValueError, match="sources"):
        sc.compare_grids(fields)


@pytest.mark.parametrize("wall", [0, 0.5, 300.0])
def test_automatic_wall_needs_distribution_review(tmp_path, wall):
    path = write_probes(tmp_path / "automatic.csv", n=601, rates=(95, 100, 5, wall))
    out = tmp_path / "automatic.json"
    assert sc.main(["warmup", str(path), "--wall-treatment", "automatic", "--out", str(out)]) == 1
    report = json.loads(out.read_text())
    assert report["status"] == "review"
    assert report["mass_ok"] and report["wake_stable"]
    assert report["wall_ok"] is (None if wall else False)
    assert "automatic_wall_distribution_review_required" in report["issues"]
    assert "wall_yplus_gt_1" not in report["issues"]
    assert ("wall_yplus_all_zero_check_source" in report["issues"]) == (wall == 0)
