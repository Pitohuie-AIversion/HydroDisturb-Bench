#!/usr/bin/env python3
"""
High-Throughput HDF5 -> Zero-Copy Memmap Cache Converter for 3D CFD World Models.

Run this script on the GPU training server (pointing --output-dir to a local NVMe SSD)
after transferring the compressed golden *_wm_full_trajectory.h5 archive files.

Key optimizations applied:
1. Unpacks gzip-4 HDF5 chunks into raw contiguous OS page-cache-friendly np.memmap files
   to eliminate CPU decompression overhead and HDF5 GIL/SWMR lock contention.
2. Strips time-invariant channels (Channel 4: sdf_star, Channel 5: solid_mask) into a single
   shared 3.0 MiB geometry_static.npy file, eliminating 33.3% redundant I/O per frame.
3. Supports IEEE-754 Round-to-Nearest-Even BFloat16 quantization (--dtype bf16, 9.0 MiB/frame)
   for 3x lower disk/PCIe bandwidth and 2x larger GPU batch capacity vs 6ch float32 (27.0 MiB/frame).
4. Extracts aligned /aerodynamics forces and flow timestamps into lightweight per-case .npz files.
"""

from __future__ import annotations

import argparse
from concurrent.futures import ProcessPoolExecutor, as_completed
import datetime
import json
from pathlib import Path
import time
from typing import Any, Dict, List, Tuple

import h5py
import numpy as np

try:
    import torch

    _HAS_TORCH = True
except ImportError:
    _HAS_TORCH = False


STATIC_SHAPE = (2, 64, 96, 192)
DYN_SHAPE_SPATIAL = (4, 64, 96, 192)


def float32_to_bf16_u16(arr: np.ndarray) -> np.ndarray:
    """Convert float32 array to IEEE-754 bfloat16 uint16 bit-patterns (round-to-nearest-even)."""
    a = np.ascontiguousarray(arr, dtype=np.float32)
    if _HAS_TORCH:
        return torch.from_numpy(a).to(torch.bfloat16).view(torch.int16).numpy().view(np.uint16)

    u32 = a.view(np.uint32)
    nan_mask = (u32 & np.uint32(0x7FFFFFFF)) > np.uint32(0x7F800000)
    lsb = (u32 >> np.uint32(16)) & np.uint32(1)
    rounded = u32 + np.uint32(0x7FFF) + lsb
    bf16 = (rounded >> np.uint32(16)).astype(np.uint16)
    if np.any(nan_mask):
        bf16[nan_mask] = np.uint16(0x7FC0)
    return bf16


def bf16_u16_to_float32(arr_u16: np.ndarray) -> np.ndarray:
    """Decode uint16 bfloat16 bit-patterns back into float32."""
    u32 = np.ascontiguousarray(arr_u16, dtype=np.uint16).astype(np.uint32) << np.uint32(16)
    return u32.view(np.float32)


def _decode_attr(val: Any) -> Any:
    """Convert NumPy / HDF5 attribute scalars and arrays to JSON-serializable Python types."""
    if isinstance(val, np.ndarray):
        return [_decode_attr(x) for x in val.tolist()]
    if isinstance(val, (np.floating, float)):
        return float(val)
    if isinstance(val, (np.integer, int)):
        return int(val)
    if isinstance(val, bytes):
        return val.decode("utf-8", errors="replace")
    return val


def _extract_shared_geometry(h5_files: List[Path], out_dir: Path) -> Dict[str, Any]:
    """Extract and verify shared 2-channel static geometry (sdf_star, solid_mask) and 1D axes."""
    geom_path = out_dir / "geometry_static.npy"
    coords_path = out_dir / "coordinates.npz"

    ref_geom = None
    ref_coords: Dict[str, np.ndarray] = {}

    for idx, h5_path in enumerate(h5_files):
        with h5py.File(str(h5_path), "r") as f:
            geom = np.ascontiguousarray(f["flow_fields"][0, 4:6], dtype=np.float32)
            if idx == 0:
                ref_geom = geom
                for k in f["coordinates"].keys():
                    ref_coords[k] = np.ascontiguousarray(f["coordinates"][k][:], dtype=np.float32)
            else:
                if not np.array_equal(ref_geom, geom):
                    raise ValueError(
                        f"Geometry mismatch detected in {h5_path.name}! Expected identical cylinder mask/SDF."
                    )

    np.save(str(geom_path), ref_geom)
    np.savez(str(coords_path), **ref_coords)

    dx = float(np.mean(np.diff(ref_coords["x_star"])))
    dy = float(np.mean(np.diff(ref_coords["y_star"])))
    dz = float(np.mean(np.diff(ref_coords["z_star"])))
    return {
        "geometry_file": geom_path.name,
        "geometry_shape": list(STATIC_SHAPE),
        "geometry_dtype": "float32",
        "coordinates_file": coords_path.name,
        "grid_spacing_star": [dz, dy, dx],
    }


