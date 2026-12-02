#!/usr/bin/env python3
"""
High-Throughput PyTorch Dataset, Async GPU Prefetcher & On-the-Fly Physics Ops
for 3D CFD World Models (Memmap Cache Backend).

Designed for maximum GPU utilization during multi-worker DataLoader streaming:
- Zero HDF5 locking during epochs (lazy per-worker read-only np.memmap handles).
- Loads 4 dynamic channels (bf16 or fp32) and attaches static SDF/Mask directly in GPU VRAM.
- Provides on-the-fly 3D Vorticity calculation in GPU VRAM (for Sobolev H1 / curl loss).
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path
import time
from typing import Dict, List, Literal, Optional, Sequence, Tuple

import numpy as np

try:
    import torch
    from torch.utils.data import DataLoader, Dataset
except ImportError as exc:  # pragma: no cover - simulation node has no PyTorch
    raise ImportError(
        "PyTorch is required to use world_model_dataloader.py. Run this module on your GPU training server."
    ) from exc


class WorldModelMemmapDataset(Dataset):
    """
    Zero-copy window sampler over 4-channel dynamic Memmap CFD trajectories.

    Each sample yields a sliding trajectory window of shape:
      - x_ctx: (context_len, 4, 64, 96, 192)
      - y_fut: (pred_len, 4, 64, 96, 192)
      - cond:  (3,) tensor [log10(Re), u0_m_s, cylinder_diameter_m] for Re-conditioned neural operators
      - cd:    (context_len + pred_len,) aligned drag coefficient C_D(t)
      - cl:    (context_len + pred_len,) aligned lift coefficient C_L(t)
    """

    def __init__(
        self,
        cache_dir: str | Path,
        context_len: int = 4,
        pred_len: int = 4,
        stride: int = 1,
        regime: Literal["stationary", "transient", "full"] = "stationary",
        cases: Optional[Sequence[str]] = None,
        return_bf16: bool = True,
    ) -> None:
        self.cache_dir = Path(cache_dir).resolve()
        index_path = self.cache_dir / "memmap_index.json"
        if not index_path.is_file():
            raise FileNotFoundError(f"memmap_index.json not found in {self.cache_dir}")

        with open(index_path, "r", encoding="utf-8") as f:
            self.index = json.load(f)

        self.storage_dtype = self.index["dtype"]
        self.np_dtype = np.uint16 if self.storage_dtype == "bf16" else np.float32
        self.context_len = int(context_len)
        self.pred_len = int(pred_len)
        self.window_len = self.context_len + self.pred_len
        self.stride = max(1, int(stride))
        self.return_bf16 = bool(return_bf16)

        selected_cases = self.index["cases"]
        if cases is not None:
            case_set = {c.lower() for c in cases}
            selected_cases = [c for c in selected_cases if c["case"].lower() in case_set]
        if not selected_cases:
            raise ValueError("No matching cases found in memmap_index.json")

        self.cases_meta: List[Dict] = []
        self.aux_data: List[Dict[str, np.ndarray]] = []
        self.sample_map: List[Tuple[int, int]] = []

        for c_idx, meta in enumerate(selected_cases):
            n_steps = int(meta["shape"][0])
            stat_idx = int(meta["stationary_start_idx"])

            if regime == "stationary":
                t_start, t_end = stat_idx, n_steps
            elif regime == "transient":
                t_start, t_end = 0, min(stat_idx + self.window_len, n_steps)
            else:
                t_start, t_end = 0, n_steps

            if t_end - t_start < self.window_len:
                continue

            aux_npz = np.load(str(self.cache_dir / meta["aux_file"]))
            aux_dict = {k: aux_npz[k] for k in aux_npz.files}

            self.cases_meta.append(meta)
            self.aux_data.append(aux_dict)
            real_c_idx = len(self.cases_meta) - 1

            for t0 in range(t_start, t_end - self.window_len + 1, self.stride):
                self.sample_map.append((real_c_idx, t0))

        # Lazy per-worker cache (never pickle open memmaps across DataLoader workers)
        self._worker_mmaps: Dict[int, np.memmap] = {}

        # Load small shared geometry (3.0 MiB) once
        geom_file = self.cache_dir / self.index["shared_geometry"]["geometry_file"]
        self.static_geometry_np = np.load(str(geom_file)).astype(np.float32)
        self.grid_spacing_star = tuple(float(v) for v in self.index["shared_geometry"]["grid_spacing_star"])

    def _get_mmap(self, case_idx: int) -> np.memmap:
        mm = self._worker_mmaps.get(case_idx)
        if mm is None:
            meta = self.cases_meta[case_idx]
            mm = np.memmap(
                str(self.cache_dir / meta["dat_file"]),
                dtype=self.np_dtype,
                mode="r",
                shape=tuple(meta["shape"]),
            )
            self._worker_mmaps[case_idx] = mm
        return mm

    def get_static_geometry_tensor(self, device: torch.device | str = "cuda", dtype: Optional[torch.dtype] = None) -> torch.Tensor:
        """Return (2, 64, 96, 192) static [sdf_star, solid_mask] tensor ready to cache on GPU."""
        t = torch.from_numpy(self.static_geometry_np)
        if dtype is None:
            dtype = torch.bfloat16 if self.return_bf16 else torch.float32
        return t.to(device=device, dtype=dtype, non_blocking=True)

    def __len__(self) -> int:
        return len(self.sample_map)

    def __getitem__(self, idx: int) -> Dict[str, torch.Tensor]:
        case_idx, t0 = self.sample_map[idx]
        t1 = t0 + self.window_len
        mm = self._get_mmap(case_idx)

        # Single contiguous slice copy from OS page cache
        raw_win = np.array(mm[t0:t1], copy=True)
        if self.storage_dtype == "bf16":
            # View uint16 buffer as int16 so torch.from_numpy works across all PyTorch versions
            win_t = torch.from_numpy(raw_win.view(np.int16)).view(torch.bfloat16)
            if not self.return_bf16:
                win_t = win_t.to(torch.float32)
        else:
            win_t = torch.from_numpy(raw_win)
            if self.return_bf16:
                win_t = win_t.to(torch.bfloat16)

        meta = self.cases_meta[case_idx]
        aux = self.aux_data[case_idx]
        cond = torch.tensor(
            [
                np.log10(max(float(meta["reynolds_number"]), 1.0)),
                float(meta["u0_m_s"]),
                float(meta.get("cylinder_diameter_m", 0.3)),
            ],
            dtype=torch.float32,
        )

        cd_seq = torch.from_numpy(aux["flow_aligned_cd"][t0:t1].copy()) if "flow_aligned_cd" in aux else torch.zeros(self.window_len)
        cl_seq = torch.from_numpy(aux["flow_aligned_cl"][t0:t1].copy()) if "flow_aligned_cl" in aux else torch.zeros(self.window_len)

        return {
            "x_ctx": win_t[: self.context_len],
            "y_fut": win_t[self.context_len :],
            "cond": cond,
            "cd": cd_seq,
            "cl": cl_seq,
        }


def attach_static_geometry_gpu(fields_4ch: torch.Tensor, static_geom_gpu: torch.Tensor) -> torch.Tensor:
    """
    Concatenate static [sdf_star, solid_mask] onto (B, T, 4, Z, Y, X) or (B, 4, Z, Y, X) inside GPU VRAM.
    Eliminates 33.3% PCIe & disk read overhead.
    """
    if fields_4ch.ndim == 6:
        b, t, _, nz, ny, nx = fields_4ch.shape
        geom = static_geom_gpu.to(dtype=fields_4ch.dtype).view(1, 1, 2, nz, ny, nx).expand(b, t, -1, -1, -1, -1)
        return torch.cat([fields_4ch, geom], dim=2)
    if fields_4ch.ndim == 5:
        b, _, nz, ny, nx = fields_4ch.shape
        geom = static_geom_gpu.to(dtype=fields_4ch.dtype).view(1, 2, nz, ny, nx).expand(b, -1, -1, -1, -1)
        return torch.cat([fields_4ch, geom], dim=1)
    raise ValueError(f"Expected 5D or 6D tensor, got shape {tuple(fields_4ch.shape)}")


def compute_vorticity_3d_gpu(
    uvw: torch.Tensor,
    spacing_zyx: Tuple[float, float, float] = (0.0625, 0.0625, 0.0625),
) -> torch.Tensor:
    """
    Compute 3D non-dimensional vorticity vector (omega_z, omega_y, omega_x) on GPU
    using 2nd-order finite differences (torch.gradient) with zero disk I/O cost.

    Args:
        uvw: Tensor of shape (..., 3, Z, Y, X) containing [u_star, v_cross_star, w_span_star]
             where spatial axes are ordered (Z_span, Y_cross, X_stream).
        spacing_zyx: Grid spacing (dz_star, dy_star, dx_star).
    """
    u = uvw[..., 0, :, :, :]  # streamwise (x)
    v = uvw[..., 1, :, :, :]  # cross-stream (y)
    w = uvw[..., 2, :, :, :]  # spanwise (z)

    dz, dy, dx = spacing_zyx
    du_dz, du_dy = torch.gradient(u, spacing=(dz, dy), dim=(-3, -2), edge_order=1)
    dv_dz, dv_dx = torch.gradient(v, spacing=(dz, dx), dim=(-3, -1), edge_order=1)
    dw_dy, dw_dx = torch.gradient(w, spacing=(dy, dx), dim=(-2, -1), edge_order=1)

    omega_x = dw_dy - dv_dz
    omega_y = du_dz - dw_dx
    omega_z = dv_dx - du_dy
    return torch.stack([omega_x, omega_y, omega_z], dim=-4)


def create_high_throughput_loader(
    cache_dir: str | Path,
    batch_size: int = 4,
    context_len: int = 4,
    pred_len: int = 4,
    stride: int = 1,
    regime: Literal["stationary", "transient", "full"] = "stationary",
    num_workers: int = 8,
    prefetch_factor: int = 4,
    shuffle: bool = True,
    return_bf16: bool = True,
) -> Tuple[WorldModelMemmapDataset, DataLoader]:
    """Create a pin-memory, persistent-worker PyTorch DataLoader optimized for NVMe -> GPU saturation."""
    ds = WorldModelMemmapDataset(
        cache_dir=cache_dir,
        context_len=context_len,
        pred_len=pred_len,
        stride=stride,
        regime=regime,
        return_bf16=return_bf16,
    )
    loader = DataLoader(
        ds,
        batch_size=batch_size,
        shuffle=shuffle,
        num_workers=num_workers,
        pin_memory=True,
        persistent_workers=(num_workers > 0),
        prefetch_factor=(prefetch_factor if num_workers > 0 else None),
        drop_last=True,
    )
    return ds, loader


def main() -> None:
    parser = argparse.ArgumentParser(description="Benchmark PyTorch Memmap DataLoader -> GPU H2D throughput.")
    parser.add_argument("--cache-dir", type=Path, required=True, help="Directory with memmap_index.json")
    parser.add_argument("--batch-size", type=int, default=4)
    parser.add_argument("--context-len", type=int, default=4)
    parser.add_argument("--pred-len", type=int, default=4)
    parser.add_argument("--num-workers", type=int, default=8)
    parser.add_argument("--max-batches", type=int, default=30)
    args = parser.parse_args()

    device = torch.device("cuda" if torch.cuda.is_available() else "cpu")
    ds, loader = create_high_throughput_loader(
        cache_dir=args.cache_dir,
        batch_size=args.batch_size,
        context_len=args.context_len,
        pred_len=args.pred_len,
        num_workers=args.num_workers,
    )
    static_gpu = ds.get_static_geometry_tensor(device=device)
    print(f"Dataset windows: {len(ds)} | Device: {device} | Workers: {args.num_workers}")

    t0 = time.time()
    bytes_transferred = 0
    for step, batch in enumerate(loader):
        x = batch["x_ctx"].to(device, non_blocking=True)
        y = batch["y_fut"].to(device, non_blocking=True)
        x_full = attach_static_geometry_gpu(x, static_gpu)
        _ = compute_vorticity_3d_gpu(x_full[:, :, :3].float(), ds.grid_spacing_star)
        if device.type == "cuda":
            torch.cuda.synchronize()
        bytes_transferred += x.numel() * x.element_size() + y.numel() * y.element_size()
        if step + 1 >= args.max_batches:
            break

    dt = max(time.time() - t0, 1e-6)
    gib_s = bytes_transferred / (1024**3) / dt
    frames = min(len(loader), args.max_batches) * args.batch_size * (args.context_len + args.pred_len)
    print(f"[BENCHMARK] {frames} frames streamed to {device} in {dt:.2f}s -> {frames/dt:.1f} frames/s ({gib_s:.2f} GiB/s)")


if __name__ == "__main__":
    main()
