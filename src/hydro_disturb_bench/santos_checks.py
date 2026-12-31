r"""Screen Santos CFD-02 native probe exports and SI fields. No training certification.

    python santos_checks.py smoke trial.csv --h5 trial.h5
    python santos_checks.py warmup spin.csv --out spin.json
    python santos_checks.py capture kept.csv --mesh fine.csv --half half.csv \
        --expanded wider.csv --h5 roi64.h5 --h5 roi128.h5 --out checks.json

Each CSV has six rows per time, one per P1..P6. The last four columns repeat
positive inlet mass, forward outlet mass, reverse outlet mass (kg/s) and
maximum wall y+ at that time. Capture files start at the warm-up end. For
reset time use --offset with the warm-up duration for CSV. HDF5 always uses
absolute seconds as written by santos_export.py.
Use --wall-treatment automatic for SST with automatic wall treatment and
spf.Delta_wPlus. A maximum alone cannot certify the local wall resolution.
Exit 0 indicates only that the requested screen ran without hard failures
(smoke checks structure only), 1 a failed screen and 2 invalid inputs.
"""

from __future__ import annotations

import argparse
import csv
import hashlib
import json
from pathlib import Path

import numpy as np

DT = 0.05
POINTS = tuple(f"P{i}" for i in range(1, 7))
COLUMNS = "t,id,u,v,w,p,k,omega,inflow,outflow,backflow,yplus".split(",")
NEAR_ZERO = 1e-6  # m/s, screening floor for the nominal 1 m/s condition


def require(condition, message):
    if not condition:
        raise ValueError(message)


def read_probes(path):
    """Validate every row before grouping; keep native time order at each probe."""
    traces = {name: [] for name in POINTS}
    with Path(path).open(encoding="utf-8-sig", newline="") as stream:
        reader = csv.reader(stream, strict=True)
        require(next(reader, []) == COLUMNS, f"{path}: expected {','.join(COLUMNS)}")
        for line, row in enumerate(reader, 2):
            require(len(row) == len(COLUMNS) and row[1] in traces, f"{path}:{line}: invalid row")
            traces[row[1]].append([float(row[0]), *map(float, row[2:])])
    counts = [len(trace) for trace in traces.values()]
    require(min(counts) >= 2 and len(set(counts)) == 1, f"{path}: incomplete probes {counts}")
    raw = np.stack(list(traces.values()), axis=1)
    require(np.isfinite(raw).all(), f"{path}: nonfinite CSV value")
    t = raw[:, 0, 0]
    expected = t[0] + DT * np.arange(len(t))
    require(
        t[0] >= 0 and np.allclose(raw[:, :, 0], expected[:, None], rtol=0, atol=1e-8),
        f"{path}: timestamps must be consecutive and synchronized at 20 Hz",
    )
    values = raw[:, :, 1:7]
    require(
        (values[:, :, 4] >= 0).all() and (values[:, :, 5] > 0).all(),
        f"{path}: need k >= 0 and omega > 0",
    )
    shared = raw[:, 0, 7:]
    require(
        np.allclose(raw[:, :, 7:], shared[:, None], rtol=1e-10, atol=1e-12),
        f"{path}: mass rates and wall maximum must match across P1..P6",
    )
    require(
        (shared >= 0).all() and (shared[:, 0] > 0).all(),
        f"{path}: use nonnegative mass rates, positive inflow and nonnegative y+",
    )
    return t, values, shared


def probe_metrics(values):
    result = {}
    for i, name in enumerate(POINTS):
        mean = values[:, i, :3].mean(axis=0)
        k = float(values[:, i, 4].mean())
        speed = np.linalg.norm(mean)
        result[name] = {
            "velocity_mean_m_s": mean.tolist(),
            "velocity_rms_fluctuation_m_s": values[:, i, :3].std(axis=0).tolist(),
            "mean_k_m2_s2": k,
            "model_intensity_fraction": float(np.sqrt(2 * k / 3) / speed)
            if speed > NEAR_ZERO
            else None,
        }
    return result


