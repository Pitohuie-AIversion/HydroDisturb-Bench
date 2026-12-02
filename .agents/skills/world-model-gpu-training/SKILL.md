---
name: world-model-gpu-training
description: >-
  High-throughput GPU training pipeline for 3D CFD World Models (HDF5 v2.0 archive -> 4-channel BFloat16 Memmap -> PyTorch DataLoader & GPU physics supervision).
  Use when preparing or transferring golden HDF5 flow datasets to a GPU training server, unpacking gzip-4 HDF5 into zero-copy np.memmap caches, wiring PyTorch DataLoaders with static geometry GPU caching, computing 3D vorticity or Field-to-Force losses on GPU, or benchmarking training I/O throughput.
---

# 3D CFD World Model GPU Training Dataflow

This skill standardizes how compressed 3D CFD golden HDF5 archives (`WorldModel-CFD-v2.0-SOTA`) are staged onto GPU training servers and consumed at maximum PCIe / NVMe / VRAM bandwidth.

```mermaid
flowchart LR
    A["Golden HDF5 v2.0 Archive<br>(6ch float32 gzip-4, 244.4 GB)"] -- "rsync / robocopy" --> B["GPU Server Local NVMe SSD"]
    B --> C["convert_h5_to_memmap_cache.py<br>(4ch BFloat16 RNE + Shared Mask)"]
    C --> D["Memmap Cache (119.1 GiB)<br>*_dyn4ch_bf16.dat + geometry_static.npy + *_aux.npz"]
    D -- "OS Page Cache + pin_memory" --> E["WorldModelMemmapDataset<br>(stationary CTU slicing)"]
    E -- "non_blocking H2D" --> F["GPU VRAM Training Loop<br>attach_static_geometry + 3D vorticity + Aero loss"]
```

---

## 1. Core Architectural Rules

1. **Never train directly on `gzip-4` HDF5 files**: Random frame reads over compressed HDF5 saturate single-thread CPU decompression (~127 MB/s, ~212 ms/frame on baseline benchmark) and starve the GPU.
2. **Always convert ON THE GPU TRAINING SERVER (onto local NVMe SSD)**:
   - Transfer the compact compressed `.h5` archive across machines (`244.39 GB`).
   - Do **not** mount `np.memmap` over NAS/NFS network shares; unpack directly onto local NVMe.
   - Verify free disk space on the training node ($\ge 400\text{ GiB}$ if retaining both `.h5` archive and `119.1 GiB` `bf16` Memmap cache; or delete/archive `.h5` only after `--verify` succeeds).
3. **Deduplicate Static Channels (33.3% Bandwidth Reduction)**:
   - Channels 4 & 5 (`sdf_star`, `solid_mask`) are invariant across time and all 11 Reynolds numbers. Store only ONE shared `geometry_static.npy` (`3.0 MiB`) on GPU VRAM via `ds.get_static_geometry_tensor()`, keeping per-frame I/O strictly to 4 dynamic channels `[u*, v*, w*, p*]`.
4. **Use IEEE-754 `BFloat16` for Dynamic Fields (`9.0 MiB/frame`)**:
   - Retains the full 8-bit `float32` exponent range (preventing high-$Re$ pressure spike overflow seen in `fp16`) while cutting storage & PCIe H2D traffic in half compared to 4ch `fp32` (`18.0 MiB/frame`).
5. **Compute Derivative Quantities On-the-Fly in GPU VRAM**:
   - Never persist 3D vorticity tensors on disk. Use `compute_vorticity_3d_gpu()` inside the training step for Sobolev $H^1$ supervision, and consume pre-aligned `batch["cd"]` / `batch["cl"]` from `*_aux.npz` for Field-to-Force loss.
6. **Respect Regime & Leak Boundaries**:
   - Default to `regime="stationary"` (auto-sliced from HDF5 root attribute `stationary_vortex_shedding_ctu`) for steady vortex-shedding rollouts.
   - Always pass the canonical condition vector `cond = [log10(Re), U0, D]` (shape `(3,)`).
   - Split train/val/test strictly by whole Reynolds-number trajectory (never split overlapping windows from one trajectory across train and val).

---

## 2. Step-by-Step Execution Procedure

### Step 1: Transfer Archive & Scripts to GPU Training Server
Follow exact cross-machine `rsync` / `robocopy` and Linux OS tuning (`ulimit -n 65535`, `blockdev --setra 8192`) in [TRAINING_SERVER_GUIDE.md](./references/TRAINING_SERVER_GUIDE.md).

### Step 2: Unpack HDF5 Archive into Zero-Copy Memmap Cache
Run either the repository CLI (`hydrobench convert-memmap`) or the standalone script [convert_h5_to_memmap_cache.py](./scripts/convert_h5_to_memmap_cache.py):

```bash
python convert_h5_to_memmap_cache.py \
  --input-dir /data/cfd_world_model/h5_archive \
  --output-dir /data/cfd_world_model/memmap_bf16 \
  --dtype bf16 \
  --workers 4 \
  --verify \
  --benchmark
```

**Verification Gate**: Confirm `verify_max_rel_err <= 1.5e-2` (for `bf16`) and zero non-finite errors across every trajectory, and verify `memmap_index.json` and `geometry_static.npy` exist.

### Step 3: Benchmark Full NVMe -> GPU H2D DataLoader Pipeline
Run [world_model_dataloader.py](./scripts/world_model_dataloader.py) (or `hydrobench benchmark-memmap --gpu-loader`):

```bash
python world_model_dataloader.py \
  --cache-dir /data/cfd_world_model/memmap_bf16 \
  --batch-size 4 \
  --context-len 4 \
  --pred-len 4 \
  --num-workers 8 \
  --max-batches 50
```

**Verification Gate**: Inspect reported `frames/s` and `GiB/s` on CUDA device before launching multi-epoch training; adjust `num_workers` (`<= physical cores`) and `prefetch_factor` if CPU wait occurs.

### Step 4: Wire Training Loop
Import `create_memmap_dataloader` (in package `hydro_disturb_bench.world_model_dataloader`) or `create_high_throughput_loader` (in standalone [world_model_dataloader.py](./scripts/world_model_dataloader.py)), attach `static_geom_gpu` once onto CUDA, and use `non_blocking=True` transfers.

---

## 3. Codebase & Verification References

- Canonical Package Modules:
  - `D:\HydroDisturb-Bench\src\hydro_disturb_bench\memmap_cache.py`
  - `D:\HydroDisturb-Bench\src\hydro_disturb_bench\world_model_dataloader.py`
- Repository Documentation: `D:\HydroDisturb-Bench\docs\WORLD_MODEL_TRAINING_PIPELINE.md`
- Detailed Server Manual: [TRAINING_SERVER_GUIDE.md](./references/TRAINING_SERVER_GUIDE.md)
- Automated Offline Regression Suite: `pytest -q D:\HydroDisturb-Bench\tests\test_memmap_training_pipeline.py`
