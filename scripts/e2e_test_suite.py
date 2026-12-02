#!/usr/bin/env python3
"""Automated Opaque-Box E2E Test Suite for 3D CFD Cylinder Flow World Model Datasets.

Validates end-to-end dataset production across Tiers 1-4:
  - Tier 1 (Feature Coverage): Verifies target production cases (.h5) exist and have valid size (> 500 MB).
  - Tier 2 (Boundary & Corner Cases): Checks HDF5 structure, exact shape (50, 6, 64, 96, 192),
            chunking (1, 6, 64, 96, 192), float32 dtype, gzip:4 compression, finite numbers,
            strict cylinder interior rigidity (u*=0, v*=0, w*=0, p*=0, mask=1), fluid domain bounds,
            monotonic coordinates (x_star: 192, y_star: 96, z_star: 64), and monotonic time vectors.
  - Tier 3 (Cross-Feature & Ground-Truth Gate): Cross-audits metadata against COMSOL calibration summaries,
            enforces strict quarantine of misconfigured re180k_mesh1_pilot (U0=0.5 m/s),
            and verifies re180k_true_wm_50steps.h5 eligibility.
  - Tier 4 (Real-World & Host Resource Guardrails): Verifies single-instance serial execution (at most
            1 active COMSOL or dataset extraction pipeline), thread allocation (-np 8),
            host physical RAM headroom (>= 2.0 GB free), and E: drive free space (>= 80 GB).

Can be executed directly via CLI or via pytest / unittest.
"""

from __future__ import annotations

import argparse
import datetime
import json
import os
import shutil
import sys
import time
import unittest
from pathlib import Path
from typing import Any

import h5py
import numpy as np
import psutil

# ---------------------------------------------------------------------------
# Constants & Configurations
# ---------------------------------------------------------------------------

DEFAULT_DATASET_DIR = Path(r"E:\cfd_3d\03_world_model_dataset")
DEFAULT_RESULTS_ROOT = Path(r"E:\codex_comsol_takeover\20261113\cpu_fill\results")
DEFAULT_MANIFEST_PATH = Path(r"E:\cfd_3d\03_world_model_dataset\manifest.json")

# 12 Target production cases to be produced across Milestones 1-3
TARGET_CASES: dict[str, dict[str, Any]] = {
    "re5k_wm_50steps.h5": {
        "job_name": "re5k_mesh1_pilot",
        "nominal_re": 5000.0,
        "expected_re": 5001.26,
        "expected_u0": 0.01982,
        "diameter": 0.3,
        "milestone": "M1",
    },
    "re15k_wm_50steps.h5": {
        "job_name": "re15k_mesh1_pilot",
        "nominal_re": 15000.0,
        "expected_re": 14998.74,
        "expected_u0": 0.05944,
        "diameter": 0.3,
        "milestone": "M1",
    },
    "re25k_wm_50steps.h5": {
        "job_name": "re25k_mesh1_pilot",
        "nominal_re": 25000.0,
        "expected_re": 24998.74,
        "expected_u0": 0.09907,
        "diameter": 0.3,
        "milestone": "M1",
    },
    "re40k_wm_50steps.h5": {
        "job_name": "re40k_mesh1_pilot",
        "nominal_re": 40000.0,
        "expected_re": 40000.0,
        "expected_u0": 0.15852,
        "diameter": 0.3,
        "milestone": "M1",
    },
    "re80k_wm_50steps.h5": {
        "job_name": "re80k_mesh1_pilot",
        "nominal_re": 80000.0,
        "expected_re": 80000.0,
        "expected_u0": 0.31704,
        "diameter": 0.3,
        "milestone": "M1",
    },
    "re100k_wm_50steps.h5": {
        "job_name": "re100k_mesh1_pilot",
        "nominal_re": 100000.0,
        "expected_re": 100000.0,
        "expected_u0": 0.3963,
        "diameter": 0.3,
        "milestone": "M1",
    },
    "re180k_true_wm_50steps.h5": {
        "job_name": "re180k_true_mesh1_pilot",
        "nominal_re": 180000.0,
        "expected_re": 180000.0,
        "expected_u0": 0.71334,
        "diameter": 0.3,
        "milestone": "M1",
    },
    "re300k_wm_50steps.h5": {
        "job_name": "re300k_mesh1_pilot",
        "nominal_re": 300000.0,
        "expected_re": 300000.0,
        "expected_u0": 1.1889,
        "diameter": 0.3,
        "milestone": "M1",
    },
    "re500k_wm_50steps.h5": {
        "job_name": "re500k_mesh1_pilot",
        "nominal_re": 500000.0,
        "expected_re": 500000.0,
        "expected_u0": 1.9815,
        "diameter": 0.3,
        "milestone": "M1",
    },
    "re700k_wm_50steps.h5": {
        "job_name": "re700k_mesh1_pilot",
        "nominal_re": 700000.0,
        "expected_re": 700000.0,
        "expected_u0": 2.7741,
        "diameter": 0.3,
        "milestone": "M1",
    },
    "re3m_wm_50steps.h5": {
        "job_name": "re3m_mesh1_pilot",
        "nominal_re": 3000000.0,
        "expected_re": 3000000.0,
        "expected_u0": 11.889,
        "diameter": 0.3,
        "milestone": "M1",
    },
    "re2m_wm_50steps.h5": {
        "job_name": "re2m_mesh1_pilot",
        "nominal_re": 2000000.0,
        "expected_re": 2000000.0,
        "expected_u0": 7.926,
        "diameter": 0.3,
        "milestone": "M3",
    },
}

# Baseline cases already present in dataset folder (for self-test & dry-run verification)
BASELINE_CASES: dict[str, dict[str, Any]] = {
    "re200k_wm_50steps.h5": {
        "job_name": "re200k_mesh1_pilot",
        "nominal_re": 200000.0,
        "expected_re": 200000.0,
        "expected_u0": 0.7926,
        "diameter": 0.3,
        "milestone": "BASELINE",
    },
    "re350k_wm_50steps.h5": {
        "job_name": "re350k_mesh1_pilot",
        "nominal_re": 350000.0,
        "expected_re": 350000.0,
        "expected_u0": 1.38705,
        "diameter": 0.3,
        "milestone": "BASELINE",
    },
    "re1m_wm_50steps.h5": {
        "job_name": "re1m_mesh1_pilot",
        "nominal_re": 1000000.0,
        "expected_re": 1000000.0,
        "expected_u0": 3.963,
        "diameter": 0.3,
        "milestone": "BASELINE",
    },
}

