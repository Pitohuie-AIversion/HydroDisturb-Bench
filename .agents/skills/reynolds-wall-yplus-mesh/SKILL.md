---
name: reynolds-wall-yplus-mesh
description: >-
  Calculate, size, and verify wall prism boundary layer meshes across arbitrary Reynolds numbers for 3D CFD cylinder flows.
  Use whenever changing Reynolds number, creating or checking near-wall prism layers, or enforcing the wall y+ <= 1.0 gate to prevent buffer layer (5 < y+ < 30) distortion.
---

# Reynolds Number Wall y+ Mesh Sizing & Gate Verification

This skill provides the theoretical foundation, analytical formulas, and automated tooling to calculate wall prism boundary layer parameters ($\Delta y_1$, prism layer count $N$, total thickness $h_{\text{tot}}$, stretching ratio) across arbitrary Reynolds numbers, strictly enforcing $y^+ \le 1.0$ for low-Reynolds resolved wall turbulence models (SST / SAS / LES).

## 1. Physical Principle & Scaling Law

> [!WARNING]
> **Never reuse the same mesh across different Reynolds numbers!**
> The viscous sublayer scale shrinks aggressively with Reynolds number:
> $$\Delta y_1(y^+=1) = \frac{\nu}{u_\tau} = \frac{\nu}{U_0 \sqrt{C_f / 2}} \propto Re^{-0.9}$$
> Reusing an existing mesh at high $Re$ causes $y^+$ to explode into the buffer layer ($5 < y^+ < 30$), leading to artificial numerical separation delay, missed separation bubbles, and distorted drag crises.

### Analytical Equations:
1. **Skin Friction Estimation (Flat Plate / Cylinder Attached Boundary Layer)**:
   $$C_f \approx 0.0592 \cdot Re^{-0.2}$$
2. **Wall Shear Stress & Friction Velocity**:
   $$\tau_w = \frac{1}{2} C_f \rho U_0^2, \quad u_\tau = \sqrt{\frac{\tau_w}{\rho}} = U_0 \sqrt{\frac{C_f}{2}}$$
3. **First Prism Cell Normal Height for Target $y^+$ (Default $y^+=1.0$)**:
   $$\Delta y_1 = \frac{y^+ \nu}{u_\tau}$$
4. **Prism Layer Stacking (Geometric Progression with Ratio $r = 1.20$)**:
   $$h_{\text{tot}} = \Delta y_1 \frac{r^N - 1}{r - 1}, \quad N = \left\lceil \frac{\ln\left(1 + \frac{h_{\text{target}}(r-1)}{\Delta y_1}\right)}{\ln(r)} \right\rceil$$

---

## 2. Standard Reference Table for Circular Cylinder ($D=0.3\text{m}$, Seawater)

| 雷诺数 $Re$ | 入流速度 $U_0$ (m/s) | 摩擦速度 $u_\tau$ (m/s) | 首层高度 $\Delta y_1$ ($y^+=1$) | 推荐棱柱层数 $N$ | 棱柱层总厚度 $h_{\text{tot}}$ | 壁面解析策略 |
|---|---|---|---|---|---|---|
| **$5,000$** | 0.01982 | 0.00145 | **$0.8173\text{ mm}$** | 8 | 13.485 mm | 低雷诺数完全解析 |
| **$40,000$** | 0.15852 | 0.00945 | **$0.1258\text{ mm}$** | 10 | 3.265 mm | 亚临界完全解析 |
| **$126,167$ (基准)** | 0.50000 | 0.02658 | **$0.0447\text{ mm}$** | 17 | 4.739 mm | Mesh 1 黄金收敛网格 |
| **$180,000$** | 0.71334 | 0.03659 | **$0.0325\text{ mm}$** | 18 | 4.162 mm | 亚临界高端完全解析 |
| **$200,000$** | 0.79260 | 0.04024 | **$0.0295\text{ mm}$** | 19 | 4.572 mm | 预临界自适应解析 |
| **$300,000$** | 1.18890 | 0.05798 | **$0.0205\text{ mm}$** | 20 | 3.830 mm | 临界阻力危机分离泡解析 |
| **$350,000$** | 1.38705 | 0.06657 | **$0.0179\text{ mm}$** | 21 | 4.018 mm | 阻力谷底自适应解析 |
| **$1,000,000$** | 3.96300 | 0.17126 | **$0.0069\text{ mm}$** ($6.94\mu\text{m}$) | 24 | 2.725 mm | 超临界微细边界层解析 |
| **$3,000,000$** | 11.88900 | 0.46033 | **$0.0026\text{ mm}$** ($2.58\mu\text{m}$) | 24 | 1.014 mm | 跨临界极薄棱柱层解析 |

---

## 3. Automation Scripts & Tools

Use the bundled calculation tool [calc_boundary_layer_mesh.py](./scripts/calc_boundary_layer_mesh.py):

```powershell
# Calculate boundary layer sizing for arbitrary Re:
python E:\.agents\skills\reynolds-wall-yplus-mesh\scripts\calc_boundary_layer_mesh.py --re 180000 --dia 0.3

# Output entire multi-Re matrix in JSON:
python E:\.agents\skills\reynolds-wall-yplus-mesh\scripts\calc_boundary_layer_mesh.py --matrix
```

---

## 4. Verification Check: WallYPlusGate

When validating a completed simulation or inspecting a candidate mesh:
1. Extract the actual maximum wall $y^+$ from COMSOL solution (`spf.yPlus` or `nitf.yPlus`);
2. **Hard Gate Condition**:
   - `max(yPlus) <= 1.0`: ✅ PASS (viscous sublayer resolved)
   - `1.0 < max(yPlus) <= 5.0`: ⚠️ Acceptable with Low-Re SST corrections
   - `5.0 < max(yPlus) < 30.0`: ❌ **REJECTED** (Buffer layer distortion, invalid for World Model)
