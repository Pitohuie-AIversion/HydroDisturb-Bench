---
name: cfd-world-model-pipeline
description: >-
  Standardized pipeline for generating, verifying, and sampling 3D CFD transient flow fields for World Model and Neural Operator training.
  Use when validating simulation accuracy against Tier 1/Tier 2 gates, nondimensionalizing flow fields, performing 192x96x64 ROI tensor extraction, or certifying CFD datasets for machine learning.
---

# 3D CFD World Model Dataset Generation & Acceptance Pipeline

This skill defines the end-to-end standard for producing high-fidelity physical datasets for training spatio-temporal World Models and 3D Neural Operators (e.g. FNO, Transolver, Diffusion World Models).

```mermaid
flowchart LR
    A["COMSOL 3D Transient Simulation<br>(u, v, w, p)"] --> B["Physical Nondimensionalization<br>(t*, u*, p*, Re)"]
    B --> C["Two-Tier Quality Acceptance Gates<br>(Tier 1 + Tier 2)"]
    C -- "PASS" --> D["192×96×64 ROI Grid Resampling<br>(Divergence-preserving)"]
    D --> E["World Model Dataset Storage<br>(HDF5 / Zarr, Float32)"]
    C -- "FAIL" --> F["Numerical Parameter Tuning<br>(Refine rtol/maxstep)"]
```

---

## 1. Nondimensionalization Standard

All physical variables MUST undergo standard hydrodynamic nondimensionalization before entering Neural Operator architectures:

- **Spatial Coordinates**:
  $$x^* = \frac{x}{D}, \quad y^* = \frac{y}{D}, \quad z^* = \frac{z}{D}$$
- **Convective Time Unit (CTU)**:
  $$t^* = \frac{t \cdot U_0}{D} \quad \left(\Delta t^* \le 0.1, \quad \ge 50 \text{ frames per vortex cycle}\right)$$
- **Velocity Vector**:
  $$\mathbf{u}^* = \frac{\mathbf{u}}{U_0} = \left(\frac{u}{U_0}, \frac{v}{U_0}, \frac{w}{U_0}\right)$$
- **Pressure Field**:
  $$p^* = \frac{p - p_\infty}{\rho_0 U_0^2}$$
- **Explicit Condition Injection**:
  Reynolds number $Re = \frac{U_0 D}{\nu}$ MUST be passed as an explicit physical condition vector:
  $$\mathbf{c} = [\log_{10}(Re), U_0, D]$$

---

## 2. Two-Tier Quality Acceptance Gates (两层质量验收)

A simulation run is only certified for World Model training if it passes BOTH tiers:

### Tier 1: Macroscopic Hydrodynamic Verification
1. **Strouhal Number $St$ (Vortex Shedding Frequency)**:
   $$\frac{|St_{\text{cand}} - St_{\text{ref}}|}{St_{\text{ref}}} \le 3.0\%$$
2. **Time-Averaged Drag Coefficient $\overline{C}_D$**:
   $$\frac{|\overline{C}_D^{\text{cand}} - \overline{C}_D^{\text{ref}}|}{\overline{C}_D^{\text{ref}}} \le 3.0\%$$
3. **Fluctuating Lift RMS $C_{L,\text{rms}}$**:
   $$\frac{|C_{L,\text{rms}}^{\text{cand}} - C_{L,\text{rms}}^{\text{ref}}|}{C_{L,\text{rms}}^{\text{ref}}} \le 3.0\%$$
4. **Limit Cycle Stationarity**:
   Across the last 5 shedding cycles, amplitude drift $\le 2.0\%$, frequency drift $\le 1.0\%$.
5. **Wall Resolution**:
   $$y^+ \le 1.0 \quad (\text{Strictly } \notin [5, 30] \text{ Buffer Layer})$$

### Tier 2: Microscopic Spatio-Temporal & Turbulence Structure
1. **Coherent Vortex Identification**:
   $Q$-criterion ($Q > 0$) or $\lambda_2$ isosurfaces must reveal distinct 3D spanwise dislocations and hairpin vortices without premature numerical damping.
2. **Power Spectral Density (PSD)**:
   Energy cascade in the inertial subrange must follow the Kolmogorov $-5/3$ law without unphysical high-frequency pile-up or excessive artificial dissipation.
3. **Spanwise Desynchronization**:
   Two-point correlation $R_{uu}(\Delta z)$ must show finite spanwise decay characteristic of genuine 3D turbulence (cannot degenerate into 2D columnar shedding).

---

## 3. Automation Tooling

Execute the acceptance pipeline via [tier1_tier2_acceptance_pipeline.py](./scripts/tier1_tier2_acceptance_pipeline.py):

```powershell
python E:\.agents\skills\cfd-world-model-pipeline\scripts\tier1_tier2_acceptance_pipeline.py `
  --case-dir "E:\codex_comsol_takeover\20261113\cpu_fill\results\re5k_mesh1_pilot\B2_rtol5e4_max005" `
  --re 5000 --u0 0.01982 --dia 0.3
```

Outputs standard `tier1_tier2_acceptance_report.json` with PASS/FAIL classification and exact error metrics.

---

## 4. Standardized 6-Channel Chunked HDF5 Extraction Protocol

Certified simulation models are exported into the canonical World Model dataset format using [`extract_world_model_dataset.py`](./scripts/extract_world_model_dataset.py):

- **6-Channel Tensor**: $(u^*, v^*_{\text{cross}}, w^*_{\text{span}}, p^*, \text{SDF}^*, \text{Solid Mask})$
- **Tensor Shape per Step**: $(6, 64, 96, 192)$ corresponding to $(C, Nz_{\text{span}}, Ny_{\text{cross}}, Nx_{\text{stream}})$
- **Storage Layout**: Chunked HDF5 (`.h5`), chunks = `(1, 6, 64, 96, 192)`, `gzip` level 4 compression (v2.0 enriches files with `/aerodynamics` force series, `stationary_vortex_shedding_ctu` phase bounds, and solver metadata)
- **Solid Wall Invariant**: Cylinder interior enforces velocities $=0$, pressure $=0$, mask $=1$, eliminating all NaNs
- **Execution Command**:
  ```powershell
  python E:\.agents\skills\cfd-world-model-pipeline\scripts\extract_world_model_dataset.py `
    --model "E:\codex_comsol_takeover\20261113\cpu_fill\results\re5k_mesh1_pilot\B2_rtol5e4_max005\B2_rtol5e4_max005.mph" `
    --output "E:\cfd_3d\03_world_model_dataset\re5k_world_model_dataset.h5" `
    --re 5000 --u0 0.01982 --max-steps 1000
  ```

---

## 5. Downstream GPU Training Preparation

Do **NOT** train PyTorch models directly over `gzip-4` HDF5 random frame reads (`~127 MB/s`, CPU-bound decompression). Once the golden HDF5 archive is complete, transfer the compressed `.h5` files to the GPU training server and invoke the **`world-model-gpu-training`** skill to unpack into 4-channel `BFloat16` `np.memmap` + GPU-resident static geometry.

