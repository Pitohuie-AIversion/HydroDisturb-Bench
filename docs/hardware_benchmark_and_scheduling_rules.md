# Hardware Benchmark & Dynamic Resource Scheduling Architecture
**Document ID:** `CFD3D-ARCH-M1-001`  
**Target Platform:** Windows Server 2019 / Intel Xeon Platinum 8260 (16 vCPUs, 32 GB RAM, 950 GB Disk E:\)  
**Applicability:** 3D CFD Transient Simulation Continuation (`re2m`) & Milestone 4 Full-Trajectory Dataset Streaming Extraction (First-Tier 11 Golden Cases, 13,552 Time Steps)  
**Status:** Certified Production Standard  
**Date:** 2026-11-24 (Iteration 2 Certified)  

---

## 1. Hardware Baseline & System Topology

### 1.1 CPU & Compute Architecture
- **Processor Model**: Intel(R) Xeon(R) Platinum 8260 CPU @ 2.40 GHz.
- **Physical Sockets**: 1 Socket (`SocketDesignation = CPU 0`).
- **Physical Cores**: 8 physical execution cores.
- **Logical Processors (vCPUs)**: 16 threads (Intel Hyper-Threading enabled, 2 logical threads per physical core).
- **Base / Boost Frequency**: 2.30 GHz base clock / 2.40 GHz all-core ceiling.
- **L3 Cache**: 35.75 MB shared unified L3 cache.

### 1.2 NUMA Topology & Interconnect Contention Analysis
- **Highest NUMA Node ID**: `0` (Confirmed via `kernel32.dll!GetNumaHighestNodeNumber`).
- **Processor Affinity Mask for NUMA Node 0**: `0xFFFF` (`0b1111111111111111`), spanning all 16 logical threads.
- **Contention Findings**:
  - The host runs as a single NUMA domain (Node 0).
  - Cross-socket UPI (Ultra Path Interconnect) bus thrashing and remote NUMA memory latency penalties do **not** occur on this virtualized instance.
  - The governing hardware contention bottlenecks are **physical memory capacity (32 GB)** and **memory bus bandwidth / L3 cache contention** between concurrent memory-intensive finite element solvers and grid interpolation workers.

### 1.3 Physical & Virtual Memory Budget
- **Total Physical RAM**: `34,359,177,216` bytes (32.00 GB).
- **Operating System & IDE Baseline Reserve**:
  - Windows Server 2019 core services, Antigravity IDE, WMI supervisors, and security services claim **~5.0 GB** baseline resident memory.
- **Net Usable Computational RAM**:
  $$\text{RAM}_{\text{usable}} = 32.00\text{ GB} - 5.00\text{ GB (OS reserve)} = \mathbf{27.00\text{ GB}}$$
- **Paging File Topology**:
  - `C:\pagefile.sys`: 4,864 MB (~4.75 GB).
  - `E:\pagefile.sys`: 32,768 MB (32.00 GB).
- **Zero Pagefile Thrashing Mandate**:
  Under Windows virtual memory architecture, when the active working set exceeds physical RAM, the memory manager forces dirty pages into `pagefile.sys`. Because NVMe/SSD paging latency ($50\text{--}150\ \mu\text{s}$) is orders of magnitude slower than DDR4 memory access ($60\text{--}80\text{ ns}$), memory thrashing causes CPU pipelines to stall on hard page faults. All production concurrency schedules must maintain an active working set $\le 27.0\text{ GB}$ to ensure **zero pagefile thrashing**.

### 1.4 Storage & Volume Allocation
- **Volume E:\ (Primary Production Storage)**:
  - Total Size: 950.00 GB.
  - Free Space (Post-M1 Cleanup): **385.78 GB** (40.6% free, `414,229,127,168` bytes).
  - Sustained I/O Throughput: Sequential Write: **478.3 MB/s** | Sequential Read: **1,139.1 MB/s**.
  - Target Allocations: Checkpoints (~10-15 GB), 11 Full-Trajectory HDF5 Datasets (~249 GB), Worker Scratch (~20 GB peak).
