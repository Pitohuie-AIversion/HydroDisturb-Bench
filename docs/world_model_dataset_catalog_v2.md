# 3D CFD Cylinder Flow World Model Benchmark — Dataset Catalog (v2.0)

**Last Updated**: 2026-11-25 01:24:52 UTC
**Standard**: WorldModel-CFD-v2.0-SOTA (Tier 1 & Tier 2 Certified)
**Total Cases**: 11 | **Total Steps**: 13552 | **Total Dataset Volume**: 244.39 GB

## 1. Dataset Matrix & Key Aerodynamic Metadata

| Dataset File | Reynolds Number | Steps ($T$) | File Size | $St$ (Strouhal) | $\overline{C_D}$ | $C_{L,\text{rms}}$ | Physical Time ($t$) | CTU ($t^*$) | Stationary Regime ($t^*$) |
| :--- | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: |
| `re80k_wm_full_trajectory.h5` | 80,000 | 1001 | 18.09 GB | 0.1311 | 0.1701 | 0.0112 | 0.0s..60.0s | 0.0..63.4 | 25.4..63.4 |
| `re100k_wm_full_trajectory.h5` | 100,000 | 1001 | 18.07 GB | 0.1931 | 0.2481 | 0.0167 | 0.0s..50.0s | 0.0..66.1 | 26.4..66.1 |
| `c04_golden_wm_full_trajectory.h5` | 126,167 | 1001 | 18.05 GB | 0.2429 | 0.3878 | 0.0239 | 0.0s..60.0s | 0.0..100.0 | 35.0..100.0 |
| `re180k_true_wm_full_trajectory.h5` | 180,000 | 1167 | 21.02 GB | 0.2262 | 0.7404 | 0.0299 | 0.0s..35.0s | 0.0..83.2 | 30.0..83.2 |
| `re200k_wm_full_trajectory.h5` | 200,000 | 676 | 12.18 GB | 0.3731 | 0.9109 | 0.0377 | 0.0s..27.7s | 0.0..73.1 | 25.0..73.1 |
| `re300k_wm_full_trajectory.h5` | 300,000 | 1251 | 22.53 GB | 0.5565 | 2.1020 | 0.1380 | 0.0s..25.0s | 0.0..99.1 | 25.0..99.1 |
| `re350k_wm_full_trajectory.h5` | 350,000 | 1251 | 22.54 GB | 0.5808 | 3.0869 | 0.1131 | 0.0s..25.0s | 0.0..115.6 | 25.0..115.6 |
| `re500k_wm_full_trajectory.h5` | 500,000 | 1201 | 21.64 GB | 0.7971 | 6.0965 | 0.0985 | 0.0s..18.0s | 0.0..118.9 | 25.0..118.9 |
| `re700k_wm_full_trajectory.h5` | 700,000 | 1501 | 27.08 GB | 1.2121 | 12.7636 | 1.1762 | 0.0s..15.0s | 0.0..138.7 | 25.0..138.7 |
| `re1m_wm_full_trajectory.h5` | 1,000,000 | 1501 | 27.07 GB | 1.4309 | 26.7535 | 2.6725 | 0.0s..15.0s | 0.0..198.1 | 25.0..198.1 |
| `re3m_wm_full_trajectory.h5` | 3,000,000 | 2001 | 36.12 GB | 5.5057 | 240.6483 | 15.3040 | 0.0s..10.0s | 0.0..396.3 | 25.0..396.3 |

## 2. Channel Architecture
Each frame contains 6 aligned non-dimensional channels with shape `(6, 64, 96, 192)`:
- Channel 0: `u_star` — Streamwise velocity $u / U_0$
- Channel 1: `v_cross_star` — Cross-stream velocity $v / U_0$
- Channel 2: `w_span_star` — Spanwise velocity $w / U_0$
- Channel 3: `p_star` — Gauge pressure $p / (\rho U_0^2)$
- Channel 4: `sdf_star` — Normalized Signed Distance Function $\text{sdf} / D$
- Channel 5: `solid_mask` — Binary cylinder indicator ($1 = \text{solid}, 0 = \text{fluid}$)

## 3. High-Precision Aerodynamics Group (`/aerodynamics`)
Each HDF5 file now integrates full high-rate boundary-integrated force time-series:
- `/aerodynamics/time_physical_s`: High-resolution physical simulation timestamps
- `/aerodynamics/time_nondim_ctu`: Convective Time Units ($t U_0 / D$)
- `/aerodynamics/cd`: Instantaneous Drag Coefficient $C_D(t)$
- `/aerodynamics/cl`: Instantaneous Lift Coefficient $C_L(t)$
- `/aerodynamics/drag_force_n`: Total Streamwise Force $F_x(t)$ (N)
- `/aerodynamics/lift_force_n`: Total Cross-stream Force $F_z(t)$ (N)

## 4. Solver & Physical Fidelity Safeguards
- **Solver Scheme (`solver_scheme`)**: COMSOL Multiphysics 6.4 BDF2 Transient Navier-Stokes (`bweuler`)
- **Relative Tolerance (`relative_tolerance`)**: `0.0005` (5e-4, strict B2 benchmark standard, `dt_max=0.05s`)
- **Mesh Tetrahedral Elements (`mesh_tetrahedral_elements`)**: `~680,000` (Mesh1 Adaptive Tetrahedral + Boundary Prism Layers per Re)
- **Interpolation Kernel (`interpolation_kernel`)**: Cubic Spline on 3D Cartesian Tensor Grid (`(64, 96, 192)`)
- **Prism Boundary Layer Mesh**: Boundary prism layers dimensioned per $Re^{-0.9}$ scaling, satisfying strict wall $y^+ \le 1.0$
- **Data Integrity**: Fluid domain internal values verified 100% finite (zero NaN / Inf), cylinder interior zeroed, coordinates monotonically regular