def _convert_single_h5(
    h5_path_str: str,
    out_dir_str: str,
    dtype_mode: str,
    chunk_frames: int,
    verify: bool,
) -> Dict[str, Any]:
    """Convert one golden HDF5 trajectory into a contiguous 4-channel memmap + sidecar metadata."""
    t0 = time.time()
    h5_path = Path(h5_path_str)
    out_dir = Path(out_dir_str)
    case_stem = h5_path.stem.replace("_wm_full_trajectory", "")

    np_dtype = np.uint16 if dtype_mode == "bf16" else np.float32
    dat_name = f"{case_stem}_dyn4ch_{dtype_mode}.dat"
    aux_name = f"{case_stem}_aux.npz"
    dat_path = out_dir / dat_name
    tmp_dat_path = out_dir / f".tmp_{dat_name}"
    aux_path = out_dir / aux_name

    with h5py.File(str(h5_path), "r") as f:
        flow_dset = f["flow_fields"]
        n_steps, n_ch, nz, ny, nx = flow_dset.shape
        if (n_ch, nz, ny, nx) != (6, 64, 96, 192):
            raise ValueError(f"Unexpected shape {flow_dset.shape} in {h5_path.name}")

        t_phys = np.ascontiguousarray(f["time_physical_s"][:], dtype=np.float32)
        t_ctu = np.ascontiguousarray(f["time_nondim_ctu"][:], dtype=np.float32)
        step_ids = np.ascontiguousarray(f["step_indices"][:], dtype=np.int32)

        aux_payload: Dict[str, np.ndarray] = {
            "flow_time_physical_s": t_phys,
            "flow_time_nondim_ctu": t_ctu,
            "step_indices": step_ids,
        }

        aero_attrs: Dict[str, Any] = {}
        if "aerodynamics" in f:
            aero_grp = f["aerodynamics"]
            for k in aero_grp.keys():
                aux_payload[f"aero_{k}"] = np.ascontiguousarray(aero_grp[k][:], dtype=np.float32)
            # Pre-interpolate Cd(t) and Cl(t) onto exact flow timestamps for fast training lookup
            aero_t = aero_grp["time_physical_s"][:]
            aux_payload["flow_aligned_cd"] = np.interp(t_phys, aero_t, aero_grp["cd"][:]).astype(np.float32)
            aux_payload["flow_aligned_cl"] = np.interp(t_phys, aero_t, aero_grp["cl"][:]).astype(np.float32)
            for k, v in aero_grp.attrs.items():
                aero_attrs[k] = _decode_attr(v)

        root_attrs = {k: _decode_attr(v) for k, v in f.attrs.items()}
        stat_ctu = root_attrs.get("stationary_vortex_shedding_ctu", [30.0, float(t_ctu[-1])])
        stationary_start_idx = int(np.searchsorted(t_ctu, float(stat_ctu[0]), side="left"))
        stationary_start_idx = min(max(stationary_start_idx, 0), n_steps - 1)

        if tmp_dat_path.exists():
            tmp_dat_path.unlink()

        mmap_out = np.memmap(
            str(tmp_dat_path),
            dtype=np_dtype,
            mode="w+",
            shape=(n_steps, *DYN_SHAPE_SPATIAL),
        )

        for start in range(0, n_steps, chunk_frames):
            end = min(start + chunk_frames, n_steps)
            block_dyn = np.ascontiguousarray(flow_dset[start:end, :4], dtype=np.float32)
            if dtype_mode == "bf16":
                mmap_out[start:end] = float32_to_bf16_u16(block_dyn)
            else:
                mmap_out[start:end] = block_dyn

        mmap_out.flush()
        del mmap_out

        np.savez(str(aux_path), **aux_payload)

        max_rel_err = 0.0
        if verify:
            mmap_chk = np.memmap(
                str(tmp_dat_path),
                dtype=np_dtype,
                mode="r",
                shape=(n_steps, *DYN_SHAPE_SPATIAL),
            )
            probe_indices = sorted(set([0, n_steps // 2, n_steps - 1]))
            for pi in probe_indices:
                ref = flow_dset[pi, :4].astype(np.float32)
                got = bf16_u16_to_float32(mmap_chk[pi]) if dtype_mode == "bf16" else mmap_chk[pi]
                denom = max(float(np.max(np.abs(ref))), 1e-6)
                rel = float(np.max(np.abs(ref - got)) / denom)
                max_rel_err = max(max_rel_err, rel)
            tol = 1.5e-2 if dtype_mode == "bf16" else 1e-6
            if max_rel_err > tol or not np.isfinite(got).all():
                raise RuntimeError(
                    f"Verification failed on {case_stem}: max_rel_err={max_rel_err:.4e} > tol={tol:.4e}"
                )
            del mmap_chk

    if dat_path.exists():
        dat_path.unlink()
    tmp_dat_path.replace(dat_path)

    elapsed = time.time() - t0
    size_gib = dat_path.stat().st_size / (1024**3)
    return {
        "case": case_stem,
        "source_h5": h5_path.name,
        "dat_file": dat_name,
        "aux_file": aux_name,
        "shape": [n_steps, *DYN_SHAPE_SPATIAL],
        "dtype": dtype_mode,
        "storage_dtype": "uint16_bf16" if dtype_mode == "bf16" else "float32",
        "size_gib": round(size_gib, 4),
        "reynolds_number": float(root_attrs.get("reynolds_number", 0.0)),
        "u0_m_s": float(root_attrs.get("u0_m_s", 0.0)),
        "cylinder_diameter_m": float(root_attrs.get("cylinder_diameter_m", 0.3)),
        "stationary_start_idx": stationary_start_idx,
        "stationary_ctu": stat_ctu,
        "dt_star_median": float(np.median(np.diff(t_ctu))) if n_steps > 1 else 0.0,
        "aerodynamics_attrs": aero_attrs,
        "verify_max_rel_err": max_rel_err,
        "elapsed_sec": round(elapsed, 2),
    }


def benchmark_memmap_read(out_dir: Path, entries: List[Dict[str, Any]], num_reads: int = 64) -> None:
    """Measure sequential/random slice read speed directly from generated memmap files."""
    if not entries:
        return
    e = entries[0]
    dat_path = out_dir / e["dat_file"]
    dtype = np.uint16 if e["dtype"] == "bf16" else np.float32
    shape = tuple(e["shape"])
    mm = np.memmap(str(dat_path), dtype=dtype, mode="r", shape=shape)

    rng = np.random.default_rng(42)
    idxs = rng.integers(0, shape[0], size=num_reads)
    frame_mib = np.prod(shape[1:]) * np.dtype(dtype).itemsize / (1024**2)

    # Warm-up 2 frames
    _ = np.array(mm[0], copy=True)
    _ = np.array(mm[-1], copy=True)

    t0 = time.time()
    for i in idxs:
        _ = np.array(mm[int(i)], copy=True)
    dt = max(time.time() - t0, 1e-6)
    total_mib = num_reads * frame_mib
    print(
        f"[BENCHMARK] Memmap random read ({e['dat_file']}, {num_reads} frames x {frame_mib:.1f} MiB): "
        f"{total_mib / dt:.1f} MiB/s ({dt / num_reads * 1000:.2f} ms/frame)"
    )


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Convert compressed 3D CFD HDF5 trajectories into high-throughput 4ch Memmap cache."
    )
    parser.add_argument(
        "--input-dir",
        type=Path,
        default=Path(r"E:\cfd_3d\03_world_model_dataset"),
        help="Directory containing *_wm_full_trajectory.h5 files.",
    )
    parser.add_argument(
        "--output-dir",
        type=Path,
        default=None,
        help="Target directory on fast local NVMe SSD for memmap cache.",
    )
    parser.add_argument(
        "--dtype",
        choices=["bf16", "fp32"],
        default="bf16",
        help="Storage precision for 4 dynamic channels (bf16=9 MiB/frame, fp32=18 MiB/frame).",
    )
    parser.add_argument(
        "--workers",
        type=int,
        default=4,
        help="Number of parallel conversion worker processes (recommended: 2-4 to limit RAM).",
    )
    parser.add_argument(
        "--chunk-frames",
        type=int,
        default=32,
        help="Frames per streaming I/O block during conversion.",
    )
    parser.add_argument(
        "--cases",
        type=str,
        default="",
        help="Optional comma-separated substring filter of cases to convert (e.g. 'c04_golden,re80k').",
    )
    parser.add_argument("--verify", action="store_true", help="Verify written memmap slices against source HDF5.")
    parser.add_argument("--benchmark", action="store_true", help="Run random-read speed benchmark after conversion.")
    args = parser.parse_args()

    in_dir = args.input_dir.resolve()
    out_dir = args.output_dir.resolve() if args.output_dir else in_dir.parent / f"{in_dir.name}_memmap_{args.dtype}"
    out_dir.mkdir(parents=True, exist_ok=True)

    h5_files = sorted(in_dir.glob("*_wm_full_trajectory.h5"))
    if args.cases:
        filters = [x.strip().lower() for x in args.cases.split(",") if x.strip()]
        h5_files = [p for p in h5_files if any(f in p.name.lower() for f in filters)]

    if not h5_files:
        raise FileNotFoundError(f"No *_wm_full_trajectory.h5 files found in {in_dir}")

    print("=" * 80)
    print("3D CFD WORLD MODEL -> HIGH-THROUGHPUT MEMMAP CACHE CONVERTER")
    print(f"Input Dir : {in_dir} ({len(h5_files)} datasets)")
    print(f"Output Dir: {out_dir}")
    print(f"Precision : {args.dtype} ({'9.0 MiB/frame' if args.dtype == 'bf16' else '18.0 MiB/frame'}) | Workers: {args.workers}")
    print("=" * 80)

    t_all0 = time.time()
    print("[*] Extracting and verifying shared 2-channel static geometry (sdf_star, solid_mask)...")
    shared_geom_meta = _extract_shared_geometry(h5_files, out_dir)
    print(f"[+] Shared geometry saved: {shared_geom_meta['geometry_file']} (shape={shared_geom_meta['geometry_shape']})")

    entries: List[Dict[str, Any]] = []
    workers = max(1, min(args.workers, len(h5_files)))
    with ProcessPoolExecutor(max_workers=workers) as pool:
        futs = {
            pool.submit(_convert_single_h5, str(p), str(out_dir), args.dtype, args.chunk_frames, args.verify): p
            for p in h5_files
        }
        for fut in as_completed(futs):
            rec = fut.result()
            entries.append(rec)
            print(
                f"[+] {rec['case']:12s} | shape={tuple(rec['shape'])} | {rec['size_gib']:5.2f} GiB | "
                f"stat_idx>={rec['stationary_start_idx']} | err={rec['verify_max_rel_err']:.2e} | {rec['elapsed_sec']:.1f}s"
            )

    entries.sort(key=lambda x: x["reynolds_number"])
    index_data = {
        "format_version": "WorldModel-Memmap-v1.0",
        "created_at": datetime.datetime.now(datetime.timezone.utc).isoformat(),
        "dtype": args.dtype,
        "dynamic_channels": ["u_star", "v_cross_star", "w_span_star", "p_star"],
        "static_channels": ["sdf_star", "solid_mask"],
        "shared_geometry": shared_geom_meta,
        "total_cases": len(entries),
        "total_frames": sum(r["shape"][0] for r in entries),
        "total_size_gib": round(sum(r["size_gib"] for r in entries), 3),
        "cases": entries,
    }
    index_path = out_dir / "memmap_index.json"
    with open(index_path, "w", encoding="utf-8") as f:
        json.dump(index_data, f, indent=2)

    print("=" * 80)
    print(
        f"[+] Conversion finished in {time.time() - t_all0:.1f}s | "
        f"Total Frames: {index_data['total_frames']} | Total Size: {index_data['total_size_gib']:.2f} GiB"
    )
    print(f"[+] Master Index: {index_path}")

    if args.benchmark:
        benchmark_memmap_read(out_dir, entries)


if __name__ == "__main__":
    main()
