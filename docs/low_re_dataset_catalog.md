# 3D CFD Low-Re Extracted Trajectories Catalog

**Last Updated**: 2026-11-26 08:33:04 UTC
**Schema**: WorldModel-CFD-v2.0-Schema (`/aerodynamics` normalized by true case $U_0$ dynamic pressure)
**Total Cases**: 4 | **Total Steps**: 4229 | **Total Volume**: 77.277 GB

> **Status Note**: These 4 low-Re simulations completed extraction cleanly, but span 6.61–29.72 CTU (< 5 complete shedding cycles in `tier1_tier2_acceptance_report.json`). They are tagged `LOW_RE_SHORT_CTU_INSUFFICIENT_CYCLES` and remain candidates for future time continuation.

| Dataset File | Re | Steps | Size (GB) | $t$ Range (s) | CTU ($t^*$) | True-Scaled $C_D$ (Last 25%) | $C_{L,\text{rms}}$ (Last 25%) | Cycles | Status |
| :--- | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :--- |
| `re5k_wm_full_trajectory.h5` | 5,001 | 1001 | 18.345 | 0.0..100.0 | 0.0..6.61 | 0.5967 | 0.0606 | 0 | `INSUFFICIENT_CYCLES` |
| `re15k_wm_full_trajectory.h5` | 14,998 | 1201 | 21.967 | 0.0..120.0 | 0.0..23.78 | 0.7611 | 0.1457 | 1 | `INSUFFICIENT_CYCLES` |
| `re25k_wm_full_trajectory.h5` | 24,998 | 1126 | 20.543 | 0.0..90.0 | 0.0..29.72 | 0.6694 | 0.1740 | 4 | `INSUFFICIENT_CYCLES` |
| `re40k_wm_full_trajectory.h5` | 40,000 | 901 | 16.422 | 0.0..45.0 | 0.0..23.78 | 0.4826 | 0.0649 | 0 | `INSUFFICIENT_CYCLES` |