def wake_stability(values):
    # Use disjoint windows (end-20, end-10] and (end-10, end].
    n = round(10 / DT)
    wake = values[-2 * n :, 3:, 0].reshape(2, n, 3)
    means, rms = wake.mean(axis=1), wake.std(axis=1)
    delta = abs(means[1] - means[0])
    drift = abs(rms[1] - rms[0])
    return {
        "windows": "(end-20, end-10], (end-10, end] s",
        "points": list(POINTS[3:]),
        "u_mean_m_s": means.tolist(),
        "u_mean_change_m_s": delta.tolist(),
        "u_rms_m_s": rms.tolist(),
        "u_rms_change_m_s": drift.tolist(),
        "amplitude_rule": "screen only, change <= max(2% of previous RMS, 1e-6 m/s)",
        "stable": bool(
            (delta < 0.02 - 1e-13).all() and (drift <= np.maximum(0.02 * rms[0], NEAR_ZERO)).all()
        ),
    }


def screen_probes(path, stage, offset=0, wall_treatment="resolved"):
    require(wall_treatment in ("resolved", "automatic"), "unknown wall treatment")
    t, values, shared = read_probes(path)
    require(np.isfinite(offset) and offset >= 0, "invalid time offset")
    if stage == "warmup":
        require(
            t[0] == 0 and offset == 0 and len(t) >= 601 and (len(t) - 1) % 200 == 0,
            "warmup must run from 0 to 30 + 10*n seconds",
        )
    elif stage == "capture":
        require(offset == 0 or t[0] == 0, "use --offset only when capture time restarts at zero")
        start = t[0] + offset
        require(
            start >= 30 - 1e-8 and abs(start - 10 * round(start / 10)) < 1e-8 and len(t) >= 1201,
            "capture needs a 30 + 10*n s warmup and at least 1201 frames",
        )
    elif stage != "smoke":
        raise ValueError(f"unknown stage {stage}")

    inflow, outflow, reverse, yplus = shared.T
    incoming = inflow + reverse
    imbalance = abs(outflow - incoming) / incoming
    issues = []
    if imbalance.max() >= 0.01 - 1e-13:
        issues.append("mass_imbalance_ge_1_percent")
    if wall_treatment == "automatic":
        issues.append("automatic_wall_distribution_review_required")
    elif yplus.max() > 1:
        issues.append("wall_yplus_gt_1")
    if yplus.max() == 0:
        issues.append("wall_yplus_all_zero_check_source")
    result = {
        "csv": str(path),
        "sha256": hashlib.sha256(Path(path).read_bytes()).hexdigest(),
        "probe_values_sha256": hashlib.sha256(values.astype("<f8").tobytes()).hexdigest(),
        "frames": len(t),
        "interval_s": DT,
        "absolute_time_range_s": [t[0] + offset, t[-1] + offset],
        "probe_stats": probe_metrics(values),
        "max_mass_imbalance_fraction": float(imbalance.max()),
        "worst_mass_time_s": float(t[imbalance.argmax()] + offset),
        "max_reverse_kg_s": float(reverse.max()),
        "max_reverse_fraction_total_inflow": float((reverse / incoming).max()),
        "max_wall_yplus": float(yplus.max()),
        "wall_treatment": wall_treatment,
        "issues": issues,
    }
    if stage == "warmup":
        result["wake"] = wake_stability(values)
        if not result["wake"]["stable"]:
            issues.append("extend_warmup_10_s")
    if stage == "capture" and np.all(values[:, 3:, :3] == values[0, 3:, :3]):
        issues.append("static_wake_probes")
    return result, t, values


def sensitivity(base, other):
    """Absolute changes near zero stay available for review without a spurious pass."""
    report = {}
    exceeds = False
    check_absolute = False
    for name in POINTS:
        report[name] = {}
        for key in ("velocity_mean_m_s", "velocity_rms_fluctuation_m_s"):
            a = np.asarray(base[name][key])
            b = np.asarray(other[name][key])
            diff = abs(a - b)
            relative = [
                float(d / abs(v)) if abs(v) > NEAR_ZERO else None
                for d, v in zip(diff, a, strict=True)
            ]
            exceeds |= any(v is not None and v >= 0.05 - 1e-13 for v in relative)
            check_absolute |= bool(((abs(a) <= NEAR_ZERO) & (diff > NEAR_ZERO)).any())
            report[name][key] = {"absolute": diff.tolist(), "relative_to_base": relative}
    return {
        "changes": report,
        "exceeds_or_equals_5_percent": exceeds,
        "review_near_zero_changes": check_absolute,
        "near_zero_reference_m_s": NEAR_ZERO,
        "null_relative": "review absolute change",
    }