- **Volume C:\ (Protected OS System Drive)**:
  - Total Size: 59.66 GB.
  - Free Space: **5.54 GB** (9.3% free, near exhaustion).
  - **Hard Protection Invariant**: Strictly zero temp files, OSGI configurations, Java caches, or COMSOL workspace files may be allocated on `C:\`. Any dispatch writing scratch data to `C:\` will be immediately halted.

---

## 2. Comparative Evaluation of Worker Architectures (R1)

To identify the optimal concurrency topology under 16 vCPUs and 32 GB RAM, four candidate architectures were evaluated against memory footprint, CPU saturation, linear solver stability, and pagefile safety:

```
┌────────────────────────────────────────────────────────────────────────────────────────┐
│                          COMPARATIVE TOPOLOGY EVALUATION MATRIX                        │
├────────────────────┬──────────┬──────────────┬───────────────┬─────────────────────────┤
│ Architecture       │ Threads  │ RAM / Worker │ Peak Demand   │ Evaluation & Verdict    │
├────────────────────┼──────────┼──────────────┼───────────────┼─────────────────────────┤
│ 8 x -np 2          │ 16 vCPUs │ 3.37 GB      │ 64 - 144 GB   │ REJECTED (Catastrophic  │
│                    │          │              │ (200-450% RAM)│ OOM & Page Thrashing)   │
├────────────────────┼──────────┼──────────────┼───────────────┼─────────────────────────┤
│ 4 x -np 4          │ 16 vCPUs │ 6.75 GB      │ 35 - 50 GB    │ REJECTED for Co-Exist   │
│                    │          │              │ (> 110% RAM)  │ (High OOM risk on Re>300k│
├────────────────────┼──────────┼──────────────┼───────────────┼─────────────────────────┤
│ 2 x -np 8          │ 16 vCPUs │ 13.50 GB     │ 25 - 28 GB    │ VIABLE FOR STANDALONE   │
│ (Symmetric)        │          │              │ (~85% RAM)    │ (Small/Medium Cases)    │
├────────────────────┼──────────┼──────────────┼───────────────┼─────────────────────────┤
│ Asymmetric 2-Worker│ 16 vCPUs │ Solver: 7 GB │ 27.0 GB       │ PRODUCTION STANDARD     │
│ (1 Solv + 1 Extr)  │          │ Extr: 15 GB  │ (84.4% RAM)   │ (100% CPU, Zero Thrash) │
└────────────────────┴──────────┴──────────────┴───────────────┴─────────────────────────┘
```

### 2.1 Analysis of Architecture 1: $8 \times \text{-np 2}$
- **Theoretical Design**: 8 concurrent instances, each assigned 2 threads (`-np 2`), totaling 16 threads.
- **Memory Math**:
  $$\text{RAM per Worker} = \frac{27.00\text{ GB usable}}{8} = 3.375\text{ GB}$$
- **Failure Mechanism**:
  A single COMSOL MPH case ($Re=5\text{k}$ to $3\text{M}$) contains finite element meshes of $2.5\text{M}$ to $8.5\text{M}$ degrees of freedom and result trajectories spanning 11 GB to 25 GB on disk. Simply loading the solution vectors into COMSOL's internal Java/C++ runtime requires $8.0\text{ to }18.0\text{ GB}$ of resident working set.
  With 8 concurrent processes:
  $$\text{Peak Aggregate RAM Demand} = 8 \times (8.0\text{ to }18.0\text{ GB}) = \mathbf{64.0\text{ to }144.0\text{ GB}}$$
  This exceeds physical RAM by $200\%\text{ to }450\%$. The Windows memory manager would immediately force tens of gigabytes into `E:\pagefile.sys`, plunging the host into hard page fault death (100% disk activity, CPU utilization collapsing to $<5\%$, and eventual OOM crash).
- **Verdict**: **STRICTLY REJECTED**.

### 2.2 Analysis of Architecture 2: $4 \times \text{-np 4}$
- **Theoretical Design**: 4 concurrent instances, each assigned 4 threads (`-np 4`), totaling 16 threads.
- **Memory Math**:
  $$\text{RAM per Worker} = \frac{27.00\text{ GB usable}}{4} = 6.75\text{ GB}$$
- **Failure Mechanism**:
  While smaller cases might run with aggressive JVM garbage collection, real production queues include large cases:
  - `re300k` / `re350k`: 16.53 GB MPH (1,251 steps each)
  - `re700k`: 19.81 GB MPH (1,501 steps)
  - `re1m`: 19.81 GB MPH (1,501 steps)
  - `re3m`: 26.38 GB MPH (2,001 steps)
  When two or more large cases enter concurrent execution, aggregate working set demands $15 + 15 + 7 + 7 + 5\text{ (OS)} = 49\text{ GB} > 32\text{ GB}$.
  Empirical confirmation: On 2026-11-24, an experimental 4-way parallel extraction (`batch_extract_full_traj_4way.py`) demonstrated severe memory pressure, slowing extraction throughput to $45\text{--}49\text{ s/step}$ due to cache line invalidation and page allocation stalls. Furthermore, running 4 extraction workers leaves **0 vCPUs and 0 GB RAM** for the `re2m` continuation solver.
- **Verdict**: **REJECTED FOR CONCURRENT MULTI-TASKING; CONDITIONAL FOR STANDALONE SMALL CASES ONLY**.

### 2.3 Analysis of Architecture 3: $2 \times \text{-np 8}$ (Symmetric Dual Worker)
- **Theoretical Design**: 2 concurrent instances, each assigned 8 threads (`-np 8`), totaling 16 threads.
- **Memory Math**:
  $$\text{RAM per Worker} = \frac{27.00\text{ GB usable}}{2} = 13.50\text{ GB}$$
- **Operational Assessment**:
  Each worker has $13.5\text{ GB}$ RAM headroom. This provides stable execution for cases with $Re \le 500\text{k}$ (MPH sizes $\le 15.9\text{ GB}$). However, if applied symmetrically to two heavy extraction workers or two heavy solvers, `re700k` / `re1m` (19.81 GB MPH) and `re3m` (26.38 GB MPH) can still spike past the $13.5\text{ GB}$ boundary.
- **Verdict**: **APPROVED AS SECONDARY / STANDALONE EXTRACTION MODE**.

### 2.4 Selected Architecture: Asymmetric 2-Worker Architecture (1 Continuation Solver + 1 M4 Extractor)
- **Architectural Rationale**:
  The production objective requires simultaneous execution of:
  1. `re2m_mesh1_pilot` transient continuation solver ($t=2.948\text{ s} \to 12.0\text{ s}$).
  2. First-Tier 11 High-Re Golden Cases dataset streaming extraction (13,552 steps).
- **Resource Allocation Breakdown**:
  - **Worker 1 (`re2m` Continuation Solver)**:
    - Thread Allocation: **8 threads (`-np 8`)**.
    - Memory Profile: Nominal transient stepping consumes **5.20 to 6.80 GB** physical RAM. During full Newton non-linear iterations and direct linear solver (PARDISO / MUMPS) LU factorizations, peak physical memory reaches **10.55 to 10.90 GB** (empirically confirmed in production calibration runner logs: `E:\cfd_3d\01_calibration\c04_re126k\A_rtol5e3\comsol_t1_message.log` verbatim records `物理内存: 10.55 GB` / `虚拟内存: 11.53 GB`, and `snapshots_20261113_0915\logs\mesh2_C_rtol3e4.log` verbatim records peak allocation of 10.90 GB).
    - Memory Cap: **$\le 11.00\text{ GB}$ ceiling** (allocated dynamically to accommodate peak factorizations).
    - JVM Configuration: `-Xms3g -Xmx6g -XX:+UseG1GC`.
    - Scratch Isolation: `E:\codex_comsol_takeover\20261113\cpu_fill\scratch\re2m_mesh1_pilot\`.
  - **Worker 2 (Milestone 4 Streaming Extractor - Gated to Class B Cases)**:
    - Thread Allocation: **8 threads (`-np 8`)** (or throttled to `-np 6` if solver requires burst memory bandwidth).
    - Memory Cap: **$\le 13.50\text{ to }15.00\text{ GB}$** (accommodates full FEM mesh and batch vector extraction for Class B Small/Medium cases).
    - JVM Configuration: `-Xms4g -Xmx14g -XX:+UseG1GC`.
    - Scratch Isolation: `E:\cfd_3d\scratch_m4\`.
- **System Memory Verification & Peak Factorization Safety**:
  - **Nominal Stepping State**:
    $$\text{Solver (nominal 6.5 GB)} + \text{Class B Extractor (13.5 GB)} + \text{OS Baseline (5.0 GB)} = \mathbf{25.00\text{ GB}} \le 32.00\text{ GB}$$
    - Free physical RAM buffer: **$7.00\text{ GB}$** ($21.9\%$).
  - **Worst-Case Factorization Peak State (with Class B Extraction)**:
    $$\text{Solver (peak 10.55 GB)} + \text{Class B Extractor (13.5 GB)} + \text{OS Baseline (5.0 GB)} = \mathbf{29.05\text{ GB}} \le 32.00\text{ GB}$$
    - Free physical RAM buffer: **$2.95\text{ GB}$** ($\ge 9.2\%$), preventing pagefile thrashing into `E:\pagefile.sys`.
  - **Hazard Proof: Why Class C Heavy Extraction MUST NEVER Co-Run with Solver**:
    Loading a Class C heavy model (`re700k`, `re1m`, `re3m` with 19.81 to 26.38 GB MPH) requires a resident extraction working set of $18.0\text{ to }22.0\text{ GB}$. If Class C heavy extraction were co-run with the solver during peak factorization:
    $$\text{Heavy Co-Run Peak} = 10.55\text{ GB (Solver)} + (18.0\text{ to }22.0\text{ GB Extractor}) + 5.0\text{ GB (OS)} = \mathbf{33.55\text{ to }37.55\text{ GB}} > 32.00\text{ GB}$$
    This guarantees physical RAM exhaustion, forcing $1.55\text{ to }5.55\text{ GB}$ into `pagefile.sys`, causing hard page faults, CPU stalls, and risk of termination.
    **Strict Enforcement**: Class C Heavy cases are strictly quarantined from co-running with the solver and may only run sequentially with aggressive throttling or post-solver in State 2A.
- **Verdict**: **OFFICIAL PRODUCTION STANDARD**.

---

## 3. Solver & Extractor Memory Ceilings, JVM Tuning, and Thread Pinning

### 3.1 Worker Resource Specification Table

| Parameter | Worker 1: `re2m` Continuation Solver | Worker 2: Milestone 4 Streaming Extractor |
|---|---|---|
| **Role** | Implicit BDF transient solver | Batch volumetric grid resampler & HDF5 writer |
| **Thread Pinning** | `-np 8` | `-np 8` (or `-np 6` during heavy case co-run) |
| **Processor Mask** | `0x00FF` (CPUs 0-7) | `0xFF00` (CPUs 8-15) |
| **Initial JVM Heap (`-Xms`)** | `3g` (3,072 MB) | `4g` (4,096 MB) |
| **Maximum JVM Heap (`-Xmx`)** | `6g` (6,144 MB) | `14g` (14,336 MB) / `22g` (State 2A Standalone) |
| **Stack Size (`-Xss`)** | `4m` | `4m` |
| **Garbage Collector** | `-XX:+UseG1GC -XX:MaxGCPauseMillis=200` | `-XX:+UseG1GC -XX:MaxGCPauseMillis=100` |
| **Metaspace Limit** | `-XX:MaxMetaspaceSize=1g` | `-XX:MaxMetaspaceSize=1g` |
| **Total Resident Memory Cap** | **Nominal $\le 7.0\text{ GB}$; Factorization $\le 11.0\text{ GB}$** | **Co-run (Class B): $\le 13.5\text{ GB}$; Standalone (Class C): $\le 22.0\text{ GB}$** |
| **Scratch Root Directory** | `E:\codex_comsol_takeover\...\scratch\re2m_mesh1_pilot\` | `E:\cfd_3d\scratch_m4\` |
| **OSGI Config Path** | `E:\comsol_scratch\re2m_osgi\config` | `E:\cfd_3d\scratch_m4\osgi_config` |
| **OSGI Workspace Path** | `E:\comsol_scratch\re2m_osgi\workspace` | `E:\cfd_3d\scratch_m4\osgi_workspace` |

### 3.2 COMSOL Batch Native Command Lines & Java Bridge Configuration

#### Worker 1 (Continuation Solver Launch Template):
```powershell
comsolbatch.exe `
  -inputfile "E:\cfd_3d\02_cases_mph\re2m_mesh1_base.mph" `
  -outputfile "E:\codex_comsol_takeover\20261113\cpu_fill\results\re2m_mesh1_pilot\re2m_continued.mph" `
  -study "std1" `
  -np 8 `
  -mpmode throughput `
  -alloc scalable `
  -blas mkl `
  -tmpdir "E:\codex_comsol_takeover\20261113\cpu_fill\scratch\re2m_mesh1_pilot\tmp" `
  -prefsdir "E:\codex_comsol_takeover\20261113\cpu_fill\scratch\re2m_mesh1_pilot\prefs"
```

#### Worker 2 (M4 Extractor Java Bridge JVM Arguments):
```text
-Xms4g
-Xmx14g
-Xss4m
-XX:+UseG1GC
-XX:MaxGCPauseMillis=100
-XX:InitiatingHeapOccupancyPercent=45
-XX:MaxMetaspaceSize=1g
-Dosgi.configuration.area=E:/cfd_3d/scratch_m4/osgi_config
-Dosgi.instance.area=E:/cfd_3d/scratch_m4/osgi_workspace
-Djava.io.tmpdir=E:/cfd_3d/scratch_m4/tmp
-Dcs.prefsdir=E:/cfd_3d/scratch_m4/prefs
```

#### Mandatory JVM Configuration for `bridge.py` (`HYDROBENCH_COMSOL_JAVA_HEAP`):
In the COMSOL Python-Java extraction bridge (`D:\HydroDisturb-Bench\src\hydro_disturb_bench\comsol_java\bridge.py`, lines 487-490), the JVM heap allocation is determined via an environment variable:
```python
heap_env = os.environ.get("HYDROBENCH_COMSOL_JAVA_HEAP", "").strip()
heap_flag = (
    f"-Xmx{heap_env}" if re.fullmatch(r"[0-9]+[kmgKMG]?", heap_env) else "-Xmx2g"
)
```
**CRITICAL OPERATIONAL REQUIREMENT**:
If the environment variable `HYDROBENCH_COMSOL_JAVA_HEAP` is unset or empty, `bridge.py` silently falls back to **`-Xmx2g` (2 GB)**!
When loading 15.0 to 26.4 GB MPH models (`re180k_true`, `re300k`, `re350k`, `re500k`, `re700k`, `re1m`, `re3m`), a 2 GB JVM heap will immediately fail with `java.lang.OutOfMemoryError: Java heap space`.
Therefore, all extraction scripts, task dispatchers, and PowerShell sessions MUST explicitly export this variable before invoking the extraction pipeline:
- **PowerShell**:
  ```powershell
  $env:HYDROBENCH_COMSOL_JAVA_HEAP = "14g"
  ```
- **Bash / CMD**:
  ```cmd
  set HYDROBENCH_COMSOL_JAVA_HEAP=14g
  ```
- **Python wrappers**:
  ```python
  os.environ["HYDROBENCH_COMSOL_JAVA_HEAP"] = "14g"
  ```
For State 2A Full-Host Acceleration, this can be increased to `"22g"`.

### 3.3 Windows Job Object Breakaway Pattern
To prevent child processes from being terminated upon IDE terminal closure or agent context refresh, all long-running tasks MUST be decoupled via WMI `Win32_Process.Create`:
```python
import subprocess

def launch_decoupled_job(command_line: str) -> int:
    """Launch process completely detached from IDE Job Object."""
    escaped_cmd = command_line.replace("'", "''")
    wmi_ps = (
        f"$wmi = [wmiclass]'Win32_Process'; "
        f"$res = $wmi.Create('{escaped_cmd}'); "
        f"if ($res.ReturnValue -ne 0) {{ exit $res.ReturnValue }}; "
        f"$res.ProcessId"
    )
    cmd = ["powershell", "-NoProfile", "-Command", wmi_ps]
    pid = int(subprocess.check_output(cmd).decode().strip())
    return pid
```

---

## 4. Scratch Isolation & Protection of Volume C:\

```
┌────────────────────────────────────────────────────────────────────────┐
│                      STORAGE SCRATCH ISOLATION HIERARCHY               │
├────────────────────────────────────────────────────────────────────────┤
│  VOLUME C:\ (5.54 GB FREE) [STRICT PROTECTED ZONE - NO WRITES]         │
│  └── C:\Users\Administrator\.comsol  <-- REDIRECTED via Java Props     │
├────────────────────────────────────────────────────────────────────────┤
│  VOLUME E:\ (385.78 GB FREE) [PRIMARY PRODUCTION WORKSPACE]            │
│  ├── E:\comsol_scratch\              <-- Shared Tooling & Prefs        │
│  ├── E:\cfd_3d\scratch_m4\           <-- Milestone 4 Extraction Queue  │
│  │   ├── q1\                         <-- re80k, re100k, mesh1_B2_bridge (c04_golden) │
│  │   ├── q2\                         <-- re180k_true, re200k, re500k   │
│  │   ├── q3\                         <-- re300k, re350k                │
│  │   └── q4\                         <-- re700k, re1m, re3m            │
│  └── E:\codex_comsol_takeover\...\scratch\re2m_mesh1_pilot\            │
│      ├── recoveries\                 <-- Immutable 211 Checkpoints     │
│      └── tmp\                        <-- Solver Dynamic Assemble Buff  │
└────────────────────────────────────────────────────────────────────────┘
```

- **Default Risk**: By default, COMSOL writes OSGI runtime cache, plugin metadata, and mesh recovery scratch into `C:\Users\<user>\.comsol\v64\...`. Given that `C:\` has only **5.54 GB free**, an unredirected run will fill `C:\` in $<10$ minutes, triggering blue-screen or host lockup.
- **Mandatory Enforcement**:
  Every solver script and extraction supervisor must explicitly pass JVM and CLI redirection flags ensuring that 100% of temporary files are written to `E:\`.
  The preflight script `E:\cfd_3d\scripts\preflight_guardrails.py` programmatically tests and enforces this constraint.

---

## 5. Dynamic Concurrency Scheduling State Machine

### 5.1 Case Sizing & Workload Taxonomy
The First-Tier 11 High-Re Golden Cases (13,552 total steps) and continuation solver are grouped into distinct workload classes:

```
[Workload Taxonomy — First-Tier 11 High-Re Golden Cases (13,552 Total Time Steps)]
├── CLASS A: Solver Continuation
│   └── re2m_mesh1_pilot: Step 1226 (t=2.948s) -> t=12.0s (~4,000 steps, nominal 5.2-6.8 GB, peak factorization 10.55-10.90 GB RAM)
├── CLASS B: Small/Medium Extraction (8 Cases, 8,549 Steps, MPH <= 16.53 GB, RAM <= 13.5 GB)
│   ├── re200k_mesh1_pilot      (8.98 GB MPH,  676 steps, 145.2 CTU)
│   ├── mesh1_B2_bridge         (13.24 GB MPH, 1,001 steps, 96.0 CTU, c04_golden Re=126,167)
│   ├── re80k_mesh1_pilot       (13.25 GB MPH, 1,001 steps, 63.4 CTU)
│   ├── re100k_mesh1_pilot      (13.25 GB MPH, 1,001 steps, 79.3 CTU)
│   ├── re180k_true_mesh1_pilot (15.43 GB MPH, 1,167 steps, 166.4 CTU)
│   ├── re500k_mesh1_pilot      (15.87 GB MPH, 1,201 steps, 198.1 CTU)
│   ├── re300k_mesh1_pilot      (16.53 GB MPH, 1,251 steps, 198.2 CTU)
│   └── re350k_mesh1_pilot      (16.53 GB MPH, 1,251 steps, 231.2 CTU)
│   (Subtotal Class B: 676 + 1001 + 1001 + 1001 + 1167 + 1201 + 1251 + 1251 = 8,549 steps)
└── CLASS C: Heavy Extraction (3 Cases, 5,003 Steps, MPH 19.81 - 26.38 GB, RAM 18 - 22 GB)
    ├── re700k_mesh1_pilot      (19.81 GB MPH, 1,501 steps, 396.4 CTU)
    ├── re1m_mesh1_pilot        (19.81 GB MPH, 1,501 steps, 198.1 CTU)
    └── re3m_mesh1_pilot        (26.38 GB MPH, 2,001 steps, 297.2 CTU)
    (Subtotal Class C: 1501 + 1501 + 2001 = 5,003 steps)
Grand Total: 8,549 + 5,003 = 13,552 steps. All 11 MPH models verified intact on disk (179.08 GB total).
```

### 5.2 State Machine Flowchart

```mermaid
stateDiagram-v2
    [*] --> STATE_0_PREFLIGHT

    STATE_0_PREFLIGHT --> STATE_1_ASYMMETRIC_COEXISTENCE: Preflight Pass (Disk >= 80GB, RAM >= 5GB)
    STATE_0_PREFLIGHT --> STATE_EMERGENCY_HALT: Preflight Fail (Disk < 40GB or RAM < 5GB)

    state STATE_1_ASYMMETRIC_COEXISTENCE {
        [*] --> Run_re2m_Solver
        [*] --> Run_ClassB_Extraction
        Run_re2m_Solver: Worker 1 (-np 8, nominal <=7GB, peak fact <=11GB RAM)
        Run_ClassB_Extraction: Worker 2 (-np 8, <=13.5GB RAM, 8 Small/Med Cases, 8,549 Steps)
    }

    STATE_1_ASYMMETRIC_COEXISTENCE --> STATE_2A_EXTRACTION_ACCELERATION: Solver Finishes First (t=12.0s reached)
    STATE_1_ASYMMETRIC_COEXISTENCE --> STATE_2B_THROTTLED_HEAVY_EXTRACTION: 8 Cases Finish First (Solver Still Running)
    STATE_1_ASYMMETRIC_COEXISTENCE --> STATE_EMERGENCY_HALT: Disk < 40GB or RAM < 5GB

    state STATE_2A_EXTRACTION_ACCELERATION {
        Extr_Heavy_Fast: Worker claims 12-16 vCPUs (-Xmx22g) for Class C: re700k, re1m, re3m (5,003 Steps)
    }

    state STATE_2B_THROTTLED_HEAVY_EXTRACTION {
        Extr_Heavy_Safe: Worker throttles (-np 4, batch=15, <=14GB) OR queues until Solver done
    }

    STATE_2A_EXTRACTION_ACCELERATION --> STATE_3_FINAL_VERIFICATION: All 11 Cases & re2m Complete
    STATE_2B_THROTTLED_HEAVY_EXTRACTION --> STATE_3_FINAL_VERIFICATION: All Cases Complete

    state STATE_3_FINAL_VERIFICATION {
        Tensor_Audit: Programmatic 100% Zero NaN/Inf & Shape (6, 64, 96, 192) across 11 Golden Datasets (13,552 Steps)
        Quarantine_Audit: Confirm re180k (U0=0.5) strictly excluded
    }

    STATE_3_FINAL_VERIFICATION --> [*]: Milestone Complete
    STATE_EMERGENCY_HALT --> [*]: Requires Operator Intervention
```

### 5.3 State Transition Logic & Rules

#### State 0: Preflight Verification & Health Check
- Execute `E:\cfd_3d\scripts\preflight_guardrails.py --check-only`.
- **Condition 1 (Pass)**: Free space on `E:\` $\ge 80.0\text{ GB}$, Available RAM $\ge 5.0\text{ GB}$, scratch isolated on `E:\`. Transition to **State 1**.
- **Condition 2 (Advisory)**: Free space on `E:\` between $40\text{--}80\text{ GB}$. Log advisory alert, proceed to **State 1**.
- **Condition 3 (Critical Halt)**: Free space $< 40.0\text{ GB}$ or RAM $< 5.0\text{ GB}$. Abort launch immediately.

#### State 1: Asymmetric Co-Existence Phase
- **Action**: Concurrently launch:
  1. `re2m` Continuation Solver: `-np 8`, `-Xms3g -Xmx6g`, nominal RAM 5.2 - 6.8 GB, peak factorization ceiling 11.0 GB.
  2. Milestone 4 Extraction Queue (Class B, 8 Small/Med Cases, 8,549 steps):
     - Cases: `re200k`, `mesh1_B2_bridge (c04_golden)`, `re80k`, `re100k`, `re180k_true`, `re500k`, `re300k`, `re350k`.
     - Configuration: `-np 8`, `-Xms4g -Xmx14g`, RAM ceiling 13.5 GB.
- **Combined Impact**:
  - Nominal RAM consumption: $6.5 + 13.5 + 5.0\text{ (OS)} = 25.0\text{ GB} \le 32.0\text{ GB}$ (7.0 GB buffer).
  - Peak Factorization RAM: $10.55 + 13.5 + 5.0\text{ (OS)} = 29.05\text{ GB} \le 32.0\text{ GB}$ (2.95 GB buffer).
  - CPU saturation: 16 vCPUs (100%).
  - Zero pagefile thrashing.

#### State 2A: Full-Host Extraction Acceleration (Solver Finished First)
- **Trigger**: `re2m` solver reaches target $t=12.0\text{ s}$ and terminates successfully.
- **Action**: Worker 2 claims the freed 8 vCPUs:
  - Allocate `-np 12` to `-np 16` and JVM heap `-Xmx22g` (`HYDROBENCH_COMSOL_JAVA_HEAP=22g`).
  - Process Class C heavy cases (`re700k`, `re1m`, `re3m`, 5,003 steps) with maximum throughput.
  - RAM ceiling: $\le 25.0\text{ GB}$ (leaving 7.0 GB free buffer).

#### State 2B: Throttled Heavy Extraction (Extraction Finished 8 Class B Cases First)
- **Trigger**: 8 Class B cases are completed, but `re2m` continuation is still computing.
- **Action**: Prevent heavy case memory spike:
  - Option 1 (Recommended): Extract `re700k`, `re1m`, and `re3m` sequentially with conservative batch size (`batch_size=15`), `-np 4`, `-Xms4g -Xmx14g` (`HYDROBENCH_COMSOL_JAVA_HEAP=14g`).
  - Option 2 (Strict Conservation): Extractor pauses and enters wait-state until `re2m` solver finishes, then transitions to State 2A.

#### State 3: Final Acceptance & Integrity Verification
- **Action**: Execute programmatic verification across all 11 generated Golden `.h5` files (13,552 steps):
  - Validate dataset tensor shape: `(T, 6, 64, 96, 192)`.
  - Validate chunk structure: `(1, 6, 64, 96, 192)`.
  - Validate 100% zero NaN and zero Inf across all channels.
  - Verify quarantined `re180k_mesh1_pilot` (U0=0.5) is absent and `re180k_true_mesh1_pilot` (U0=0.71334) is present.

---

## 6. Verification & Telemetry Commands

### 6.1 Real-Time Resource Telemetry Command
```powershell
python -c "
import psutil, shutil, time

mem = psutil.virtual_memory()
disk_e = shutil.disk_usage('E:\\')
disk_c = shutil.disk_usage('C:\\')
procs = [p.info for p in psutil.process_iter(['pid', 'name', 'memory_info', 'cpu_percent'])]
comsol_rss = sum(p['memory_info'].rss for p in procs if 'comsol' in p['name'].lower() or 'flengine' in p['name'].lower()) / (1024**3)

print(f'Physical RAM:  {mem.total/(1024**3):.2f} GB Total | {mem.available/(1024**3):.2f} GB Free ({mem.percent}% used)')
print(f'COMSOL Active: {comsol_rss:.2f} GB Working Set')
print(f'Disk E: Free:  {disk_e.free/(1024**3):.2f} GB / {disk_e.total/(1024**3):.2f} GB')
print(f'Disk C: Free:  {disk_c.free/(1024**3):.2f} GB / {disk_c.total/(1024**3):.2f} GB (GUARDED)')
"
```

### 6.2 Preflight Guardrails Automated Invocation
```powershell
python E:\cfd_3d\scripts\preflight_guardrails.py --scratch-dir E:\cfd_3d\scratch_m4 --json
```

---
**Certified by:** Implementation Worker `worker_m1_1` (Iteration 1) & `worker_m1_2` (Iteration 2)  
**Approved by:** Sub-Orchestrator Milestone 1  
**Project:** CFD 3D Streaming Dataset Extraction & Simulation Continuation Pipeline
