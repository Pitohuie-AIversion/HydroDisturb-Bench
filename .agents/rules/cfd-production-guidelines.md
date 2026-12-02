---
trigger: always_on
description: Mandatory production and physical fidelity rules for 3D CFD cylinder flow simulations and World Model data generation.
---

# 3D CFD & World Model Production Guidelines

All agents and contributors working in this repository MUST strictly follow these rules:

## 1. Physical Field Retention Rule (世界模型全量物理场铁律)
- **NEVER** reduce transient simulation results to scalar force coefficients alone ($C_D, C_L$).
- The primary deliverable for World Model training is the **complete 3D spatio-temporal velocity vector field $(u, v, w)$ and pressure field $p$**.
- All dataset extractions must preserve the 4-channel tensor $\mathbf{X}(t^*) \in \mathbb{R}^{4 \times 192 \times 96 \times 64}$ with explicit physical conditions ($Re, U_0, D$).

## 2. Numerical Precision Gate (数值精度红线)
- **STRICTLY PROHIBITED**: Do not use loose tolerances (e.g. F3 with `rtol=3e-3, dt_max=0.08`) for World Model training data production. Our baseline validation proved that loose parameters introduce severe phase drift ($St$ +9.8%) and artificially inflate lift fluctuations by >20%.
- **PRODUCTION STANDARD**: All production runs MUST use **B2 / Strict C** specifications:
  - Relative tolerance: `rtol <= 5e-4` (or `3e-4` for strict reference)
  - Maximum time step: `dt_max <= 0.05 s`
  - Nonlinear tolerance factor: `ntolfact <= 0.01` (or consistent `bweuler`)

## 3. Reynolds Number Mesh Scaling Rule (变雷诺数网格重构铁律)
- **NEVER** reuse an existing mesh across different Reynolds numbers.
- When changing $Re$, the wall prism boundary layer MUST be recalculated using $\Delta y_1 \propto Re^{-0.9}$ via `reynolds-wall-yplus-mesh`.
- **Hard Gate**: Maximum wall $y^+$ MUST satisfy $y^+ \le 1.0$. Falling into the buffer layer ($5 < y^+ < 30$) is an automatic rejection.

## 4. Hardware Scheduling & NUMA Concurrency Limits (硬件与调度纪律)
- Maximum concurrent COMSOL batch instances on host: **Exactly 4** (2 per NUMA socket, 16 threads per job).
- Threads MUST be pinned to single NUMA nodes (`-numasets 1 -numafirst 0/1`) to prevent cross-socket bus saturation.
- Storage guardrail: Alert user when `E:\` free space $< 80\text{ GB}$; halt new dispatches when $< 40\text{ GB}$.
- Free physical RAM must remain $\ge 30\text{ GB}$.
