"""Regression tests for Gate 2 Shard 2 empirical findings.

Covers reproducible defects in:
- ``comsol_mcp_core.binary_export`` (BFloat16 NaN corruption, Memmap index key mismatch,
  ``C_X_Y_Z`` default cylinder masking when ``grid=None``)
- ``comsol_mcp_core.hpc_bundle`` (forward-slash Windows drive-letter path detection)
- ``comsol_mcp_core.ui_panel`` (resilience to string alerts in ``jobs[*].alerts``)
"""

from __future__ import annotations

import zipfile
from pathlib import Path

import numpy as np

from comsol_mcp_core import binary_export, hpc_bundle, ui_panel
from hydro_disturb_bench import memmap_cache
from hydro_disturb_bench.world_model_dataloader import WorldModelMemmapDataset


def test_bf16_nan_edge_values_match_memmap_cache() -> None:
    raw_u32 = np.array(
        [
            0x00000000,  # +0.0
            0x80000000,  # -0.0
            0x00000001,  # smallest +subnormal
            0x7F7FFFFF,  # FLT_MAX
            0x7F800000,  # +inf
            0xFF800000,  # -inf
            0x7FC00000,  # qNaN
            0x7F800001,  # sNaN (must not round to +inf 0x7F80)
            0x7FFFFFFF,  # max +NaN (must not overflow to -0.0 0x8000)
            0xFFFFFFFF,  # max -NaN (must not overflow to +0.0 0x0000)
            0xFFC00000,  # -qNaN
        ],
        dtype=np.uint32,
    )
    arr = raw_u32.view(np.float32)
    got = binary_export.float32_to_bf16_u16(arr)
    expected = memmap_cache.float32_to_bf16_u16(arr)
    assert np.array_equal(got, expected)


def test_to_memmap_cache_interop_with_dataloader_and_benchmark(tmp_path: Path) -> None:
    grid = {
        "x": {"min": -0.30, "max": 0.50, "count": 8, "cell_centered": True},
        "y": {"min": -0.20, "max": 0.20, "count": 4, "cell_centered": True},
        "z": {"min": -0.30, "max": 0.30, "count": 6, "cell_centered": True},
    }
    arr = np.ones((8, 4, 4, 6, 8), dtype=np.float32)
    npy_path = tmp_path / "field.npy"
    np.save(npy_path, arr)

    mm_dir = tmp_path / "memmap_out"
    binary_export.to_memmap_cache(
        npy_path,
        mm_dir,
        dtype_mode="bf16",
        case_name="re100k",
        reynolds_number=100000.0,
        u0=2.0,
        diameter=0.30,
        rho=1000.0,
        grid=grid,
        axis_order="C_Z_Y_X",
    )

    ds = WorldModelMemmapDataset(
        mm_dir,
        context_len=2,
        pred_len=2,
        regime="full",
        return_torch=False,
    )
    sample = ds[0]
    assert sample["x_ctx"].shape == (2, 4, 4, 6, 8)
    bench = memmap_cache.benchmark_memmap_read(mm_dir, num_reads=4)
    assert bench["num_reads"] == 4


def test_nondimensionalize_npy_masks_c04_c_x_y_z_with_default_grid(tmp_path: Path) -> None:
    arr = np.ones((1, 4, 192, 96, 64), dtype=np.float32) * 2.0
    npy_path = tmp_path / "c04_xyz.npy"
    np.save(npy_path, arr)

    binary_export.nondimensionalize_npy(
        npy_path,
        u0=2.0,
        diameter=0.30,
        solid_cylinder=binary_export.c04_default_solid_cylinder(0.30),
        grid=None,
        axis_order="C_X_Y_Z",
    )
    loaded = np.load(npy_path)
    assert float(loaded.min()) == 0.0


def test_hpc_bundle_detects_forward_slash_windows_drive_paths(tmp_path: Path) -> None:
    mph = tmp_path / "fwd_win.mph"
    with zipfile.ZipFile(mph, "w") as zf:
        zf.writestr("fileversion", "2092:COMSOL 6.4.0.429\n")
        zf.writestr(
            "model.xml",
            '<model><func tag="int1" filename="C:/Users/test/inflow.dat"/></model>',
        )

    res = hpc_bundle.prepare_hpc_bundle(str(mph), str(tmp_path / "out_fwd"))
    assert res["status"] == "SUCCESS"
    assert res["portable"] is False
    assert any(
        issue["category"] == "windows_path" and "C:/Users/test/inflow.dat" in issue["detail"]
        for issue in res["portability_issues"]
    )


def test_render_dashboard_html_handles_string_job_alerts() -> None:
    snap = {
        "comsol_version": "6.4",
        "slots": [{"slot_id": "slot_0_a", "numa_node": 0, "threads": 16, "occupied": False}],
        "resources": {"guardrail_status": "PASS", "alerts": []},
        "jobs": [
            {
                "job_id": "job123",
                "state": "running",
                "watchdog_status": "ALERT",
                "alerts": ["string_alert_entry"],
                "convergence": {"times": [], "residuals": []},
            }
        ],
        "contour_previews": [],
    }
    html_doc = ui_panel.render_dashboard_html(snap)
    assert "string_alert_entry" in html_doc
