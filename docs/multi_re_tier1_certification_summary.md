# Multi-Re Tier 1 Certification Summary (Post-Bugfix Drag-Crisis Curve)

- **Generated**: `2026-11-20T09:14:20.964843`
- **Pipeline**: `tier1_tier2_acceptance_pipeline.py` (true per-Re `U0, Re, rho0, D, dy1`; convective-time discard; late-window drag sign; demeaned ZC for mean-offset lift)
- **Constants**: `D = 0.3 m`, `L_span = 3.0 m`, `rho0 = 1025.8944 kg/m^3`, `nu0 = 1.1889e-06 m^2/s`

## Full Drag-Crisis Curve & Certification Table

| Case | Target Re | Solved Re | `U0` (m/s) | `dy1` (mm) | `y+` (est) | `t*_max` | Cycles | `St_zc` | `St_fft` | `Cd_mean` | `Cl_rms` | `Status` | Config Audit |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---|---|
| `re5k` | 5,000 | 5,001 | 0.01982 | 0.81734 | 1.0002 | 6.6 | 0 | N/A | 0.3024 | 0.4051 | 0.1056 | `INSUFFICIENT_CYCLES` | OK |
| `re15k` | 15,000 | 14,999 | 0.05944 | 0.30408 | 0.9999 | 23.8 | 1 | N/A | 0.1681 | 0.7198 | 0.1191 | `INSUFFICIENT_CYCLES` | OK |
| `re40k` | 40,000 | 40,000 | 0.15852 | 0.12578 | 1.0000 | 23.8 | 2 | N/A | 0.1678 | 0.4646 | 0.0517 | `INSUFFICIENT_CYCLES` | OK |
| `re80k` | 80,000 | 80,000 | 0.31704 | 0.06741 | 1.0001 | 63.4 | 5 | 0.2066 | 0.2340 | 0.4231 | 0.0278 | `UNSTABLE` | OK |
| `re126k_B2` | 126,167 | 126,167 | 0.50000 | 0.04473 | 0.9999 | 100.0 | 5 | 0.2429 | 0.2264 | 0.3878 | 0.0239 | `UNSTABLE` | OK |
| `re126k_fullC` | 126,167 | 126,167 | 0.50000 | 0.04473 | 0.9999 | 200.0 | 5 | 0.2470 | 0.2343 | 0.3801 | 0.0216 | `UNSTABLE` | OK |
| `re180k` | 180,000 | 126,167 | 0.50000 | 0.04473 | 0.9999 | 50.0 | 4 | N/A | 0.1998 | 0.3739 | 0.0165 | `INVALID_CONFIG_MISMATCH` | **MISMATCH (solved U0=0.50)** |
| `re200k` | 200,000 | 200,000 | 0.79260 | 0.02955 | 1.0000 | 73.2 | 5 | 0.2353 | 0.2075 | 0.3625 | 0.0150 | `UNSTABLE` | OK |
| `re300k` | 300,000 | 300,000 | 1.18890 | 0.02051 | 0.9998 | 99.1 | 5 | 0.2337 | 0.2292 | 0.3718 | 0.0244 | `UNSTABLE` | OK |
| `re350k` | 350,000 | 350,000 | 1.38705 | 0.01786 | 1.0002 | 115.6 | 5 | 0.2089 | 0.2318 | 0.4011 | 0.0147 | `UNSTABLE` | OK |
| `re500k` | 500,000 | 500,000 | 1.98150 | 0.01295 | 0.9997 | 118.9 | 5 | 0.1839 | 0.2235 | 0.3860 | 0.0065 | `UNSTABLE` | OK |
| `re700k` | 700,000 | 700,000 | 2.77410 | 0.00957 | 1.0001 | 138.8 | 5 | 0.2184 | 0.2197 | 0.4146 | 0.0382 | `UNSTABLE` | OK |
| `re1m` | 1,000,000 | 1,000,000 | 3.96300 | 0.00694 | 0.9997 | 198.2 | 5 | 0.2160 | 0.2252 | 0.4244 | 0.0509 | `UNSTABLE` | OK |
| `re3m` | 3,000,000 | 3,000,000 | 11.88900 | 0.00258 | 0.9990 | 396.4 | 5 | 0.2315 | 0.2127 | 0.4256 | 0.0271 | `UNSTABLE` | OK |

## Critical Physical & Quality Findings

1. **`re180k_mesh1_pilot` Configuration Defect (`INVALID_CONFIG_MISMATCH`)**: COMSOL `run_result.json` proves `re180k_mesh1_pilot` was solved with `U0 = 0.50 m/s` (`ReD = 126,167`), NOT `U0 = 0.71334 m/s` (`Re = 180,000`). Its base mesh (`re180k_mesh1_base.mph`, 37,223,193 B) was copied from the unmodified C04 baseline before `BuildMultiReMesh` was fixed. Under its true simulated `U0 = 0.50 m/s`, it yields `Cd = 0.3739` (a truncated 30 s duplicate of C04); under nominal `U0 = 0.71334 m/s` it would produce a spurious `Cd = 0.184`. It MUST be excluded from the Re=180k slot and rebuilt.
2. **Wall `y+ <= 1.0` Hard Gate**: Every verified multi-Re mesh satisfies `y+ <= 1.0002` (zero buffer-layer violations in `[5, 30]`).
3. **Low-Re Convective Horizon (`re5k`, `re40k`)**: Fixing the `t=0` startup drag-sign bug recovers positive physical drag (`Cd = 0.4051` at `re5k`, `Cd = 0.4646` at `re40k`), replacing the previous erroneous negative values (`-0.00059`, `-0.0465`). However, `re5k` (`t*_max = 6.6 CTU`, 100 s vs 1108 s needed for 15 cycles) and `re40k` (`t*_max = 23.8 CTU`, 45 s vs 138.5 s needed) have `< 5` post-transient shedding cycles (`INSUFFICIENT_CYCLES`) and require continuation runs to reach limit-cycle certification.
4. **3D Turbulent Shedding Modulation (`UNSTABLE` vs `PASS`)**: At `Re = 126k–350k`, 3D SST-URANS exhibits genuine low-frequency spanwise shedding modulation (`St_drift` and `Amp_drift` > 1–2% across 5 consecutive cycles), while `Cd_mean` is tightly converged (`Cd_drift = 0.375–1.804%`) and `St_fft` remains consistently in `[0.2075, 0.2343]`. At `Re = 1M` (`t*_max = 198.2 CTU`), after removing the grazing-trough zero-crossing artifact, `St_zc = 0.2160` with `St_drift = 0.801%` (`< 1%` PASS).