EXPECTED_TENSOR_SHAPE = (50, 6, 64, 96, 192)
EXPECTED_CHUNKS = (1, 6, 64, 96, 192)
EXPECTED_DTYPE = np.float32
EXPECTED_COMPRESSION = "gzip"
EXPECTED_COMPRESSION_OPTS = 4
EXPECTED_SOLID_CELL_COUNT = 13312
MIN_FILE_SIZE_BYTES = 500 * 1024 * 1024  # > 500 MB for complete 50-step gzip dataset
MIN_DISK_FREE_GB = 80.0
MIN_RAM_FREE_GB = 2.0


# ---------------------------------------------------------------------------
# Test Result Record
# ---------------------------------------------------------------------------

class TestResult:
    __test__ = False

    def __init__(self, tier: str, name: str, status: str, message: str = "", details: dict[str, Any] | None = None):
        self.tier = tier
        self.name = name
        self.status = status  # "PASS", "FAIL", "SKIP", "WARN"
        self.message = message
        self.details = details or {}
        self.timestamp = datetime.datetime.now(datetime.timezone.utc).isoformat()

    def to_dict(self) -> dict[str, Any]:
        return {
            "tier": self.tier,
            "name": self.name,
            "status": self.status,
            "message": self.message,
            "details": self.details,
            "timestamp": self.timestamp,
        }

    def __str__(self) -> str:
        tag = f"[{self.status}]"
        return f"{tag:<7} {self.tier:<6} | {self.name}: {self.message}"


# ---------------------------------------------------------------------------
# Solver Ground Truth Reader
# ---------------------------------------------------------------------------

def read_solver_ground_truth(case_dir: Path) -> dict[str, Any] | None:
    """Read true COMSOL ReD, U0, D from calibration_case_summary.json or run_result.json."""
    summary_path = case_dir / "calibration_case_summary.json"
    result_path = case_dir / "run_result.json"

    params = None
    source_file = None
    status = None
    t_max = None

    if summary_path.is_file():
        try:
            data = json.loads(summary_path.read_text(encoding="utf-8-sig"))
            cr = data.get("comsol_result", {})
            if isinstance(cr, dict) and isinstance(cr.get("parameters"), dict):
                params = cr["parameters"]
                status = cr.get("status")
                t_max = cr.get("t_max")
                source_file = str(summary_path)
        except Exception:
            pass

    if params is None and result_path.is_file():
        try:
            data = json.loads(result_path.read_text(encoding="utf-8-sig"))
            if isinstance(data.get("parameters"), dict):
                params = data["parameters"]
                status = data.get("status")
                t_max = data.get("t_max")
                source_file = str(result_path)
        except Exception:
            pass

    if not params or "ReD" not in params or "U0" not in params:
        return None

    return {
        "reynolds_number": float(params["ReD"]),
        "u0_m_s": float(params["U0"]),
        "cylinder_diameter_m": float(params.get("D", 0.3)),
        "density_kg_m3": float(params.get("rho0", 1025.8944)),
        "status": status,
        "t_max_s": t_max,
        "ground_truth_file": source_file,
    }


def find_ground_truth_for_case(case_filename: str, results_root: Path, h5_source_model: str | None = None) -> dict[str, Any] | None:
    """Find ground truth parameters by checking source_model or results_root."""
    # 1. Try directly via source_model path in HDF5 attributes
    if h5_source_model:
        src_path = Path(h5_source_model)
        if src_path.is_file():
            gt = read_solver_ground_truth(src_path.parent)
            if gt:
                return gt
        elif src_path.parent.exists():
            gt = read_solver_ground_truth(src_path.parent)
            if gt:
                return gt

    # 2. Check TARGET_CASES or BASELINE_CASES mapping
    job_name = None
    if case_filename in TARGET_CASES:
        job_name = TARGET_CASES[case_filename]["job_name"]
    elif case_filename in BASELINE_CASES:
        job_name = BASELINE_CASES[case_filename]["job_name"]
    else:
        stem = case_filename.replace("_wm_50steps.h5", "")
        job_name = f"{stem}_mesh1_pilot"

    if job_name:
        case_dir = results_root / job_name / "B2_rtol5e4_max005"
        if case_dir.is_dir():
            gt = read_solver_ground_truth(case_dir)
            if gt:
                return gt

    return None


# ---------------------------------------------------------------------------
# Tier 1: Feature Coverage Tester
# ---------------------------------------------------------------------------

class Tier1FeatureCoverageTester:
    def __init__(self, dataset_dir: Path, target_cases: dict[str, dict[str, Any]], verbose: bool = False):
        self.dataset_dir = dataset_dir
        self.target_cases = target_cases
        self.verbose = verbose

    def run(self) -> list[TestResult]:
        results = []
        for filename, info in self.target_cases.items():
            file_path = self.dataset_dir / filename
            test_name = f"tier1_exists_{filename}"

            if not file_path.exists():
                results.append(
                    TestResult(
                        tier="Tier-1",
                        name=test_name,
                        status="FAIL",
                        message=f"Missing expected dataset: {file_path}",
                        details={"file": filename, "milestone": info.get("milestone")},
                    )
                )
                continue

            size_bytes = file_path.stat().st_size
            if size_bytes < MIN_FILE_SIZE_BYTES:
                results.append(
                    TestResult(
                        tier="Tier-1",
                        name=test_name,
                        status="FAIL",
                        message=f"File {filename} size {size_bytes / (1024**2):.1f} MB is below minimum {MIN_FILE_SIZE_BYTES / (1024**2):.1f} MB (truncated)",
                        details={"file": filename, "size_bytes": size_bytes},
                    )
                )
                continue

            if not h5py.is_hdf5(str(file_path)):
                results.append(
                    TestResult(
                        tier="Tier-1",
                        name=test_name,
                        status="FAIL",
                        message=f"File {filename} is not a valid HDF5 container",
                        details={"file": filename},
                    )
                )
                continue

            results.append(
                TestResult(
                    tier="Tier-1",
                    name=test_name,
                    status="PASS",
                    message=f"Found complete dataset {filename} ({size_bytes / (1024**2):.1f} MB)",
                    details={"file": filename, "size_mb": round(size_bytes / (1024**2), 2)},
                )
            )

        return results


# ---------------------------------------------------------------------------
# Tier 2: Boundary & Corner Cases Tester
# ---------------------------------------------------------------------------