def persistence(flow, mask, wake):
    """Single pass by z chunk. Retain <=100 slabs and reduce errors in FP64."""
    n = len(flow)
    lags = [step for step in (1, 20, 60, 100) if step < n]
    points = int(mask.sum())
    nwake = int(np.count_nonzero(mask & wake))
    require(nwake > 0 and lags, "need wake fluid and at least two frames")
    sums = np.zeros((len(lags), 2, 4))
    changed = np.zeros(n - 1, dtype=bool)
    # santos_export writes 65,536 cells per chunk (at most 100 MiB in the ring).
    depth = min(
        (getattr(flow, "chunks", None) or flow.shape)[2],
        max(1, 65536 // (mask.shape[1] * mask.shape[2])),
    )
    for first in range(0, len(mask), depth):
        slab = slice(first, first + depth)
        ring = [None] * max(lags)
        cells = mask[slab]
        wake_cells = wake[slab][cells]
        for i in range(n):
            frame = np.ascontiguousarray(flow[i, :, slab][:, cells])
            require(np.isfinite(frame).all(), f"nonfinite flow in fluid at frame {i}")
            for j, lag in enumerate(lags):
                if i < lag:
                    continue
                delta = np.subtract(frame, ring[(i - lag) % len(ring)], dtype=np.float64)
                np.square(delta, out=delta)
                energy = delta.sum(axis=1)
                sums[j, 0] += energy
                sums[j, 1] += np.sum(delta, axis=1, where=wake_cells)
                if lag == 1:
                    changed[i - 1] |= energy.any()
            ring[i % len(ring)] = frame
    return {
        "fluid_cells": points,
        "wake_cells": nwake,
        "identical_adjacent_pairs": int((~changed).sum()),
        "rmse_units": ["m/s", "m/s", "m/s", "Pa"],
        "persistence": [
            {
                "lag_s": lag * DT,
                "pairs": n - lag,
                "all": np.sqrt(total[0] / (points * (n - lag))).tolist(),
                "wake": np.sqrt(total[1] / (nwake * (n - lag))).tolist(),
            }
            for lag, total in zip(lags, sums, strict=True)
        ],
    }


def audit_h5(path, t, values):
    import h5py

    with h5py.File(path, "r") as file:
        if "pressure" in file.attrs:
            require(file.attrs["pressure"] == "gauge relative to outlet", "need gauge pressure")
        if "condition" in file:
            b = 0.72812257
            condition = [np.log10(1037 * b / 0.001647), 1, b]
            require(
                file["condition"].shape == (3,)
                and np.allclose(file["condition"][:], condition, rtol=1e-6, atol=0),
                "wrong physical condition",
            )
        flow = file["flow"]
        n = flow.shape[-1]
        shape = (len(t), 64, n, n)
        require(n in (64, 128) and flow.shape == (len(t), 4, 64, n, n), "wrong flow shape")
        require(
            flow.dtype.kind == "f" and flow.dtype.itemsize == 4 and flow.chunks,
            "flow must be chunked float32",
        )
        require(
            flow.attrs.get("channels") == "u,v,w,p" and flow.attrs.get("axes") == "T,C,Z,Y,X",
            "wrong flow channel or axis metadata",
        )
        x = -1.2 + (np.arange(n) + 0.5) * (6.4 / n)
        y = -3.2 + (np.arange(n) + 0.5) * (6.4 / n)
        z = (np.arange(64) + 0.5) * 0.05
        for key, axis in (("x", x), ("y", y), ("z", z), ("t", t)):
            require(
                file[key].shape == axis.shape
                and np.allclose(file[key][:], axis, rtol=0, atol=1e-8 if key == "t" else 1e-6),
                f"wrong axis or time {key}",
            )
        mask = file["fluid_mask"]
        require(mask.shape == shape[1:], "wrong mask shape")
        mask = mask[:]
        require(((mask == 0) | (mask == 1)).all(), "nonbinary fluid_mask")
        mask = mask.astype(bool)
        # Test the sign far from the wall; the near-wall mask still comes from COMSOL.
        radial = x**2 + (z[:, None, None] - 0.172) ** 2
        longitudinal = sum(np.exp(-0.5 * ((y - i * 0.344) / 0.172) ** 2) for i in range(-4, 5))
        g = np.exp(-0.5 * radial / 0.172**2) * longitudinal[:, None]
        require(
            not mask[g >= np.exp(-1.7)].any() and mask[g < np.exp(-2.3)].all(),
            "mask differs from GMM away from the wall, check polarity and axes",
        )
        for key in ("k", "omega"):
            require(file[key].shape == shape, f"wrong shape of {key}")
            for i in range(len(t)):
                field = file[key][i][mask]
                require(
                    np.isfinite(field).all()
                    and (field.min() >= 0 if key == "k" else field.min() > 0),
                    f"invalid {key} at frame {i}",
                )
        if "probe_xyz" in file:
            xyz = [(point, 0, 0.5) for point in (-30, -10, -3, 1, 2, 4)]
            require(
                file["probe_xyz"].shape == (6, 3)
                and np.allclose(file["probe_xyz"][:], xyz, rtol=0, atol=1e-8),
                "wrong probe coordinates",
            )
        if "probes" in file:
            require(
                file["probes"].shape == values.shape
                and np.allclose(file["probes"][:], values, rtol=1e-5, atol=1e-7),
                "HDF5 probe values differ from CSV",
            )
        wake = (x >= 0.4) & (np.abs(y[:, None]) <= 2.2) & (z[:, None, None] <= 1.5)
        return {"path": str(path), "shape": list(flow.shape), **persistence(flow, mask, wake)}


def compare_grids(fields):
    """Compare the first common time. Restrict fine samples only in full-fluid 2×2 blocks."""
    import h5py

    low, high = sorted(fields, key=lambda item: item["shape"][-1])
    with h5py.File(low["path"], "r") as a, h5py.File(high["path"], "r") as b:
        source_a, source_b = (json.loads(f.attrs.get("sources", "[]")) for f in (a, b))
        require(source_a and source_a == source_b, "need matching native HDF5 sources")
        x, y, z = (a[key][:] for key in "xyz")
        coarse = a["flow"][0, :3].astype(float)
        fine = b["flow"][0, :3].astype(float).reshape(3, 64, 64, 2, 64, 2)
        fluid = a["fluid_mask"][:].astype(bool)
        count = b["fluid_mask"][:].reshape(64, 64, 2, 64, 2).sum(axis=(2, 4))
        common = fluid & (count == 4)
        wake = common & (x >= 0.4) & (abs(y[:, None]) <= 2.2) & (z[:, None, None] <= 1.5)
        # Compare resolved gradients on the same stencil, excluding stencils touching solids.
        diff = np.zeros_like(coarse)
        diff[:, common] = coarse[:, common] - fine.mean(axis=(3, 5))[:, common]
        gradients = {}
        for axis, label, step in ((3, "x", 0.1), (2, "y", 0.1), (1, "z", 0.05)):
            valid = np.moveaxis(wake, axis - 1, -1)
            stencil = valid[..., :-2] & valid[..., 1:-1] & valid[..., 2:]
            derivative = np.moveaxis(diff, axis, -1)
            error = (derivative[..., 2:] - derivative[..., :-2])[:, stencil] / (2 * step)
            gradients[label] = np.sqrt(np.mean(error**2, axis=1)).tolist()
        profiles = []
        for target in (1, 2, 4):
            line = wake & (abs(y[:, None]) <= 0.05 + 1e-8) & (abs(x - target) <= 0.05 + 1e-8)
            profiles.append(
                {
                    "x_m": target,
                    "y_m": 0,
                    "z_m": z[line.any(axis=(1, 2))].tolist(),
                    "mean_delta_u_m_s": [
                        float(du[row].mean()) for du, row in zip(diff[0], line) if row.any()
                    ],
                }
            )
        return {
            "t_s": float(a["t"][0]),
            "same_native_sources": True,
            "coarse_cells_mixed_at_fine_resolution": int(((count > 0) & (count < 4)).sum()),
            "opposite_pure_mask_cells": int(
                ((fluid & (count == 0)) | (~fluid & (count == 4))).sum()
            ),
            "wake_velocity_rmse_m_s": np.sqrt(np.mean(diff[:, wake] ** 2, axis=1)).tolist(),
            "wake_gradient_rmse_per_s": gradients,
            "coarse_minus_restricted_fine": profiles,
        }


def run(args):
    treatment = getattr(args, "wall_treatment", "resolved")
    base, t, values = screen_probes(args.probes, args.stage, args.offset, treatment)
    issues = list(base["issues"])
    result = {
        "stage": args.stage,
        "training_certified": False,
        "wake_stable": base.get("wake", {}).get("stable"),
        "mass_ok": "mass_imbalance_ge_1_percent" not in base["issues"],
        "wall_ok": None if treatment == "automatic" and base["max_wall_yplus"] > 0
        else 0 < base["max_wall_yplus"] <= 1,
        "base": base,
        "comparisons": {},
        "fields": [],
        "issues": issues,
    }
    for key in ("mesh", "half", "expanded"):
        path = getattr(args, key)
        if not path:
            continue
        require(args.stage == "capture", "comparisons require capture mode")
        other, times, _ = screen_probes(path, "capture", args.offset, treatment)
        require(
            len(times) == len(t) and np.allclose(times, t, rtol=0, atol=1e-8),
            "comparison time windows differ",
        )
        require(
            all(
                other["probe_values_sha256"] != prev["probe_values_sha256"]
                for prev in [base, *result["comparisons"].values()]
            ),
            "identical probe traces cannot establish independence",
        )
        other["statistics"] = sensitivity(base["probe_stats"], other["probe_stats"])
        result["comparisons"][key] = other
        if (
            other["issues"]
            or other["statistics"]["exceeds_or_equals_5_percent"]
            or other["statistics"]["review_near_zero_changes"]
        ):
            issues.append(f"{key}_review_required")
    for path in args.h5:
        field = audit_h5(path, t + args.offset, values)
        require(
            all(field["shape"] != prev["shape"] for prev in result["fields"]),
            "duplicate field resolution",
        )
        result["fields"].append(field)
        if field["identical_adjacent_pairs"]:
            issues.append("repeated_flow_frames")
    if len(result["fields"]) == 2:
        result["grid_comparison"] = compare_grids(result["fields"])
    if args.stage == "capture":
        result["missing"] = sorted({"mesh", "half", "expanded"} - result["comparisons"].keys())
        if not result["fields"]:
            result["missing"].append("HDF5")
        result["requires_review"] = [
            "solver logs, accepted steps, mesh factors and domain size",
            "near-zero changes, outlet backflow and dynamic signal versus numerical error",
            "native fields, profiles and gradients across sampling resolutions",
        ]
    result["status"] = (
        "structure_only"
        if args.stage == "smoke"
        else ("review" if issues else "partial" if result.get("missing") else "screen_only")
    )
    return result


def main(argv=None):
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("stage", choices=["smoke", "warmup", "capture"])
    parser.add_argument("probes", type=Path)
    parser.add_argument("--wall-treatment", choices=("automatic", "resolved"), default="resolved")
    parser.add_argument("--offset", type=float, default=0, help="time origin in seconds")
    for key in ("mesh", "half", "expanded"):
        parser.add_argument("--" + key, type=Path, help="comparison probe CSV")
    parser.add_argument("--h5", type=Path, action="append", default=[], help="one file per grid")
    parser.add_argument("--out", type=Path, help="new JSON report, never overwrite")
    args = parser.parse_args(argv)
    try:
        report = run(args)
        encoded = json.dumps(report, allow_nan=False, indent=2)
        if args.out:
            with args.out.open("x", encoding="utf-8") as output:
                output.write(encoded + "\n")
        else:
            print(encoded)
    except (ImportError, ValueError, OSError, KeyError, csv.Error, IndexError, TypeError) as exc:
        parser.error(str(exc))
    return int(report["status"] == "review")


if __name__ == "__main__":
    raise SystemExit(main())
