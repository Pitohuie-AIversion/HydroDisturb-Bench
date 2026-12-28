# HydroDisturb-Bench

**Reproducible COMSOL cylinder-wake experiments and controlled hidden-disturbance branches.**

As of **2026-11-06**, `main` contains a Re=100 baseline, time/mesh sensitivity studies, verified `[u,v,p]` sampling, a continuous 151-frame baseline, and native-checkpoint pulse branches at three nonzero amplitudes. The accepted experiment delivery remains [`195d613`](https://github.com/Pitohuie-AIversion/HydroDisturb-Bench/commit/195d613decee0f960b86f2dd588592f60fc01856); the configurable local-pulse entrypoint is in [`a91a2e2`](https://github.com/Pitohuie-AIversion/HydroDisturb-Bench/commit/a91a2e241246d60f994018e1eb4439a32322086f).

The numerical acceptance applies to the documented configurations and selected statistics. This is a **controlled experiment prototype**, not a completed unknown-disturbance generalization benchmark or a bound on the full-field error relative to an exact solution.

Start with the [development status and evidence index](docs/DEVELOPMENT.md), [changelog](CHANGELOG.md), [validation ledger](docs/VALIDATION.md), and [research plan](docs/RESEARCH_PLAN.md).

## Current results

| Area | Delivered on `main` | Evidence |
| --- | --- | --- |
| COMSOL execution | Official Java API bridge; isolated outputs, failure records, native unit/source readback and Windows startup recovery | [API integration](docs/COMSOL_API_INTEGRATION.md) |
| Temporal sensitivity | A/B/C/D comparisons; C/D changes below 0.1% for four stable-cycle statistics | [Case D](docs/STAGE_S1B1_CASE_D_20261104.md) |
| Spatial sensitivity | Native M0–M3 meshes; final M2/M3 changes below the 1% engineering threshold | [M3 comparison](docs/STAGE_S1B2_M3_20261105.md) |
| Time check on M3 | Internal step cap 0.05 → 0.025 s; four changes below 0.07% | [M3 time check](docs/STAGE_S1B3_M3_TIME_20261105.md) |
| Field sampling | Five saved times on two grids, then 151 consecutive frames at 161×97 | [Small sample](docs/STAGE_M3_FIELD_SAMPLING_20261105.md), [continuous sequence](docs/STAGE_M3_FIELD_SEQUENCE_20261105.md) |
| Controlled futures | Shared native state at 180 s; zero branch plus acceleration amplitudes 0.0025, 0.005 and 0.010 m/s² | [Amplitude series](docs/reports/M3_PULSE_AMPLITUDE_SERIES_20261106.md) |
| 3-D High-Re Benchmark (C04) | Re=126,167 LES/SST-SAS baseline, 1.55M mesh, verified 4-frame 2D slice & 3D volume exports, spatial-temporal window indexing, baseline forecasters, and 3D disturbance protocol | [C04 Benchmark](docs/C04_WORLD_MODEL_BENCHMARK.md), [Model README](models/cylinder_3d/README.md) |
| World Model GPU Training Pipeline | 11-Re HDF5 v2.0 archive spec, `4ch BFloat16` zero-copy `np.memmap` converter (`convert-memmap`), static geometry GPU attachment & PyTorch streaming DataLoader | [Training Pipeline](docs/WORLD_MODEL_TRAINING_PIPELINE.md) |
| Observability & Evaluation Suite | Downstream 2D/3D rakes, cylinder surface rings, AUV patrol paths, measurement noise models, moving disturbance sources, and probabilistic/reconstruction metrics (CRPS, SSR, Rel-L2, PSNR) | [Observation Operators](docs/OBSERVATION_OPERATORS.md) |
| Disturbance Inversion & Kinematics | Vorticity vector, Q-criterion vortex cores, enstrophy, incompressibility mass conservation residual, disturbance parameter inversion (localization, timing, amplitude, direction, trajectory tracking), and self-contained verified bundles | [Vorticity & Kinematics](docs/VORTICITY_AND_KINEMATICS.md), [Disturbance Inversion](docs/DISTURBANCE_INVERSION_BENCHMARK.md) |

The [2026-12-28 Windows offline regression](docs/evidence/comsol-20261228-state-history/README.md#离线回归) recorded **4,389 passed, 13 skipped, 102 deselected**. It excluded the `integration` and `artifact` markers. Local COMSOL runs through the MCP are documented separately.

Fixed time steps use BDF2 by default. For a first-order diagnostic, set [`bdf_fixed_order=1`](docs/hydro_comsol_jobs.md#固定内部步长与验收) on both the continuous reference and the restart. In the [local duct comparison](docs/evidence/comsol-20261228-bdf-order/README.md), removing the order change alone left a large pressure-drop error in the original model.

Use [`bdf_startup_sampling`](docs/hydro_comsol_jobs.md#自动加密断点后的输出) to save consecutive fixed steps after each checkpoint on both the continuous and segmented runs. The [three-dimensional duct test](docs/evidence/comsol-20261228-startup-sampling/README.md) found the largest pressure-drop error at step 29 for both restart candidates. The original output schedule first recorded step 128.

For [fixed-step BDF restarts](docs/evidence/comsol-20261227-fixed-seed/README.md), a reference-checked job can try different Variables initialization time scales at each checkpoint while keeping the same integration step. Preview `expected_steps` and `max_steps_with_retries` to budget the extra work.

By default, restart trials stop at the first pass. The last entry in the accepted checkpoint’s `restart_trials` contains the passing measurements. To compare all eligible candidates, use [`minimize_restart_error`](docs/hydro_comsol_jobs.md#同时优化首帧和全段偏差). It minimizes the larger of the first-frame and full-segment errors relative to their limits. In this mode, use `accepted_trial` to identify the winner. See the [local three-segment comparison](docs/evidence/comsol-20261227-restart-minimization/README.md).

To compare the seed’s last frame with the new segment’s first frame, pass [`restart_probe_fields`](docs/hydro_comsol_jobs.md#比较接缝两侧的自由度) to `submit_solve`. The optional report measures jumps in selected fields and their time derivatives. In the [local 3D duct tests](docs/evidence/comsol-20261227-restart-fields/README.md), pressure was continuous at the seam even when the next frame exceeded the pressure tolerance.

Set [`restart_field_limits`](docs/hydro_comsol_jobs.md#按接缝场量拒收) to reject excessive jumps in field values or time derivatives, including jobs without scalar checks. Use `list_checkpoints(verify_restart_fields=True)` to recheck each page against accepted solver logs. The [local restart tests](docs/evidence/comsol-20261228-restart-guard/README.md) show why a pressure check on sparse output can miss a change in an internal field.

Use [`max_abs_jump_from_zero`](docs/hydro_comsol_jobs.md#检查种子中为零的位置) to protect positions where a field or its derivative was exactly zero in the seed. Check `seed_zero_dofs` for coverage. In the [local BDF1 experiment](docs/evidence/comsol-20261228-state-history/README.md), one diagnostic reproduced the pressure drop while changing 420 previously zero derivatives. The diagnostic correction is excluded from production solves.

The [COMSOL MCP server](docs/DEVELOPMENT.md#comsol-mcp) registers 40 tools, including fourteen for [background solves, checkpoints and comparisons](docs/hydro_comsol_jobs.md). Use [`read_checkpoint_series`](docs/hydro_comsol_jobs.md#读取检查点的逐帧压差) for accepted measurements, [`read_restart_trial_series`](docs/hydro_comsol_jobs.md#查看拒收候选的压力时序) for a stopped restart search, and `read_response_chunk` for large responses.

Check `fixed_step_sampling` before interpreting a restart accuracy report. The [3D duct startup test](docs/evidence/comsol-20261227-restart-sampling/README.md) measured a pressure difference of 8.022 mPa at the first solver step. The original output schedule sampled only the 128th step, where the difference had fallen to 0.323 µPa in magnitude.

[`estimate_restart_timescale`](docs/hydro_comsol_jobs.md#从检查点的场变量估算初始化时间尺度) opens a saved checkpoint in read-only mode and estimates an initialization timescale from selected field values and their time derivatives. Test the proposal against a matching continuous reference before using the result.

If a worker stops after recording rejected candidates, preview `resume_job` with `continue_restart_trials=true`. If the stage has used its budget, check `recovery.restart_search_extensions` for an eligible `extend_restart_search` request. Each option rechecks the logs and starts the next trial from the last accepted checkpoint. See the [recovery guide](docs/hydro_comsol_jobs.md#从中断的候选搜索继续), [interrupted job](docs/evidence/comsol-20261227-trial-resume/README.md) and [split versus uninterrupted search](docs/evidence/comsol-20261227-extend-search/README.md).

| Question | Tool | Inputs |
|---|---|---|
| How much does one metric change with the time step? | [`assess_time_step_convergence`](docs/evidence/comsol-20261227-time-refinement/README.md) | 3–8 jobs on one mesh, ordered by decreasing BDF step or step cap |
| How much does it change with mesh refinement? | [`assess_mesh_convergence`](docs/evidence/comsol-20261227-mesh-assessment/README.md) | 3–8 jobs from coarse to fine, matching BDF settings, original MPH files and component and mesh tags |
| Where do repeated solves or CPU and cuDSS disagree? | [`compare_solver_runs`](docs/evidence/comsol-20261227-compare-runs/README.md) | Two jobs on the same input with matching BDF settings |
| How much do repeated results vary on each backend? | [`assess_solver_repeatability`](docs/evidence/comsol-20261227-repeatability/README.md) | 2–8 matching jobs, with at least two on each included backend |
| Does each restart agree with its own continuous solution? | [`assess_restart_accuracy`](docs/evidence/comsol-20261227-restart-accuracy/README.md) | 1–8 restart jobs with the same metric and output times. Each job needs its own matching continuous reference |
| How can I keep the CPU core count consistent? | [`submit_solve(solver_cores=1)`](docs/evidence/comsol-20261227-solver-cores/README.md) | Both the JVM and COMSOL log must confirm the request on every stage, including cuDSS runs |

Both refinement tools check every saved frame and require the last two adjacent pairs to meet the specified limits. The [local cuDSS example](docs/evidence/comsol-20261227-checkpoint-series/README.md) covers a continuous solution, three restart segments and three replay prefixes. The [validation snapshot](docs/evidence/comsol-20261223/README.md) tracks interface creation, completed solves and physical checks separately.

Use [`checkpoint_times_s`](docs/hydro_comsol_jobs.md#自定义断点时刻) to split a transient solve at exact internal output times. Omit `checkpoint_every` when specifying times. A trial can supply `restart_variables_interval_factors` with one initialization multiplier per pending restart. Recheck the first new frame after moving a breakpoint, even when both copies of the seam agree.

`submit_solve` defaults to `solver_backend="cpu"`. To preview [cuDSS availability and fallback](docs/evidence/comsol-20261227-cudss/README.md), set `preflight_only=true` with `solver_backend="cudss"` or `"auto"`. Add `model_check="structure"` to see [which solver groups reference a Direct node](docs/evidence/comsol-20261227-solver-groups/README.md). The [local GPU memory measurements](docs/evidence/comsol-20261227-gpu-memory/README.md) cover small 2D stationary and 3D transient flow models.

To [compare CPU and cuDSS results](docs/evidence/comsol-20261227-backend-reference/README.md) before publishing a single transient solve, set `reference_mode="backend"`, supply a continuous `reference_job_id` from the opposite backend and add `max_abs_error` to the matching quality checks. The default `"segmentation"` mode keeps the same backend for a segmented solve and its reference.

For segregated stationary solves, set `max_batch_change` on a quality check to limit how much a metric can change between the last two batches. The [coupled flow example](docs/evidence/comsol-20261227-coupled-batches/README.md) shows how to resume a failed check with revised iteration counts and compare the result with CPU checkpoints.

For transient restarts, compare each segment against a continuous run with the same output times and backend. An optional `restart_initial_step_s` in each `bdf_restart_candidates` entry lets the solver [try different first steps at each checkpoint](docs/evidence/comsol-20261227-bdf-startup/README.md). The accepted step can differ from the request.

When extending a time grid, use `bdf_initial_step_s` with `bdf_steps_per_interval` to keep the same base first-step request. The [seven-frame comparison](docs/evidence/comsol-20261227-bdf-horizon/README.md) measures how this affects pressure and compares restarting from saved solutions with replaying each prefix from the original model.

Use [`bdf_relative_tolerance`](docs/hydro_comsol_jobs.md#指定-bdf-相对容差) to keep the Time solver tolerance consistent across transient runs. Omitting it preserves the model setting. The [local adaptive BDF study](docs/evidence/comsol-20261227-bdf-rtol/README.md) compares five step caps at two tolerances and checks the pressure drop at every saved time.

If the pressure jump occurs one frame after a restart, try [`restart_variables_timestep_s`](docs/hydro_comsol_jobs.md#独立设置续算的初始化时间尺度) in a reference-checked BDF trial. It sets the initialization time scale independently of the integrator step. The [three- and six-segment experiments](docs/evidence/comsol-20261227-bdf-seed/README.md) retain dynamic subgrid stabilization and compare the pressure drop with a continuous solve.

For uneven output grids, use `restart_variables_interval_factor` to scale the first gap after each checkpoint. When two initializations produce errors of opposite sign, [`bisect_first_new_error`](docs/hydro_comsol_jobs.md#用首个新时刻的有符号误差做二分试算) can try intermediate values within the same six-trial limit. Every attempt must satisfy all acceptance checks before becoming a checkpoint.

Use [`by_restart`](docs/hydro_comsol_jobs.md#为各断点单独设置试算方案) for a different candidate list and budget at each pending restart. [`interpolate_first_new_error`](docs/hydro_comsol_jobs.md#在变号区间内插值试算) proposes a new initialization within a measured sign change. The solver checks every candidate against the continuous reference. See the [local fixed-step results](docs/evidence/comsol-20261227-restart-interpolation/README.md).

Use [`bdf_segregated_tolerance_factor`](docs/hydro_comsol_jobs.md#指定分离迭代的容差系数) to set the tolerance multiplier on an active, tolerance-controlled Segregated solver. Omit it to preserve the model setting. [Local repeatability measurements](docs/evidence/comsol-20261227-solver-reproducibility/README.md) show why continuous runs need a repeatability check before interpreting restart errors.

[`bdf_segregated_jacobian_update`](docs/hydro_comsol_jobs.md#指定分离步骤的雅可比更新策略) sets the Jacobian update strategy on all active steps of one Segregated group. Use constant damping or backtracking and select the same strategy on the continuous reference. See the [early restart measurements](docs/evidence/comsol-20261227-jacobian/README.md).

For a dedicated MCP environment, install `python -m pip install -e ".[mcp]"` from the repository root. Configure the `hydro_comsol` client entry to launch `python -m hydro_disturb_bench.mcp` in that environment over stdio.

## Stack and supported environment

- Python ≥3.10 for planning, validation and data organization; NumPy/SciPy for analysis.
- Official COMSOL Java API through `comsolbatch` or the documented standalone fallback; the actual experiment records use COMSOL 6.4 on Windows.
- Optional MPh adapter for the original generic parameter contract. It is separate from the Java workflow used by the accepted experiments.
- NPZ plus JSON manifests for structured field samples and sequences. HDF5/Zarr production packaging and ML training remain future work.

Windows Win64 with COMSOL 6.4 is the supported execution target; the archived runs substantiate the tested local installation. Windows Server is a deployment target, not a claim of acceptance on every server. Linux solver execution remains experimental. Offline tests on Linux do not establish COMSOL integration support.

## Quick start without COMSOL or local simulation data

```bash
python -m pip install -e '.[dev]'
hydrobench plan --config configs/base_case.json --count 20 --seed 2026 --out runs/pilot
hydrobench inspect --case runs/pilot/cases/case_0000.json
python -m pytest -q tests/test_planning.py
```

Use a new or empty output directory. The planner creates **unsimulated inputs**, not flow data. Its initial `configs/base_case.json` is not the frozen M3 experimental configuration; see the [model contract](docs/COMSOL_MODEL_CONTRACT.md).

To review the latest lightweight delivery without COMSOL or local large files, use its fixed experiment commit and a new output filename:

```bash
python -X utf8 docs/evidence/m3_pulse_amplitude_series_20261106/audit_delivery.py --git-ref 195d613decee0f960b86f2dd588592f60fc01856 --output amplitude_delivery_review_01.json
```

This checks committed evidence and provenance records; it does not recompute full tensors or native solution vectors. Do not substitute a later documentation commit or `HEAD` for the experiment commit.

## Development and real COMSOL execution

The [developer guide](docs/DEVELOPMENT.md) maps scripts to their effects and required data. The [Java API guide](docs/COMSOL_API_INTEGRATION.md) provides CLI syntax and execution contracts. Install `.[analysis]` when plotting; install `.[comsol]` only for the MPh adapter.

GitHub Actions installs the locked development, analysis and MCP dependencies. The following commands run the same offline checks locally, including MCP tool registration.

```bash
uv sync --locked --extra dev --extra analysis --extra mcp
uv run --no-sync ruff check .
uv run --no-sync pytest -q --strict-markers -m "not integration and not artifact"
uv run --no-sync python scripts/check_repo.py
```

Tests marked `artifact` verify retained local models/results and fail if the required data are missing; they are not part of data-free CI. In a checkout with those historical fixtures, `python -m pytest -q -m "not integration"` includes that audit. Tests marked `integration` require COMSOL and may solve models. The archived 514-test result predates this test separation and remains a record of that execution. See [test scope and known limits](docs/DEVELOPMENT.md#测试与已知限制) and the [CI and Python refactoring report](docs/reports/CODE_HEALTH_CI_20261106.md).

The subsequent [filesystem transaction extraction](docs/reports/FILE_TRANSACTION_REFACTOR_20261106.md) preserves the existing public API and transaction behavior, with separate compatibility, failure-retention and cross-process lock checks. It does not add a new CFD accuracy result.

Saved field data now support [bounded batch/range reads and family-separated window indexes](docs/DATA_USAGE.md). The registered M3 example uses five existing sequences (555 frames) to build 105 windows from 5 history + 5 future frames with stride 5. All five sequences share one ancestor family and stay in train; validation/test remain empty. The learner-facing reader returns only flow, masks, coordinates and times. [Actual-data audit and regression evidence](docs/reports/DATA_USAGE_20261106.md) are lightweight; models and full tensors remain in local data storage.

The [forecast baseline layer](docs/FORECAST_BASELINES.md) evaluates persistence and last-two-frame linear extrapolation using only observed history and the known prediction schedule. It reports sampled-node MAE/RMSE separately by lead and physical channel, with independent raw-NPZ arithmetic audit. The registered 105-window run is a one-family train pipeline check, not held-out generalization or a free-running rollout. See the [baseline evaluation report](docs/reports/FORECAST_BASELINE_20261106.md).

The [configurable local-pulse entrypoint](docs/LOCAL_PULSE_PARAMETERS.md) now wires global position, direction, acceleration, Gaussian width and aligned start/stop times through actual COMSOL parameters, source-unit readback and a native M3 continuation. It retains the accepted mesh, checkpoint and solver protocol and delivers compact evidence only; the other PDF event types remain planned.

## Physical and data scope

The accepted Java benchmark is 2-D, single-phase, constant-density laminar flow around a fixed circular cylinder. The domain is 0.40×0.24 m, with a 0.01 m cylinder centered at (0.10, 0.12) m; density is 998.2 kg/m³ and dynamic viscosity is 1.004e−3 Pa·s, giving `U∞ ≈ 0.0100581 m/s` at Re=100. This differs from the original channel-flow API fixture and from the generic planner's candidate values.

The selected M3 setup uses 34,752 native mesh elements and 88,483 reported solver DOFs, with `rtol=1e-4`, maximum internal step mode `const`, cap 0.05 s and output interval 0.2 s. The cap is not a fixed-step integrator. Native restart branches additionally use the disclosed `consistent=off` protocol; they do not restore the original BDF internal history.

Structured fields use `float64`, shape `(T,3,Ny,Nx)`, channels `[u,v,p]`, increasing physical coordinates, exact saved times and explicit invalid-region masks with NaN entries. Increasing the sampling-grid resolution does not refine the native CFD mesh.

Free surfaces, moving geometry, passive scalars and multiple forcing mechanisms are outside the implemented prototype. Domain-size sensitivity, independent-solver comparison, full momentum-budget closure and model-training evaluation are not claimed complete.

## Repository and data storage

```text
src/hydro_disturb_bench/  Planner, Java/MPh interfaces, field and branch validators
scripts/                Stage-specific experiment, sampling and audit entrypoints
configs/                Generic planner inputs and native mesh plans
tests/                  Offline, local-fixture and COMSOL integration tests
docs/                   Current guides, historical reports and lightweight evidence
models/cylinder_2d/     Model documentation; local MPH files are gitignored
runs/                   Local simulation data and full samples (gitignored)
```

Code, frozen configuration, compact readbacks, solver/test logs, metrics and file identity manifests go into Git. New MPH files, native vectors, complete field TXT/NPZ and large failure archives stay in data storage. Existing historical archives are retained. Local-file hashes identify retained data; they do not mean that a remote reviewer has inspected it or that an independent backup exists.

Keep accepted models and historical outputs unchanged. Use a new output directory for new work, preserve failed-run records, and split future datasets by trajectory/checkpoint family before creating overlapping windows. See [publishing and retention](docs/PUBLISHING.md) for the current repository workflow.