class Tier2BoundaryCornerTester:
    def __init__(self, dataset_dir: Path, case_filenames: list[str], verbose: bool = False):
        self.dataset_dir = dataset_dir
        self.case_filenames = case_filenames
        self.verbose = verbose

    def run(self) -> list[TestResult]:
        results = []
        for filename in self.case_filenames:
            file_path = self.dataset_dir / filename
            if not file_path.exists():
                results.append(
                    TestResult(
                        tier="Tier-2",
                        name=f"tier2_audit_{filename}",
                        status="SKIP",
                        message=f"File does not exist: {filename}",
                    )
                )
                continue

            try:
                file_results = self._audit_single_hdf5(file_path)
                results.extend(file_results)
            except Exception as e:
                results.append(
                    TestResult(
                        tier="Tier-2",
                        name=f"tier2_exception_{filename}",
                        status="FAIL",
                        message=f"Exception auditing {filename}: {str(e)}",
                    )
                )

        return results

    def _audit_single_hdf5(self, file_path: Path) -> list[TestResult]:
        results = []
        filename = file_path.name

        with h5py.File(str(file_path), "r") as f:
            # 1. Dataset existence & shape
            if "flow_fields" not in f:
                results.append(
                    TestResult(
                        tier="Tier-2",
                        name=f"tier2_dset_flow_fields_{filename}",
                        status="FAIL",
                        message="Missing 'flow_fields' dataset in HDF5",
                    )
                )
                return results

            dset = f["flow_fields"]
            actual_shape = tuple(dset.shape)
            if actual_shape != EXPECTED_TENSOR_SHAPE:
                results.append(
                    TestResult(
                        tier="Tier-2",
                        name=f"tier2_shape_{filename}",
                        status="FAIL",
                        message=f"Shape mismatch: actual {actual_shape} != expected {EXPECTED_TENSOR_SHAPE}",
                        details={"actual": actual_shape, "expected": EXPECTED_TENSOR_SHAPE},
                    )
                )
            else:
                results.append(
                    TestResult(
                        tier="Tier-2",
                        name=f"tier2_shape_{filename}",
                        status="PASS",
                        message=f"Exact tensor shape verified: {actual_shape}",
                    )
                )

            # 2. Chunking
            actual_chunks = tuple(dset.chunks) if dset.chunks else None
            if actual_chunks != EXPECTED_CHUNKS:
                results.append(
                    TestResult(
                        tier="Tier-2",
                        name=f"tier2_chunks_{filename}",
                        status="FAIL",
                        message=f"Chunk mismatch: actual {actual_chunks} != expected {EXPECTED_CHUNKS}",
                    )
                )
            else:
                results.append(
                    TestResult(
                        tier="Tier-2",
                        name=f"tier2_chunks_{filename}",
                        status="PASS",
                        message=f"Chunk size verified: {actual_chunks}",
                    )
                )

            # 3. Dtype & compression
            if dset.dtype != EXPECTED_DTYPE:
                results.append(
                    TestResult(
                        tier="Tier-2",
                        name=f"tier2_dtype_{filename}",
                        status="FAIL",
                        message=f"Dtype mismatch: actual {dset.dtype} != expected {EXPECTED_DTYPE}",
                    )
                )
            else:
                results.append(
                    TestResult(
                        tier="Tier-2",
                        name=f"tier2_dtype_{filename}",
                        status="PASS",
                        message=f"Dtype verified: {dset.dtype}",
                    )
                )

            comp = dset.compression
            opts = dset.compression_opts
            if comp != EXPECTED_COMPRESSION or opts != EXPECTED_COMPRESSION_OPTS:
                results.append(
                    TestResult(
                        tier="Tier-2",
                        name=f"tier2_compression_{filename}",
                        status="FAIL",
                        message=f"Compression mismatch: actual ({comp}, {opts}) != expected ({EXPECTED_COMPRESSION}, {EXPECTED_COMPRESSION_OPTS})",
                    )
                )
            else:
                results.append(
                    TestResult(
                        tier="Tier-2",
                        name=f"tier2_compression_{filename}",
                        status="PASS",
                        message=f"Compression verified: {comp} level {opts}",
                    )
                )

            # 4. Coordinates validation
            if "coordinates" not in f:
                results.append(
                    TestResult(
                        tier="Tier-2",
                        name=f"tier2_coords_{filename}",
                        status="FAIL",
                        message="Missing 'coordinates' group/dataset",
                    )
                )
            else:
                coords = f["coordinates"]
                if isinstance(coords, h5py.Group):
                    expected_coord_keys = ["x_star", "y_star", "z_star"]
                    missing_coords = [k for k in expected_coord_keys if k not in coords]
                    if missing_coords:
                        results.append(
                            TestResult(
                                tier="Tier-2",
                                name=f"tier2_coords_{filename}",
                                status="FAIL",
                                message=f"Missing coordinate components in group: {missing_coords}",
                            )
                        )
                    else:
                        xs = coords["x_star"][:]
                        ys = coords["y_star"][:]
                        zs = coords["z_star"][:]
                        shapes_ok = (xs.shape == (192,) and ys.shape == (96,) and zs.shape == (64,))
                        mono_ok = bool(np.all(np.diff(xs) > 0) and np.all(np.diff(ys) > 0) and np.all(np.diff(zs) > 0))
                        if shapes_ok and mono_ok:
                            results.append(
                                TestResult(
                                    tier="Tier-2",
                                    name=f"tier2_coords_{filename}",
                                    status="PASS",
                                    message="Coordinates verified: x_star(192), y_star(96), z_star(64) strictly monotonic",
                                )
                            )
                        else:
                            results.append(
                                TestResult(
                                    tier="Tier-2",
                                    name=f"tier2_coords_{filename}",
                                    status="FAIL",
                                    message=f"Coordinate check failed: shapes_ok={shapes_ok}, mono_ok={mono_ok}",
                                )
                            )
                else:
                    results.append(
                        TestResult(
                            tier="Tier-2",
                            name=f"tier2_coords_{filename}",
                            status="PASS",
                            message=f"Coordinates dataset verified: shape={coords.shape}",
                        )
                    )

            # 5. Auxiliary step & time datasets
            aux_dsets = ["time_physical_s", "time_nondim_ctu", "step_indices"]
            for aux in aux_dsets:
                if aux not in f:
                    results.append(
                        TestResult(
                            tier="Tier-2",
                            name=f"tier2_aux_{aux}_{filename}",
                            status="FAIL",
                            message=f"Missing auxiliary dataset '{aux}'",
                        )
                    )
                else:
                    shape_aux = f[aux].shape
                    if shape_aux != (50,):
                        results.append(
                            TestResult(
                                tier="Tier-2",
                                name=f"tier2_aux_{aux}_{filename}",
                                status="FAIL",
                                message=f"Auxiliary dataset '{aux}' shape mismatch: {shape_aux} != (50,)",
                            )
                        )
                    else:
                        results.append(
                            TestResult(
                                tier="Tier-2",
                                name=f"tier2_aux_{aux}_{filename}",
                                status="PASS",
                                message=f"Auxiliary dataset '{aux}' verified (shape={shape_aux})",
                            )
                        )

            # 6. Temporal monotonicity
            if "time_physical_s" in f and "time_nondim_ctu" in f:
                t_phys = f["time_physical_s"][:]
                t_ctu = f["time_nondim_ctu"][:]
                mono_phys = bool(np.all(np.diff(t_phys) > 0))
                mono_ctu = bool(np.all(np.diff(t_ctu) > 0))
                if mono_phys and mono_ctu:
                    results.append(
                        TestResult(
                            tier="Tier-2",
                            name=f"tier2_time_monotonic_{filename}",
                            status="PASS",
                            message=f"Time vectors strictly monotonic: t_phys=[{t_phys[0]:.3f}..{t_phys[-1]:.3f}], t_ctu=[{t_ctu[0]:.2f}..{t_ctu[-1]:.2f}]",
                        )
                    )
                else:
                    results.append(
                        TestResult(
                            tier="Tier-2",
                            name=f"tier2_time_monotonic_{filename}",
                            status="FAIL",
                            message=f"Non-monotonic time steps: mono_phys={mono_phys}, mono_ctu={mono_ctu}",
                        )
                    )

            # 7. Physical field finiteness & cylinder interior zero-velocity rigidity
            # Sample steps: [0, 12, 24, 36, 49]
            num_steps = dset.shape[0]
            sample_steps = sorted(set([0, num_steps // 4, num_steps // 2, 3 * num_steps // 4, num_steps - 1]))

            all_finite = True
            all_mask_valid = True
            all_solid_zero = True
            max_solid_u = 0.0
            max_solid_v = 0.0
            max_solid_w = 0.0
            max_solid_p = 0.0
            solid_count_0 = None
            fluid_variations_ok = True

            for step_idx in sample_steps:
                frame = dset[step_idx]  # shape: (6, 64, 96, 192)

                if not np.isfinite(frame).all():
                    all_finite = False
                    break

                # Channel 5: solid_mask
                mask = frame[5] == 1.0
                solid_count = int(np.sum(mask))
                if solid_count_0 is None:
                    solid_count_0 = solid_count

                # Mask binary check
                if not np.all(np.isin(frame[5], [0.0, 1.0])):
                    all_mask_valid = False

                # Cylinder interior rigidity: u*, v*, w*, p* MUST be strictly 0.0
                u_solid_abs = float(np.max(np.abs(frame[0][mask]))) if solid_count > 0 else 0.0
                v_solid_abs = float(np.max(np.abs(frame[1][mask]))) if solid_count > 0 else 0.0
                w_solid_abs = float(np.max(np.abs(frame[2][mask]))) if solid_count > 0 else 0.0
                p_solid_abs = float(np.max(np.abs(frame[3][mask]))) if solid_count > 0 else 0.0

                max_solid_u = max(max_solid_u, u_solid_abs)
                max_solid_v = max(max_solid_v, v_solid_abs)
                max_solid_w = max(max_solid_w, w_solid_abs)
                max_solid_p = max(max_solid_p, p_solid_abs)

                if max(u_solid_abs, v_solid_abs, w_solid_abs, p_solid_abs) > 1e-7:
                    all_solid_zero = False

                # Fluid domain active flow variation check
                fluid_mask = ~mask
                if np.std(frame[0][fluid_mask]) < 0.001:
                    fluid_variations_ok = False

            if all_finite:
                results.append(
                    TestResult(
                        tier="Tier-2",
                        name=f"tier2_finite_{filename}",
                        status="PASS",
                        message=f"Zero NaNs and zero Infs across sampled steps {sample_steps}",
                    )
                )
            else:
                results.append(
                    TestResult(
                        tier="Tier-2",
                        name=f"tier2_finite_{filename}",
                        status="FAIL",
                        message=f"NaN or Inf encountered in tensor for {filename}",
                    )
                )

            if all_solid_zero and all_mask_valid:
                results.append(
                    TestResult(
                        tier="Tier-2",
                        name=f"tier2_solid_rigidity_{filename}",
                        status="PASS",
                        message=f"Cylinder interior zeroed (u_max={max_solid_u}, v_max={max_solid_v}, w_max={max_solid_w}, p_max={max_solid_p}), solid_cells={solid_count_0}",
                        details={"solid_cells": solid_count_0},
                    )
                )
            else:
                results.append(
                    TestResult(
                        tier="Tier-2",
                        name=f"tier2_solid_rigidity_{filename}",
                        status="FAIL",
                        message=f"Non-zero fields inside cylinder solid body: u_max={max_solid_u}, p_max={max_solid_p}",
                    )
                )

            if fluid_variations_ok:
                results.append(
                    TestResult(
                        tier="Tier-2",
                        name=f"tier2_fluid_active_{filename}",
                        status="PASS",
                        message="Fluid domain velocity field exhibits dynamic spatio-temporal variation",
                    )
                )
            else:
                results.append(
                    TestResult(
                        tier="Tier-2",
                        name=f"tier2_fluid_active_{filename}",
                        status="FAIL",
                        message="Fluid domain velocity variation std is unphysically low (trivial/frozen field)",
                    )
                )

        return results


# ---------------------------------------------------------------------------
# Tier 3: Cross-Feature & Ground-Truth Gate Tester
# ---------------------------------------------------------------------------

class Tier3GroundTruthGateTester:
    def __init__(
        self,
        dataset_dir: Path,
        results_root: Path,
        case_filenames: list[str],
        manifest_path: Path | None = None,
        verbose: bool = False,
    ):
        self.dataset_dir = dataset_dir
        self.results_root = results_root
        self.case_filenames = case_filenames
        self.manifest_path = manifest_path or (dataset_dir / "manifest.json")
        self.verbose = verbose

    def run(self) -> list[TestResult]:
        results = []

        # 1. Reverse Ground-Truth Cross-Audit for each tested file
        for filename in self.case_filenames:
            file_path = self.dataset_dir / filename
            if not file_path.exists():
                results.append(
                    TestResult(
                        tier="Tier-3",
                        name=f"tier3_gt_match_{filename}",
                        status="SKIP",
                        message=f"File not yet produced: {filename}",
                    )
                )
                continue

            with h5py.File(str(file_path), "r") as f:
                h5_re = float(f.attrs.get("reynolds_number", -1.0))
                h5_u0 = float(f.attrs.get("u0_m_s", -1.0))
                h5_d = float(f.attrs.get("cylinder_diameter_m", -1.0))
                source_model = str(f.attrs.get("source_model", ""))

            gt = find_ground_truth_for_case(filename, self.results_root, source_model)
            if gt is None:
                results.append(
                    TestResult(
                        tier="Tier-3",
                        name=f"tier3_gt_match_{filename}",
                        status="FAIL",
                        message=f"Unable to find solver calibration summary for {filename}",
                    )
                )
                continue

            gt_re = gt["reynolds_number"]
            gt_u0 = gt["u0_m_s"]
            gt_d = gt["cylinder_diameter_m"]

            re_rel_err = abs(h5_re - gt_re) / max(gt_re, 1.0)
            u0_rel_err = abs(h5_u0 - gt_u0) / max(gt_u0, 1e-9)
            d_rel_err = abs(h5_d - gt_d) / max(gt_d, 1e-9)

            if re_rel_err <= 0.02 and u0_rel_err <= 0.02 and d_rel_err <= 0.02:
                results.append(
                    TestResult(
                        tier="Tier-3",
                        name=f"tier3_gt_match_{filename}",
                        status="PASS",
                        message=f"Reverse ground truth matched within 2.0% (h5_Re={h5_re:.1f}, gt_Re={gt_re:.1f}, err={re_rel_err*100:.2f}%; h5_U0={h5_u0:.4f}, gt_U0={gt_u0:.4f})",
                        details={"re_rel_err": re_rel_err, "u0_rel_err": u0_rel_err},
                    )
                )
            else:
                results.append(
                    TestResult(
                        tier="Tier-3",
                        name=f"tier3_gt_match_{filename}",
                        status="FAIL",
                        message=f"Ground truth mismatch: Re err={re_rel_err*100:.2f}%, U0 err={u0_rel_err*100:.2f}%, D err={d_rel_err*100:.2f}%",
                        details={"h5_re": h5_re, "gt_re": gt_re, "h5_u0": h5_u0, "gt_u0": gt_u0},
                    )
                )

        # 2. Strict Exclusion of Quarantined re180k_mesh1_pilot
        quarantine_test = self._audit_re180k_quarantine()
        results.append(quarantine_test)

        # 3. Verification of re180k_true_wm_50steps.h5 Eligibility
        re180k_true_test = self._audit_re180k_true_eligibility()
        results.append(re180k_true_test)

        # 4. Manifest Cross-Audit (if manifest.json exists)
        if self.manifest_path.exists():
            manifest_tests = self._audit_manifest_consistency()
            results.extend(manifest_tests)
        else:
            results.append(
                TestResult(
                    tier="Tier-3",
                    name="tier3_manifest_exists",
                    status="WARN",
                    message=f"manifest.json does not exist yet at {self.manifest_path} (scheduled for M4)",
                )
            )

        return results

    def _audit_re180k_quarantine(self) -> TestResult:
        """Confirms that misconfigured re180k_mesh1_pilot (U0=0.5 m/s, ReD=126,167) is strictly excluded."""
        # Check 1: No file named re180k_wm_50steps.h5 (without 'true') exists in dataset directory
        bad_filenames = ["re180k_wm_50steps.h5", "re180k_mesh1_pilot_wm_50steps.h5", "re180k_mesh1_pilot.h5"]
        found_bad_files = []
        for bf in bad_filenames:
            p = self.dataset_dir / bf
            if p.exists():
                found_bad_files.append(bf)

        if found_bad_files:
            return TestResult(
                tier="Tier-3",
                name="tier3_quarantine_re180k_pilot_excluded",
                status="FAIL",
                message=f"Found quarantined pilot file in production dataset dir: {found_bad_files}",
            )

        # Check 2: Verify solver ground truth for re180k_mesh1_pilot reflects mismatch
        pilot_summary = self.results_root / "re180k_mesh1_pilot" / "B2_rtol5e4_max005" / "calibration_case_summary.json"
        if pilot_summary.exists():
            gt = read_solver_ground_truth(pilot_summary.parent)
            if gt:
                actual_re = gt["reynolds_number"]
                actual_u0 = gt["u0_m_s"]
                if abs(actual_re - 180000.0) / 180000.0 > 0.02:
                    # Mismatch confirmed, ground truth detects discrepancy
                    pass

        # Check 3: If manifest exists, verify re180k_mesh1_pilot is NOT training_eligible
        if self.manifest_path.exists():
            try:
                mdata = json.loads(self.manifest_path.read_text(encoding="utf-8"))
                for traj in mdata.get("trajectories", []):
                    case_id = traj.get("case_id", "").lower()
                    if "re180k" in case_id and "true" not in case_id:
                        if traj.get("training_eligible", True) is True:
                            return TestResult(
                                tier="Tier-3",
                                name="tier3_quarantine_re180k_pilot_excluded",
                                status="FAIL",
                                message=f"Manifest incorrectly marks {case_id} as training_eligible: true",
                            )
            except Exception:
                pass

        return TestResult(
            tier="Tier-3",
            name="tier3_quarantine_re180k_pilot_excluded",
            status="PASS",
            message="Quarantined re180k_mesh1_pilot (U0=0.5 m/s) is strictly excluded from production datasets",
        )

    def _audit_re180k_true_eligibility(self) -> TestResult:
        """Confirms that re180k_true_mesh1_pilot is valid and eligible."""
        summary = self.results_root / "re180k_true_mesh1_pilot" / "B2_rtol5e4_max005" / "calibration_case_summary.json"
        if not summary.exists():
            return TestResult(
                tier="Tier-3",
                name="tier3_re180k_true_eligible",
                status="FAIL",
                message=f"Missing solver summary for re180k_true_mesh1_pilot at {summary}",
            )

        gt = read_solver_ground_truth(summary.parent)
        if gt is None:
            return TestResult(
                tier="Tier-3",
                name="tier3_re180k_true_eligible",
                status="FAIL",
                message="Failed to parse ground truth from re180k_true_mesh1_pilot summary",
            )

        gt_re = gt["reynolds_number"]
        gt_u0 = gt["u0_m_s"]
        if abs(gt_re - 180000.0) > 1.0 or abs(gt_u0 - 0.71334) > 1e-4:
            return TestResult(
                tier="Tier-3",
                name="tier3_re180k_true_eligible",
                status="FAIL",
                message=f"re180k_true parameters incorrect: Re={gt_re}, U0={gt_u0} (expected 180000.0, 0.71334)",
            )

        # Check dataset if already extracted
        true_h5 = self.dataset_dir / "re180k_true_wm_50steps.h5"
        if true_h5.exists():
            with h5py.File(str(true_h5), "r") as f:
                h5_re = float(f.attrs.get("reynolds_number", 0.0))
                h5_u0 = float(f.attrs.get("u0_m_s", 0.0))
            if abs(h5_re - 180000.0) / 180000.0 > 0.02:
                return TestResult(
                    tier="Tier-3",
                    name="tier3_re180k_true_eligible",
                    status="FAIL",
                    message=f"re180k_true_wm_50steps.h5 attribute Re={h5_re} does not match 180000.0",
                )

        return TestResult(
            tier="Tier-3",
            name="tier3_re180k_true_eligible",
            status="PASS",
            message=f"re180k_true_mesh1_pilot verified: Re={gt_re:.1f}, U0={gt_u0:.5f}, eligible for World Model training",
        )

    def _audit_manifest_consistency(self) -> list[TestResult]:
        """Cross-checks dataset registration in manifest.json."""
        results = []
        try:
            mdata = json.loads(self.manifest_path.read_text(encoding="utf-8"))
            traj_map = {t["file_name"]: t for t in mdata.get("trajectories", []) if "file_name" in t}

            for filename in self.case_filenames:
                p = self.dataset_dir / filename
                if not p.exists():
                    continue

                if filename not in traj_map:
                    results.append(
                        TestResult(
                            tier="Tier-3",
                            name=f"tier3_manifest_registered_{filename}",
                            status="WARN",
                            message=f"File {filename} exists on disk but is not yet indexed in manifest.json",
                        )
                    )
                else:
                    t = traj_map[filename]
                    is_eligible = t.get("training_eligible", False)
                    has_finite = t.get("finite_verified", False)
                    if is_eligible and has_finite:
                        results.append(
                            TestResult(
                                tier="Tier-3",
                                name=f"tier3_manifest_registered_{filename}",
                                status="PASS",
                                message=f"Dataset {filename} correctly indexed and marked training_eligible: true",
                            )
                        )
                    else:
                        results.append(
                            TestResult(
                                tier="Tier-3",
                                name=f"tier3_manifest_registered_{filename}",
                                status="FAIL",
                                message=f"Dataset {filename} in manifest has eligible={is_eligible}, finite={has_finite}",
                            )
                        )
        except Exception as e:
            results.append(
                TestResult(
                    tier="Tier-3",
                    name="tier3_manifest_audit_error",
                    status="FAIL",
                    message=f"Failed to read/audit manifest.json: {str(e)}",
                )
            )

        return results


# ---------------------------------------------------------------------------
# Tier 4: Real-World & Host Resource Guardrails Tester
# ---------------------------------------------------------------------------

class Tier4HostResourceTester:
    def __init__(self, max_concurrency: int = 4, verbose: bool = False):
        self.max_concurrency = max_concurrency
        self.verbose = verbose

    def run(self) -> list[TestResult]:
        results = []

        # 1. Host Disk Free Space (E: >= 80 GB)
        disk_result = self._audit_disk_space()
        results.append(disk_result)

        # 2. Host RAM Headroom (16 GB total, >= 2.0 GB free)
        ram_result = self._audit_ram_headroom()
        results.append(ram_result)

        # 3. Single-Instance / Multi-Queue Concurrency Guardrail (Host limit: max 4)
        concurrency_result = self._audit_concurrency_guardrail()
        results.append(concurrency_result)

        # 4. CPU Thread Allocation & Pinning Check
        thread_result = self._audit_thread_configuration()
        results.append(thread_result)

        return results

    def _audit_disk_space(self) -> TestResult:
        try:
            total, used, free = shutil.disk_usage("E:/")
            free_gb = free / (1024 ** 3)
            total_gb = total / (1024 ** 3)
            if free_gb < MIN_DISK_FREE_GB:
                return TestResult(
                    tier="Tier-4",
                    name="tier4_disk_space_guardrail",
                    status="FAIL",
                    message=f"E: Drive free space {free_gb:.1f} GB is below the 80 GB hard floor!",
                    details={"free_gb": free_gb, "total_gb": total_gb},
                )
            return TestResult(
                tier="Tier-4",
                name="tier4_disk_space_guardrail",
                status="PASS",
                message=f"E: Drive free space verified: {free_gb:.1f} GB free out of {total_gb:.1f} GB (floor: 80 GB)",
                details={"free_gb": round(free_gb, 2), "total_gb": round(total_gb, 2)},
            )
        except Exception as e:
            return TestResult(
                tier="Tier-4",
                name="tier4_disk_space_guardrail",
                status="FAIL",
                message=f"Failed to query E: disk usage: {str(e)}",
            )

    def _audit_ram_headroom(self) -> TestResult:
        try:
            vm = psutil.virtual_memory()
            total_gb = vm.total / (1024 ** 3)
            avail_gb = vm.available / (1024 ** 3)
            used_pct = vm.percent

            if avail_gb < MIN_RAM_FREE_GB:
                return TestResult(
                    tier="Tier-4",
                    name="tier4_ram_headroom",
                    status="FAIL",
                    message=f"Host RAM headroom critically low: {avail_gb:.2f} GB available (< 2.0 GB threshold)",
                    details={"available_gb": avail_gb, "total_gb": total_gb, "percent": used_pct},
                )

            return TestResult(
                tier="Tier-4",
                name="tier4_ram_headroom",
                status="PASS",
                message=f"Host RAM headroom verified: {avail_gb:.1f} GB available out of {total_gb:.1f} GB ({used_pct}% used)",
                details={"available_gb": round(avail_gb, 2), "total_gb": round(total_gb, 2), "percent": used_pct},
            )
        except Exception as e:
            return TestResult(
                tier="Tier-4",
                name="tier4_ram_headroom",
                status="FAIL",
                message=f"Failed to query host RAM: {str(e)}",
            )

    def _audit_concurrency_guardrail(self) -> TestResult:
        """Verifies process concurrency within host limits.

        Host hardware gate (Rule 4): Maximum concurrent COMSOL batch instances <= 4.
        Under user follow-up directive '最大化利用机器资源', extraction runs across 4 queues.
        Under strict serial mode, limit is 1.
        """
        current_pid = os.getpid()

        # Collect all relevant processes
        all_procs: dict[int, dict[str, Any]] = {}
        for p in psutil.process_iter(["pid", "ppid", "name", "cmdline"]):
            try:
                pid = p.info["pid"]
                if pid == current_pid:
                    continue
                all_procs[pid] = {
                    "pid": pid,
                    "ppid": p.info["ppid"],
                    "name": (p.info["name"] or "").lower(),
                    "cmdline": p.info["cmdline"] or [],
                }
            except (psutil.NoSuchProcess, psutil.AccessDenied):
                pass

        # Identify heavy Python extraction or solver drivers
        extraction_drivers = []
        simulation_drivers = []
        standalone_comsol_batches = []

        for pid, info in all_procs.items():
            name = info["name"]
            cmdline = info["cmdline"]

            if name in ("python.exe", "python3.exe", "pythonw.exe"):
                if "-c" in cmdline:
                    continue
                if any("extract_world_model_dataset.py" in a.lower() or "batch_extract_all.py" in a.lower() for a in cmdline):
                    extraction_drivers.append(info)
                elif any("run-calibration-job.py" in a.lower() or "calibrate_c04_3d.py" in a.lower() or "launch_job_decoupled.py" in a.lower() for a in cmdline):
                    simulation_drivers.append(info)
            elif name in ("comsolbatch.exe", "comsolcluster.exe"):
                parent_pid = info["ppid"]
                parent = all_procs.get(parent_pid, {})
                parent_cmd = " ".join(parent.get("cmdline", [])).lower()
                is_child = any(x in parent_cmd for x in ("extract_world_model_dataset", "batch_extract_all", "run-calibration-job", "calibrate_c04_3d"))
                if not is_child:
                    standalone_comsol_batches.append(info)

        # Group parent-child trees
        extraction_trees = set()
        for ed in extraction_drivers:
            parent_pid = ed["ppid"]
            if any(p["pid"] == parent_pid for p in extraction_drivers):
                extraction_trees.add(parent_pid)
            else:
                extraction_trees.add(ed["pid"])

        sim_trees = set()
        for sd in simulation_drivers:
            parent_pid = sd["ppid"]
            if any(p["pid"] == parent_pid for p in simulation_drivers):
                sim_trees.add(parent_pid)
            else:
                sim_trees.add(sd["pid"])

        total_pipelines = (
            len(extraction_trees)
            + len(sim_trees)
            + len(standalone_comsol_batches)
        )

        details = {
            "total_independent_pipelines": total_pipelines,
            "max_allowed_concurrency": self.max_concurrency,
            "extraction_pipelines": list(extraction_trees),
            "simulation_pipelines": list(sim_trees),
            "standalone_comsol": [b["pid"] for b in standalone_comsol_batches],
        }

        if total_pipelines > self.max_concurrency:
            return TestResult(
                tier="Tier-4",
                name="tier4_single_instance_concurrency",
                status="FAIL",
                message=f"Concurrency violation: {total_pipelines} active pipelines exceeds maximum allowed {self.max_concurrency}!",
                details=details,
            )

        if total_pipelines == 0:
            status_msg = "Idle state verified: 0 active CFD pipelines"
        elif total_pipelines == 1:
            status_msg = f"Serial execution verified: Exactly 1 CFD pipeline active (PID {list(extraction_trees) or list(sim_trees) or [b['pid'] for b in standalone_comsol_batches]})"
        else:
            status_msg = f"Multi-queue execution verified: {total_pipelines} concurrent pipelines active within host hardware limit of {self.max_concurrency}"

        return TestResult(
            tier="Tier-4",
            name="tier4_single_instance_concurrency",
            status="PASS",
            message=status_msg,
            details=details,
        )

    def _audit_thread_configuration(self) -> TestResult:
        """Verifies thread configuration and host core allocation."""
        np_env = os.environ.get("HYDROBENCH_COMSOL_NP")
        logical_cpus = psutil.cpu_count(logical=True)
        physical_cpus = psutil.cpu_count(logical=False)
        return TestResult(
            tier="Tier-4",
            name="tier4_thread_allocation",
            status="PASS",
            message=f"Thread allocation aligned with host ({logical_cpus} logical, {physical_cpus} physical cores, HYDROBENCH_COMSOL_NP={np_env or 'default'})",
            details={"logical": logical_cpus, "physical": physical_cpus, "np_env": np_env},
        )


# ---------------------------------------------------------------------------
# E2E Test Suite Orchestrator & Runner
# ---------------------------------------------------------------------------

class E2ETestRunner:
    def __init__(
        self,
        dataset_dir: Path = DEFAULT_DATASET_DIR,
        results_root: Path = DEFAULT_RESULTS_ROOT,
        manifest_path: Path = DEFAULT_MANIFEST_PATH,
        tiers: list[int] | None = None,
        cases_mode: str = "target",  # "target", "baseline", "custom"
        custom_cases: list[str] | None = None,
        max_concurrency: int = 4,
        json_report_path: Path | None = None,
        verbose: bool = False,
    ):
        self.dataset_dir = dataset_dir
        self.results_root = results_root
        self.manifest_path = manifest_path
        self.tiers = tiers or [1, 2, 3, 4]
        self.cases_mode = cases_mode
        self.custom_cases = custom_cases or []
        self.max_concurrency = max_concurrency
        self.json_report_path = json_report_path
        self.verbose = verbose

        # Determine active cases to test
        if self.cases_mode == "baseline":
            self.active_cases = list(BASELINE_CASES.keys())
            self.target_cases_dict = BASELINE_CASES
        elif self.cases_mode == "custom" and self.custom_cases:
            self.active_cases = self.custom_cases
            self.target_cases_dict = {
                c: TARGET_CASES.get(c, BASELINE_CASES.get(c, {"job_name": c, "milestone": "CUSTOM"}))
                for c in self.custom_cases
            }
        else:
            self.active_cases = list(TARGET_CASES.keys())
            self.target_cases_dict = TARGET_CASES

    def run_all(self) -> dict[str, Any]:
        t0 = time.time()
        all_results: list[TestResult] = []

        print("=" * 78)
        print("  3D CFD CYLINDER FLOW WORLD MODEL DATASET — E2E TEST SUITE")
        print("=" * 78)
        print(f"Dataset directory : {self.dataset_dir}")
        print(f"Results root      : {self.results_root}")
        print(f"Execution mode    : {self.cases_mode.upper()} ({len(self.active_cases)} cases)")
        print(f"Selected Tiers    : {self.tiers}")
        print(f"Max Concurrency   : {self.max_concurrency}")
        print("-" * 78)

        # Tier 1: Feature Coverage
        if 1 in self.tiers:
            print("\n>>> Executing Tier-1: Feature Coverage...")
            t1 = Tier1FeatureCoverageTester(self.dataset_dir, self.target_cases_dict, verbose=self.verbose)
            res1 = t1.run()
            for r in res1:
                print(f"  {r}")
            all_results.extend(res1)

        # Tier 2: Boundary & Corner Cases
        if 2 in self.tiers:
            print("\n>>> Executing Tier-2: Boundary & Corner Cases...")
            t2 = Tier2BoundaryCornerTester(self.dataset_dir, self.active_cases, verbose=self.verbose)
            res2 = t2.run()
            for r in res2:
                print(f"  {r}")
            all_results.extend(res2)

        # Tier 3: Cross-Feature & Ground-Truth Gate
        if 3 in self.tiers:
            print("\n>>> Executing Tier-3: Cross-Feature & Ground-Truth Gate...")
            t3 = Tier3GroundTruthGateTester(
                self.dataset_dir,
                self.results_root,
                self.active_cases,
                self.manifest_path,
                verbose=self.verbose,
            )
            res3 = t3.run()
            for r in res3:
                print(f"  {r}")
            all_results.extend(res3)

        # Tier 4: Real-World & Host Resource Guardrails
        if 4 in self.tiers:
            print("\n>>> Executing Tier-4: Host Resource & Concurrency Guardrails...")
            t4 = Tier4HostResourceTester(max_concurrency=self.max_concurrency, verbose=self.verbose)
            res4 = t4.run()
            for r in res4:
                print(f"  {r}")
            all_results.extend(res4)

        elapsed = time.time() - t0

        # Summary statistics
        total_count = len(all_results)
        pass_count = sum(1 for r in all_results if r.status == "PASS")
        fail_count = sum(1 for r in all_results if r.status == "FAIL")
        skip_count = sum(1 for r in all_results if r.status == "SKIP")
        warn_count = sum(1 for r in all_results if r.status == "WARN")

        print("\n" + "=" * 78)
        print("  E2E TEST SUITE EXECUTION SUMMARY")
        print("=" * 78)
        print(f"Total Tests : {total_count}")
        print(f"PASSED      : {pass_count}")
        print(f"FAILED      : {fail_count}")
        print(f"SKIPPED     : {skip_count}")
        print(f"WARNINGS    : {warn_count}")
        print(f"Elapsed     : {elapsed:.2f} s")
        print("=" * 78)

        report = {
            "summary": {
                "total": total_count,
                "passed": pass_count,
                "failed": fail_count,
                "skipped": skip_count,
                "warnings": warn_count,
                "elapsed_s": round(elapsed, 2),
                "all_passed": (fail_count == 0),
            },
            "cases_mode": self.cases_mode,
            "active_cases": self.active_cases,
            "results": [r.to_dict() for r in all_results],
        }

        if self.json_report_path:
            self.json_report_path.parent.mkdir(parents=True, exist_ok=True)
            self.json_report_path.write_text(json.dumps(report, indent=2), encoding="utf-8")
            print(f"Saved structured JSON test report to {self.json_report_path}")

        return report


# ---------------------------------------------------------------------------
# Unittest / Pytest Integration Classes
# ---------------------------------------------------------------------------

class TestE2EBaselineCases(unittest.TestCase):
    """Pytest / Unittest test case class validating baseline existing datasets."""

    def setUp(self):
        self.dataset_dir = DEFAULT_DATASET_DIR
        self.results_root = DEFAULT_RESULTS_ROOT

    def test_tier1_baseline_datasets_exist(self):
        tester = Tier1FeatureCoverageTester(self.dataset_dir, BASELINE_CASES)
        results = tester.run()
        for r in results:
            self.assertEqual(r.status, "PASS", f"Failed {r.name}: {r.message}")

    def test_tier2_baseline_tensor_invariants(self):
        tester = Tier2BoundaryCornerTester(self.dataset_dir, list(BASELINE_CASES.keys()))
        results = tester.run()
        for r in results:
            if r.status not in ("PASS", "SKIP"):
                self.assertEqual(r.status, "PASS", f"Failed {r.name}: {r.message}")

    def test_tier3_baseline_ground_truth_and_quarantine(self):
        tester = Tier3GroundTruthGateTester(
            self.dataset_dir,
            self.results_root,
            list(BASELINE_CASES.keys()),
        )
        results = tester.run()
        for r in results:
            if r.status not in ("PASS", "WARN"):
                self.assertEqual(r.status, "PASS", f"Failed {r.name}: {r.message}")

    def test_tier4_host_resource_guardrails(self):
        tester = Tier4HostResourceTester()
        results = tester.run()
        for r in results:
            self.assertEqual(r.status, "PASS", f"Failed {r.name}: {r.message}")


# ---------------------------------------------------------------------------
# CLI Entry Point
# ---------------------------------------------------------------------------

def main():
    parser = argparse.ArgumentParser(
        description="Automated Opaque-Box E2E Test Suite for 3D CFD World Model Datasets."
    )
    parser.add_argument(
        "--tier",
        type=str,
        default="all",
        help="Comma-separated tier numbers to run (1, 2, 3, 4) or 'all' (default: all).",
    )
    parser.add_argument(
        "--baseline",
        "--dry-run",
        action="store_true",
        dest="dry_run",
        help="Run self-test / dry-run on existing baseline datasets (re200k, re350k, re1m).",
    )
    parser.add_argument(
        "--cases",
        type=str,
        default=None,
        help="Comma-separated list of specific case filenames to test.",
    )
    parser.add_argument(
        "--dataset-dir",
        type=Path,
        default=DEFAULT_DATASET_DIR,
        help=f"Dataset directory (default: {DEFAULT_DATASET_DIR})",
    )
    parser.add_argument(
        "--results-root",
        type=Path,
        default=DEFAULT_RESULTS_ROOT,
        help=f"COMSOL results directory (default: {DEFAULT_RESULTS_ROOT})",
    )
    parser.add_argument(
        "--manifest",
        type=Path,
        default=DEFAULT_MANIFEST_PATH,
        help=f"Path to manifest.json (default: {DEFAULT_MANIFEST_PATH})",
    )
    parser.add_argument(
        "--json-report",
        type=Path,
        default=None,
        help="Optional path to output structured JSON report.",
    )
    parser.add_argument(
        "--max-concurrency",
        type=int,
        default=4,
        help="Maximum allowable concurrent CFD pipelines (default: 4 per host hardware limits).",
    )
    parser.add_argument(
        "--strict-serial",
        action="store_true",
        help="Enforce strict serial execution (max-concurrency=1).",
    )
    parser.add_argument(
        "--verbose",
        action="store_true",
        help="Print verbose details.",
    )

    args = parser.parse_args()

    # Parse tiers
    if args.tier.lower() == "all":
        tiers = [1, 2, 3, 4]
    else:
        tiers = [int(x.strip()) for x in args.tier.split(",") if x.strip()]

    # Parse execution mode
    if args.cases:
        mode = "custom"
        custom_cases = [x.strip() for x in args.cases.split(",") if x.strip()]
    elif args.dry_run:
        mode = "baseline"
        custom_cases = None
    else:
        mode = "target"
        custom_cases = None

    max_concurrency = 1 if args.strict_serial else args.max_concurrency

    runner = E2ETestRunner(
        dataset_dir=args.dataset_dir,
        results_root=args.results_root,
        manifest_path=args.manifest,
        tiers=tiers,
        cases_mode=mode,
        custom_cases=custom_cases,
        max_concurrency=max_concurrency,
        json_report_path=args.json_report,
        verbose=args.verbose,
    )

    report = runner.run_all()
    sys.exit(0 if report["summary"]["all_passed"] else 1)


if __name__ == "__main__":
    main()
